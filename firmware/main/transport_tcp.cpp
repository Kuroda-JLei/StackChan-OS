#include "transport.h"

#include <atomic>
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
std::atomic<uint64_t> s_client_last_ms{0}; // FW-6：last rx/tx activity，跨三把锁读写，原子化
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
        s_client_last_ms.store(now_ms(), std::memory_order_relaxed);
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
        s_client_last_ms.store(now_ms(), std::memory_order_relaxed);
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

// Tracked so wifi_after_up can rebuild the server if the listen task died at
// startup (socket/bind failure); the running task survives Wi-Fi mode switches
// because the lwIP listen PCB bound to ANY is netif-agnostic.
TaskHandle_t s_server_task = nullptr;

void server_task(void*)
{
    const int listen_fd = socket(AF_INET, SOCK_STREAM, 0);
    if (listen_fd < 0) {
        ESP_LOGE(TAG, "socket() failed");
        s_server_task = nullptr;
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
        s_server_task = nullptr;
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
                if (now_ms() - s_client_last_ms.load(std::memory_order_relaxed) > (uint64_t)kClientStaleMs) {
                    // Evict the stale half-open client; its serve_task will exit
                    // and free the slot, and the reconnect's next attempt lands.
                    ESP_LOGW(TAG, "evicting stale client fd=%d", s_client_fd);
                    shutdown(s_client_fd, SHUT_RDWR);
                }
                busy = true;
            } else {
                s_client_fd = fd;
                s_client_last_ms.store(now_ms(), std::memory_order_relaxed);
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

// T1 (PROTOCOL wifi_cfg): STA credentials persist in this NVS namespace. The
// password is written straight to NVS and never logged, echoed or broadcast.
constexpr char kNvsNs[] = "stackchan";
constexpr char kNvsKeySsid[] = "w_ssid";
constexpr char kNvsKeyPass[] = "w_pass";

// T1 reconfiguration timing. The grace delay lets the wifi_cfg_ack flush on
// the old link before the radio switches; the drain gap gives a config that
// slipped in mid-switch the same courtesy on its own ack.
constexpr int kRecfgGraceMs = 500;
constexpr int kRecfgDrainMs = 300;
// P-9: an unused provisioning AP closes itself after 10 min and the best STA
// credentials are retried instead of sitting on an open radio window.
constexpr int64_t kApIdleLimitMs = 600000;
constexpr int kApIdleTickMs = 30000;

enum class WifiMode { kNone, kSta, kAp };

EventGroupHandle_t s_wifi_events = nullptr;
constexpr int kBitGotIp = BIT0;
constexpr int kBitDisconnected = BIT1;
esp_event_handler_instance_t s_wifi_ev_inst = nullptr;
esp_event_handler_instance_t s_ip_ev_inst = nullptr;
esp_event_handler_instance_t s_ap_ev_inst = nullptr;
esp_netif_t* s_sta_netif = nullptr;
esp_netif_t* s_ap_netif = nullptr;         // created once, reused on STA->AP fallback
TaskHandle_t s_reconnect_task = nullptr;
int s_retry_delay_s = 1;                   // STA reconnect backoff, capped 60s
WifiMode s_mode = WifiMode::kNone;
// P-9 bookkeeping. Plain ints on purpose: the event task and the idle task
// race benignly here, worst case one 30 s tick of jitter on the idle window.
int s_ap_sta_count = 0;
uint64_t s_ap_idle_since_ms = 0;
bool s_mdns_done = false;
bool s_nvs_ready = false;
std::mutex s_nvs_mtx;
// Serialises teardown+bring-up between wifi_recfg_worker and ap_idle_task so
// a serial-link wifi_cfg cannot collide with an AP idle-timeout switch.
std::mutex s_switch_mtx;

// wifi_cfg pending state (guarded by s_pend_mtx). configure() only lands the
// credentials here; wifi_recfg_worker consumes them after the grace delay.
std::mutex s_pend_mtx;
char s_pend_ssid[33] = {0};
char s_pend_pass[65] = {0};
bool s_recfg_pending = false;
bool s_recfg_active = false;
TaskHandle_t s_recfg_task = nullptr;

// NVS init is shared: wifi_common_init runs it for the boot path, the helpers
// run it lazily so an early serial-link wifi_cfg cannot hit an uninit NVS.
bool ensure_nvs()
{
    std::lock_guard<std::mutex> lk(s_nvs_mtx);
    if (s_nvs_ready) {
        return true;
    }
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        if (nvs_flash_erase() == ESP_OK) {
            err = nvs_flash_init();
        }
    }
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "nvs_flash_init failed: %s", esp_err_to_name(err));
        return false;
    }
    s_nvs_ready = true;
    return true;
}

