#include "transport.h"

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>

#include "control.h"
#include "esp_event.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "mdns.h"
#include "nvs_flash.h"

#include "freertos/event_groups.h"

static const char* TAG = "tcp";

namespace {
constexpr int kControlPort = 8765;
constexpr char kApSsid[] = "StackChan-OS";
constexpr char kApPass[] = "stackchan123";
// A half-open peer (backend killed without FIN) would otherwise hold the single
// client slot forever and make an immediate reconnect fail with E_BUSY. If the
// current client has been silent this long, evict it on the next accept.
constexpr int64_t kClientStaleMs = 2000;

int s_client_fd = -1;          // guarded by s_state_mtx
uint64_t s_client_last_ms = 0; // last rx/tx activity, guarded by s_state_mtx
std::mutex s_state_mtx;
std::mutex s_tx_mtx;           // serialises writes to s_client_fd
char s_ip[16] = "0.0.0.0";
bool s_started = false;

uint64_t now_ms()
{
    return (uint64_t)(esp_timer_get_time() / 1000);
}

void tcp_send(const std::string& line)
{
    std::lock_guard<std::mutex> lk(s_tx_mtx);
    if (s_client_fd < 0) {
        return;
    }
    int n = send(s_client_fd, line.data(), line.size(), 0);
    if (n >= 0) {
        n = send(s_client_fd, "\n", 1, 0);
    }
    if (n < 0) {
        // Broken pipe: wake the reader so it tears the session down cleanly.
        shutdown(s_client_fd, SHUT_RDWR);
    } else {
        s_client_last_ms = now_ms();
    }
}

void serve_client(int fd)
{
    ControlEngine::instance().attach("tcp", tcp_send);

    std::string buf;
    char chunk[128];
    for (;;) {
        const int n = recv(fd, chunk, sizeof(chunk), 0);
        if (n <= 0) {
            break;
        }
        s_client_last_ms = now_ms();
        for (int i = 0; i < n; ++i) {
            const char c = chunk[i];
            if (c == '\n') {
                if (!buf.empty() && buf.back() == '\r') {
                    buf.pop_back();
                }
                if (!buf.empty()) {
                    ControlEngine::instance().on_line("tcp", buf);
                }
                buf.clear();
            } else if (buf.size() < 4096) {
                buf.push_back(c);
            }
        }
    }

    ControlEngine::instance().detach("tcp");
    {
        std::lock_guard<std::mutex> lk(s_state_mtx);
        if (s_client_fd == fd) {
            s_client_fd = -1;
        }
    }
    close(fd);
}

void serve_task(void* arg)
{
    const int fd = (int)(intptr_t)arg;
    serve_client(fd);
    vTaskDelete(nullptr);
}

void server_task(void*)
{
    const int listen_fd = socket(AF_INET, SOCK_STREAM, 0);
    if (listen_fd < 0) {
        ESP_LOGE(TAG, "socket() failed");
        vTaskDelete(nullptr);
        return;
    }
    int opt = 1;
    setsockopt(listen_fd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));

    sockaddr_in addr = {};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons(kControlPort);
    if (bind(listen_fd, (sockaddr*)&addr, sizeof(addr)) < 0) {
        ESP_LOGE(TAG, "bind :%d failed", kControlPort);
        close(listen_fd);
        vTaskDelete(nullptr);
        return;
    }
    listen(listen_fd, 4);
    ESP_LOGI(TAG, "control server on %s:%d", s_ip, kControlPort);

    for (;;) {
        sockaddr_in src = {};
        socklen_t slen = sizeof(src);
        const int fd = accept(listen_fd, (sockaddr*)&src, &slen);
        if (fd < 0) {
            vTaskDelay(pdMS_TO_TICKS(50));
            continue;
        }
        bool busy = false;
        {
            std::lock_guard<std::mutex> lk(s_state_mtx);
            if (s_client_fd >= 0) {
                if (now_ms() - s_client_last_ms > (uint64_t)kClientStaleMs) {
                    // Evict the stale half-open client; its serve_task will exit
                    // and free the slot, and the reconnect's next attempt lands.
                    ESP_LOGW(TAG, "evicting stale client fd=%d", s_client_fd);
                    shutdown(s_client_fd, SHUT_RDWR);
                }
                busy = true;
            } else {
                s_client_fd = fd;
                s_client_last_ms = now_ms();
            }
        }
        if (busy) {
            // One control client at a time: tell the newcomer and drop it
            // instead of leaving it silently queued in the listen backlog.
            static const char kBusy[] = "{\"type\":\"error\",\"code\":\"E_BUSY\"}\n";
            send(fd, kBusy, sizeof(kBusy) - 1, 0);
            close(fd);
            continue;
        }
        int nodelay = 1;
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &nodelay, sizeof(nodelay));
        int ka = 1;
        setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &ka, sizeof(ka));
        xTaskCreatePinnedToCore(serve_task, "tcpcli", 6144, (void*)(intptr_t)fd, 5, nullptr, 0);
    }
}

constexpr char kMdnsHost[] = "stackchan";  // -> stackchan.local (design v2 §3.4)
constexpr int kStaTimeoutMs = 10000;       // no IP within 10s -> soft-AP fallback

