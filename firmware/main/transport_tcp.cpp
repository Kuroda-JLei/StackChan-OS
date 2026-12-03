#include "transport.h"

#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>

#include "control.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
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

int s_client_fd = -1;
std::mutex s_tx_mtx;
char s_ip[16] = "0.0.0.0";
bool s_started = false;

void tcp_send(const std::string& line)
{
    std::lock_guard<std::mutex> lk(s_tx_mtx);
    if (s_client_fd < 0) {
        return;
    }
    std::string out = line;
    out.push_back('\n');
    send(s_client_fd, out.data(), out.size(), 0);
}

void serve_client(int fd)
{
    {
        std::lock_guard<std::mutex> lk(s_tx_mtx);
        s_client_fd = fd;
    }
    ControlEngine::instance().attach("tcp", tcp_send);

    std::string buf;
    char chunk[128];
    for (;;) {
        int n = recv(fd, chunk, sizeof(chunk), 0);
        if (n <= 0) {
            break;
        }
        for (int i = 0; i < n; ++i) {
            char c = chunk[i];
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
    std::lock_guard<std::mutex> lk(s_tx_mtx);
    s_client_fd = -1;
    close(fd);
}

void server_task(void*)
{
    int listen_fd = socket(AF_INET, SOCK_STREAM, 0);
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
    listen(listen_fd, 1);
    ESP_LOGI(TAG, "control server listening on %s:%d", s_ip, kControlPort);

    for (;;) {
        sockaddr_in src = {};
        socklen_t slen = sizeof(src);
        int fd = accept(listen_fd, (sockaddr*)&src, &slen);
        if (fd < 0) {
            vTaskDelay(pdMS_TO_TICKS(50));
            continue;
        }
        int nodelay = 1;
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &nodelay, sizeof(nodelay));
        serve_client(fd);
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