bool nvs_read_str(const char* key, char* out, size_t cap)
{
    if (!ensure_nvs()) {
        return false;
    }
    nvs_handle_t h;
    if (nvs_open(kNvsNs, NVS_READONLY, &h) != ESP_OK) {
        return false;
    }
    size_t len = cap;
    const esp_err_t err = nvs_get_str(h, key, out, &len);
    nvs_close(h);
    if (err != ESP_OK) {
        out[0] = '\0';
        return false;
    }
    out[cap - 1] = '\0';
    return true;
}

void nvs_write_str(const char* key, const char* val)
{
    if (!ensure_nvs()) {
        return;
    }
    nvs_handle_t h;
    esp_err_t err = nvs_open(kNvsNs, NVS_READWRITE, &h);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "nvs_open rw failed: %s", esp_err_to_name(err));
        return;
    }
    err = nvs_set_str(h, key, val);
    if (err == ESP_OK) {
        err = nvs_commit(h);
    }
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "nvs write %s failed: %s", key, esp_err_to_name(err));
    }
    nvs_close(h);
}

// Boot/provisioning priority (PROTOCOL "Wi-Fi boot behaviour"): NVS first,
// Kconfig second; false when neither holds an SSID (caller opens soft-AP).
bool best_sta_credentials(char* ssid, size_t ssid_cap, char* pass, size_t pass_cap)
{
    if (nvs_read_str(kNvsKeySsid, ssid, ssid_cap) && ssid[0] != '\0') {
        if (!nvs_read_str(kNvsKeyPass, pass, pass_cap)) {
            pass[0] = '\0';
        }
        return true;
    }
    if (std::strlen(CONFIG_STACKCHAN_WIFI_STA_SSID) > 0) {
        std::strncpy(ssid, CONFIG_STACKCHAN_WIFI_STA_SSID, ssid_cap - 1);
        ssid[ssid_cap - 1] = '\0';
        std::strncpy(pass, CONFIG_STACKCHAN_WIFI_STA_PASSWORD, pass_cap - 1);
        pass[pass_cap - 1] = '\0';
        return true;
    }
    return false;
}

void mdns_publish()
{
    // Backend discovers the device as stackchan.local (STACKCHAN_LINK=
    // tcp:stackchan.local:8765); device_link resolves the hostname itself.
    // Dual-mode (T1): advertised on STA and soft-AP alike so the provisioning
    // page target resolves in both. One-shot: mdns_init tracks netifs itself.
    if (s_mdns_done) {
        return;
    }
    if (mdns_init() != ESP_OK) {
        ESP_LOGW(TAG, "mdns_init failed; raw IP discovery still works");
        return;
    }
    s_mdns_done = true;
    mdns_hostname_set(kMdnsHost);
    mdns_instance_name_set("StackChan-OS");
    mdns_service_add(nullptr, "_stackchan", "_tcp", kControlPort, nullptr, 0);
    ESP_LOGI(TAG, "mDNS up: %s.local:%d", kMdnsHost, kControlPort);
}