EventGroupHandle_t s_wifi_events = nullptr;
constexpr int kBitGotIp = BIT0;
constexpr int kBitDisconnected = BIT1;
esp_event_handler_instance_t s_wifi_ev_inst = nullptr;
esp_event_handler_instance_t s_ip_ev_inst = nullptr;
esp_netif_t* s_sta_netif = nullptr;
esp_netif_t* s_ap_netif = nullptr;         // created once, reused on STA->AP fallback
TaskHandle_t s_reconnect_task = nullptr;
int s_retry_delay_s = 1;                   // STA reconnect backoff, capped 60s

void mdns_publish()
{
    // Backend discovers the device as stackchan.local (STACKCHAN_LINK=
    // tcp:stackchan.local:8765); device_link resolves the hostname itself.
    if (mdns_init() != ESP_OK) {
        ESP_LOGW(TAG, "mdns_init failed; raw IP discovery still works");
        return;
    }
    mdns_hostname_set(kMdnsHost);
    mdns_instance_name_set("StackChan-OS");
    mdns_service_add(nullptr, "_stackchan", "_tcp", kControlPort, nullptr, 0);
    ESP_LOGI(TAG, "mDNS up: %s.local:%d", kMdnsHost, kControlPort);
}

bool wifi_common_init()
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        err = nvs_flash_erase();
        if (err == ESP_OK) {
            err = nvs_flash_init();
        }
    }
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "nvs_flash_init failed: %s", esp_err_to_name(err));
        return false;
    }

    err = esp_netif_init();
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        ESP_LOGE(TAG, "esp_netif_init failed: %s", esp_err_to_name(err));
        return false;
    }

    err = esp_event_loop_create_default();
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        ESP_LOGE(TAG, "esp_event_loop_create_default failed: %s (int_free=%u)",
                 esp_err_to_name(err),
                 (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL));
        return false;
    }

    if (!s_wifi_events) {
        s_wifi_events = xEventGroupCreate();
        if (!s_wifi_events) {
            ESP_LOGE(TAG, "xEventGroupCreate failed");
            return false;
        }
    }

    wifi_init_config_t wcfg = WIFI_INIT_CONFIG_DEFAULT();
    err = esp_wifi_init(&wcfg);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "esp_wifi_init failed: %s (int_free=%u spiram_free=%u)",
                 esp_err_to_name(err),
                 (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
                 (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
        return false;
    }
    return true;
}

// Backoff reconnect lives in its own task: blocking inside the event handler
// would stall the shared esp_event task for every other subscriber.
void sta_reconnect_task(void*)
{
    for (;;) {
        xEventGroupWaitBits(s_wifi_events, kBitDisconnected, pdTRUE, pdFALSE, portMAX_DELAY);
        ESP_LOGW(TAG, "STA disconnected; retry in %ds", s_retry_delay_s);
        vTaskDelay(pdMS_TO_TICKS(s_retry_delay_s * 1000));
        if (s_retry_delay_s < 60) {
            s_retry_delay_s *= 2;
        }
        esp_wifi_connect();
    }
}

void wifi_event_handler(void*, esp_event_base_t base, int32_t id, void* data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        xEventGroupSetBits(s_wifi_events, kBitDisconnected);
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        const ip_event_got_ip_t* ev = (const ip_event_got_ip_t*)data;
        snprintf(s_ip, sizeof(s_ip), IPSTR, IP2STR(&ev->ip_info.ip));
        s_retry_delay_s = 1;
        ESP_LOGI(TAG, "STA got ip=%s", s_ip);
        xEventGroupSetBits(s_wifi_events, kBitGotIp);
    }
}

