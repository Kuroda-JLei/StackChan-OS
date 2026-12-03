#include "transport.h"

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>

#include "control.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "nvs_flash.h"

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
    std::string out = line;
    out.push_back('\n');
    const int n = send(s_client_fd, out.data(), out.size(), 0);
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

void wifi_init_ap()
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        nvs_flash_erase();
        nvs_flash_init();
    }
    esp_netif_init();
    esp_event_loop_create_default();
    esp_netif_create_default_wifi_ap();

    wifi_init_config_t wcfg = WIFI_INIT_CONFIG_DEFAULT();
    esp_wifi_init(&wcfg);

    wifi_config_t ap = {};
    std::strncpy((char*)ap.ap.ssid, kApSsid, sizeof(ap.ap.ssid));
    ap.ap.ssid_len = std::strlen(kApSsid);
    std::strncpy((char*)ap.ap.password, kApPass, sizeof(ap.ap.password));
    ap.ap.channel = 6;
    ap.ap.max_connection = 4;
    ap.ap.authmode = WIFI_AUTH_WPA2_PSK;

    esp_wifi_set_mode(WIFI_MODE_AP);
    esp_wifi_set_config(WIFI_IF_AP, &ap);
    esp_wifi_start();

    esp_netif_ip_info_t ip = {};
    esp_netif_t* nif = esp_netif_get_handle_from_ifkey("WIFI_AP_DEF");
    if (nif && esp_netif_get_ip_info(nif, &ip) == ESP_OK) {
        snprintf(s_ip, sizeof(s_ip), IPSTR, IP2STR(&ip.ip));
    }
    ESP_LOGI(TAG, "AP '%s' up, ip=%s", kApSsid, s_ip);
}
}  // namespace

void transport_tcp_start()
{
    if (s_started) {
        return;
    }
    s_started = true;
    wifi_init_ap();
    xTaskCreatePinnedToCore(server_task, "tcpsrv", 6144, nullptr, 5, nullptr, 0);
}

const char* transport_device_ip()
{
    return s_ip;
}
