#include "transport.h"

#include <mutex>
#include <string>

#include "control.h"
#include "driver/usb_serial_jtag.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const char* TAG = "serial";
static std::mutex s_tx_mtx;

static void serial_send(const std::string& line)
{
    std::lock_guard<std::mutex> lk(s_tx_mtx);
    std::string out = line;
    out.push_back('\n');
    usb_serial_jtag_write_bytes(out.data(), out.size(), pdMS_TO_TICKS(50));
}

static void serial_task(void*)
{
    bool attached = false;
    std::string buf;
    uint8_t chunk[128];
    for (;;) {
        int n = usb_serial_jtag_read_bytes(chunk, sizeof(chunk), pdMS_TO_TICKS(50));
        if (n <= 0) {
            continue;
        }
        for (int i = 0; i < n; ++i) {
            char c = (char)chunk[i];
            if (c == '\n') {
                if (!buf.empty() && buf.back() == '\r') {
                    buf.pop_back();
                }
                if (!buf.empty()) {
                    if (!attached) {
                        attached = true;
                        ControlEngine::instance().attach("serial", serial_send);
                    }
                    ControlEngine::instance().on_line("serial", buf);
                }
                buf.clear();
            } else if (buf.size() < 4096) {
                buf.push_back(c);
            }
        }
    }
}

void transport_serial_start()
{
    usb_serial_jtag_driver_config_t cfg = {};
    cfg.tx_buffer_size = 1024;
    cfg.rx_buffer_size = 1024;
    esp_err_t err = usb_serial_jtag_driver_install(&cfg);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "usb_serial_jtag_driver_install: %s", esp_err_to_name(err));
        return;
    }
    xTaskCreatePinnedToCore(serial_task, "usbserial", 4096, nullptr, 5, nullptr, 0);
    ESP_LOGI(TAG, "USB serial channel up");
}