bool wifi_init_sta(const char* ssid, const char* pass)
{
    if (!s_sta_netif) {
        s_sta_netif = esp_netif_create_default_wifi_sta();
    }
    if (!s_sta_netif) {
        ESP_LOGE(TAG, "esp_netif_create_default_wifi_sta returned null");
        return false;
    }
    esp_err_t err = esp_event_handler_instance_register(WIFI_EVENT, ESP_EVENT_ANY_ID,
                                                        wifi_event_handler, nullptr, &s_wifi_ev_inst);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "register WIFI_EVENT failed: %s", esp_err_to_name(err));
        return false;
    }
    err = esp_event_handler_instance_register(IP_EVENT, IP_EVENT_STA_GOT_IP,
                                              wifi_event_handler, nullptr, &s_ip_ev_inst);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "register IP_EVENT failed: %s", esp_err_to_name(err));
        esp_event_handler_instance_unregister(WIFI_EVENT, ESP_EVENT_ANY_ID, s_wifi_ev_inst);
        return false;
    }
    if (xTaskCreate(sta_reconnect_task, "starcn", 3072, nullptr, 4, &s_reconnect_task) != pdPASS) {
        ESP_LOGW(TAG, "sta_reconnect_task create failed");
        s_reconnect_task = nullptr;
    }

    wifi_config_t sta = {};
    std::strncpy((char*)sta.sta.ssid, ssid, sizeof(sta.sta.ssid) - 1);
    std::strncpy((char*)sta.sta.password, pass, sizeof(sta.sta.password) - 1);
    sta.sta.threshold.authmode = WIFI_AUTH_WPA2_PSK;

    err = esp_wifi_set_mode(WIFI_MODE_STA);
    if (err == ESP_OK) err = esp_wifi_set_config(WIFI_IF_STA, &sta);
    if (err == ESP_OK) err = esp_wifi_start();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "STA start failed: %s", esp_err_to_name(err));
        if (s_reconnect_task) {
            vTaskDelete(s_reconnect_task);
            s_reconnect_task = nullptr;
        }
        esp_event_handler_instance_unregister(WIFI_EVENT, ESP_EVENT_ANY_ID, s_wifi_ev_inst);
        esp_event_handler_instance_unregister(IP_EVENT, IP_EVENT_STA_GOT_IP, s_ip_ev_inst);
        return false;
    }

    const EventBits_t bits = xEventGroupWaitBits(s_wifi_events, kBitGotIp, pdFALSE, pdFALSE,
                                                 pdMS_TO_TICKS(kStaTimeoutMs));
    if ((bits & kBitGotIp) == 0) {
        ESP_LOGW(TAG, "STA '%s' no IP in %dms; falling back to soft-AP", ssid, kStaTimeoutMs);
        // Teardown order: kill the reconnect task first so no esp_wifi_connect()
        // races the mode switch, then unregister via the instance handles, then stop.
        if (s_reconnect_task) {
            vTaskDelete(s_reconnect_task);
            s_reconnect_task = nullptr;
        }
        esp_event_handler_instance_unregister(WIFI_EVENT, ESP_EVENT_ANY_ID, s_wifi_ev_inst);
        esp_event_handler_instance_unregister(IP_EVENT, IP_EVENT_STA_GOT_IP, s_ip_ev_inst);
        esp_wifi_stop();
        return false;
    }
    return true;
}

bool wifi_init_ap()
{
    if (!s_ap_netif) {
        s_ap_netif = esp_netif_create_default_wifi_ap();
    }
    if (!s_ap_netif) {
        ESP_LOGE(TAG, "esp_netif_create_default_wifi_ap returned null");
        return false;
    }

    wifi_config_t ap = {};
    std::strncpy((char*)ap.ap.ssid, kApSsid, sizeof(ap.ap.ssid));
    ap.ap.ssid_len = std::strlen(kApSsid);
    std::strncpy((char*)ap.ap.password, kApPass, sizeof(ap.ap.password));
    ap.ap.channel = 6;
    ap.ap.max_connection = 4;
    ap.ap.authmode = WIFI_AUTH_WPA2_PSK;

    esp_err_t err = esp_wifi_set_mode(WIFI_MODE_AP);
    if (err == ESP_OK) err = esp_wifi_set_config(WIFI_IF_AP, &ap);
    if (err == ESP_OK) err = esp_wifi_start();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "AP start failed: %s", esp_err_to_name(err));
        return false;
    }

    esp_netif_ip_info_t ip = {};
    if (s_ap_netif && esp_netif_get_ip_info(s_ap_netif, &ip) == ESP_OK) {
        snprintf(s_ip, sizeof(s_ip), IPSTR, IP2STR(&ip.ip));
    }
    ESP_LOGI(TAG, "AP '%s' up, ip=%s", kApSsid, s_ip);
    return true;
}

// Network bring-up runs in its own task: the STA attempt blocks up to
// kStaTimeoutMs (hotspot may be off), and app_main must reach usb_net_task
// and ui_task immediately (8s flash window + instant LCD face).
void net_start_task(void*)
{
    ESP_LOGI(TAG, "net_start heap int_free=%u spiram_free=%u",
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
    if (!wifi_common_init()) {
        ESP_LOGE(TAG, "Wi-Fi init failed; degrading gracefully without Wi-Fi (USB/serial/LCD active)");
        vTaskDelete(nullptr);
        return;
    }
    // Design v2 §3.4: STA (PC hotspot) when credentials are configured,
    // soft-AP otherwise / on STA timeout. mDNS only makes sense on STA.
    bool sta = false;
    if (std::strlen(CONFIG_STACKCHAN_WIFI_STA_SSID) > 0) {
        sta = wifi_init_sta(CONFIG_STACKCHAN_WIFI_STA_SSID, CONFIG_STACKCHAN_WIFI_STA_PASSWORD);
    }
    bool wifi_up = sta;
    if (!sta) {
        wifi_up = wifi_init_ap();
    }
    if (sta) {
        mdns_publish();
    }
    if (wifi_up) {
        if (xTaskCreatePinnedToCore(server_task, "tcpsrv", 6144, nullptr, 5, nullptr, 0) != pdPASS) {
            ESP_LOGE(TAG, "server_task create failed");
        }
    }
    vTaskDelete(nullptr);
}

}  // namespace

void transport_tcp_start()
{
    if (s_started) {
        return;
    }
    s_started = true;
    xTaskCreatePinnedToCore(net_start_task, "netstart", 6144, nullptr, 4, nullptr, 0);
}

const char* transport_device_ip()
{
    return s_ip;
}