bool wifi_common_init()
{
    if (!ensure_nvs()) {
        return false;
    }

    esp_err_t err = esp_netif_init();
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

// P-9 client bookkeeping for the provisioning soft-AP.
void ap_event_handler(void*, esp_event_base_t base, int32_t id, void*)
{
    if (base != WIFI_EVENT) {
        return;
    }
    if (id == WIFI_EVENT_AP_STACONNECTED) {
        ++s_ap_sta_count;
    } else if (id == WIFI_EVENT_AP_STADISCONNECTED) {
        if (s_ap_sta_count > 0) {
            --s_ap_sta_count;
        }
        if (s_ap_sta_count == 0) {
            s_ap_idle_since_ms = now_ms();
        }
    }
}

// Full radio teardown, safe in any mode. Order (same as the boot-time STA
// timeout fallback): kill the reconnect task first so no esp_wifi_connect()
// races the mode switch, then unregister via the instance handles, then stop.
void wifi_teardown()
{
    if (s_reconnect_task) {
        vTaskDelete(s_reconnect_task);
        s_reconnect_task = nullptr;
    }
    if (s_wifi_ev_inst) {
        esp_event_handler_instance_unregister(WIFI_EVENT, ESP_EVENT_ANY_ID, s_wifi_ev_inst);
        s_wifi_ev_inst = nullptr;
    }
    if (s_ip_ev_inst) {
        esp_event_handler_instance_unregister(IP_EVENT, IP_EVENT_STA_GOT_IP, s_ip_ev_inst);
        s_ip_ev_inst = nullptr;
    }
    if (s_ap_ev_inst) {
        esp_event_handler_instance_unregister(WIFI_EVENT, ESP_EVENT_ANY_ID, s_ap_ev_inst);
        s_ap_ev_inst = nullptr;
    }
    esp_wifi_stop();
    s_mode = WifiMode::kNone;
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
        s_wifi_ev_inst = nullptr;
        return false;
    }
    // Drop stale bits from a previous attempt so the reconnect task does not
    // fire a phantom esp_wifi_connect() and the wait below starts clean.
    xEventGroupClearBits(s_wifi_events, kBitGotIp | kBitDisconnected);
    if (xTaskCreate(sta_reconnect_task, "starcn", 3072, nullptr, 4, &s_reconnect_task) != pdPASS) {
        ESP_LOGW(TAG, "sta_reconnect_task create failed");
        s_reconnect_task = nullptr;
    }

    wifi_config_t sta = {};
    std::strncpy((char*)sta.sta.ssid, ssid, sizeof(sta.sta.ssid) - 1);
    std::strncpy((char*)sta.sta.password, pass, sizeof(sta.sta.password) - 1);
    // Contract allows password length 0 (open network); a WPA2 threshold
    // would filter open APs out of the scan before association.
    sta.sta.threshold.authmode = (pass[0] == '\0') ? WIFI_AUTH_OPEN : WIFI_AUTH_WPA2_PSK;

    err = esp_wifi_set_mode(WIFI_MODE_STA);
    if (err == ESP_OK) err = esp_wifi_set_config(WIFI_IF_STA, &sta);
    if (err == ESP_OK) err = esp_wifi_start();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "STA start failed: %s", esp_err_to_name(err));
        wifi_teardown();
        return false;
    }

    const EventBits_t bits = xEventGroupWaitBits(s_wifi_events, kBitGotIp, pdFALSE, pdFALSE,
                                                 pdMS_TO_TICKS(kStaTimeoutMs));
    if ((bits & kBitGotIp) == 0) {
        ESP_LOGW(TAG, "STA '%s' no IP in %dms; falling back to soft-AP", ssid, kStaTimeoutMs);
        wifi_teardown();
        return false;
    }
    s_mode = WifiMode::kSta;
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
    // P-9 bookkeeping: count provisioning clients so ap_idle_task can close
    // an unused AP and fall back to the best STA credentials.
    if (!s_ap_ev_inst) {
        const esp_err_t err = esp_event_handler_instance_register(
            WIFI_EVENT, ESP_EVENT_ANY_ID, ap_event_handler, nullptr, &s_ap_ev_inst);
        if (err != ESP_OK) {
            ESP_LOGW(TAG, "register AP events failed: %s", esp_err_to_name(err));
            s_ap_ev_inst = nullptr;
        }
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
    s_mode = WifiMode::kAp;
    s_ap_sta_count = 0;
    s_ap_idle_since_ms = now_ms();
    ESP_LOGI(TAG, "AP '%s' up, ip=%s", kApSsid, s_ip);
    return true;
}

// Shared bring-up tail: mDNS (dual-mode, one-shot) + control server (kept
// across mode switches; rebuilt only if its startup failed earlier).
void wifi_after_up(bool /*sta*/)
{
    mdns_publish();
    if (!s_server_task) {
        if (xTaskCreatePinnedToCore(server_task, "tcpsrv", 6144, nullptr, 5, &s_server_task, 0) != pdPASS) {
            ESP_LOGE(TAG, "server_task create failed");
            s_server_task = nullptr;
        }
    }
}

// T1 single-flight reconfiguration worker (PROTOCOL wifi_cfg). configure()
// only persists + flags; this task waits out the ack grace delay, switches
// the radio and reports the outcome as event name=wifi. The drain loop picks
// up any config that slipped in while a switch was already running.
void wifi_recfg_worker(void*)
{
    for (;;) {
        bool have = false;
        {
            std::lock_guard<std::mutex> lk(s_pend_mtx);
            have = s_recfg_pending;
        }
        if (!have) {
            ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
            continue;
        }
        // Grace delay: the wifi_cfg_ack travels back on the current link via
        // the same send(out) path; switching the radio first would eat it.
        vTaskDelay(pdMS_TO_TICKS(kRecfgGraceMs));
        for (;;) {
            char ssid[33];
            char pass[65];
            {
                std::lock_guard<std::mutex> lk(s_pend_mtx);
                if (!s_recfg_pending) {
                    s_recfg_active = false;
                    break;
                }
                s_recfg_pending = false;
                s_recfg_active = true;
                std::memcpy(ssid, s_pend_ssid, sizeof(ssid));
                std::memcpy(pass, s_pend_pass, sizeof(pass));
            }
            ESP_LOGI(TAG, "wifi_cfg: switching to STA '%s'", ssid);
            std::lock_guard<std::mutex> sw(s_switch_mtx);
            ControlEngine::instance().emit_wifi_event("connecting", "");
            wifi_teardown();
            if (wifi_init_sta(ssid, pass)) {
                wifi_after_up(true);
                ControlEngine::instance().emit_wifi_event("connected", s_ip);
            } else {
                // Provisioning failed: reopen the soft-AP so the user can
                // retry instead of being locked out (PROTOCOL failed_ap).
                wifi_init_ap();
                wifi_after_up(false);
                ControlEngine::instance().emit_wifi_event("failed_ap", "");
            }
        }
    }
}

// P-9: an idle provisioning AP closes itself after kApIdleLimitMs with zero
// clients and the best STA credentials are retried; with no credentials on
// file the window simply restarts.
void ap_idle_task(void*)
{
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(kApIdleTickMs));
        std::lock_guard<std::mutex> sw(s_switch_mtx);
        if (s_mode != WifiMode::kAp) {
            continue;
        }
        if (s_ap_sta_count > 0) {
            s_ap_idle_since_ms = now_ms();
            continue;
        }
        if ((int64_t)(now_ms() - s_ap_idle_since_ms) < kApIdleLimitMs) {
            continue;
        }
        char ssid[33];
        char pass[65];
        if (!best_sta_credentials(ssid, sizeof(ssid), pass, sizeof(pass))) {
            s_ap_idle_since_ms = now_ms();
            continue;
        }
        ESP_LOGI(TAG, "AP idle timeout; retrying STA '%s'", ssid);
        wifi_teardown();
        if (wifi_init_sta(ssid, pass)) {
            wifi_after_up(true);
            ControlEngine::instance().emit_wifi_event("connected", s_ip);
        } else {
            wifi_init_ap();
            wifi_after_up(false);
        }
    }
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
    // Boot priority (PROTOCOL "Wi-Fi boot behaviour"): NVS credentials first,
    // Kconfig second, soft-AP provisioning otherwise / on STA timeout. mDNS is
    // dual-mode (T1): published in STA and AP mode alike.
    char ssid[33] = {0};
    char pass[65] = {0};
    bool sta = false;
    if (best_sta_credentials(ssid, sizeof(ssid), pass, sizeof(pass))) {
        sta = wifi_init_sta(ssid, pass);
    }
    bool up = sta;
    if (!sta) {
        up = wifi_init_ap();
    }
    if (up) {
        wifi_after_up(sta);
    } else {
        ESP_LOGE(TAG, "no Wi-Fi mode came up; serial/LCD remain active");
    }
    // T1 support tasks: single-flight wifi_cfg reconfiguration + P-9 AP idle
    // timeout. Both idle until their triggers fire.
    if (xTaskCreatePinnedToCore(wifi_recfg_worker, "wifircfg", 4096, nullptr, 4, &s_recfg_task, 0) != pdPASS) {
        ESP_LOGE(TAG, "wifi_recfg_worker create failed");
        s_recfg_task = nullptr;
    }
    if (xTaskCreatePinnedToCore(ap_idle_task, "apidle", 3072, nullptr, 3, nullptr, 0) != pdPASS) {
        ESP_LOGW(TAG, "ap_idle_task create failed");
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

void transport_tcp_wifi_configure(const char* ssid, const char* pass)
{
    // Contract: void - only persist + flag. The radio switch itself happens
    // in wifi_recfg_worker after the grace delay so the ack can leave on the
    // old link; the outcome arrives as event name=wifi.
    {
        std::lock_guard<std::mutex> lk(s_pend_mtx);
        std::strncpy(s_pend_ssid, ssid, sizeof(s_pend_ssid) - 1);
        s_pend_ssid[sizeof(s_pend_ssid) - 1] = '\0';
        std::strncpy(s_pend_pass, pass, sizeof(s_pend_pass) - 1);
        s_pend_pass[sizeof(s_pend_pass) - 1] = '\0';
        s_recfg_pending = true;
    }
    // Persist immediately: ack state=saved means the credentials survive
    // reboot even if the new link never comes up.
    nvs_write_str(kNvsKeySsid, ssid);
    nvs_write_str(kNvsKeyPass, pass);
    if (s_recfg_task) {
        xTaskNotifyGive(s_recfg_task);
    }
}

bool transport_tcp_wifi_busy()
{
    std::lock_guard<std::mutex> lk(s_pend_mtx);
    return s_recfg_pending || s_recfg_active;
}
