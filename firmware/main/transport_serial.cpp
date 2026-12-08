#include "transport.h"

#include <atomic>
#include <mutex>
#include <string>

#include "control.h"
#include "driver/usb_serial_jtag.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const char* TAG = "serial";
static std::mutex s_tx_mtx;
static std::atomic<uint32_t> s_tx_ok{0};
static std::atomic<uint32_t> s_tx_drop{0};

static void serial_send(const std::string& line)
{
    std::lock_guard<std::mutex> lk(s_tx_mtx);
    std::string out = line;
    out.push_back('\n');
    // Never wait for the host here: this runs from tick()/on_line() while the
    // engine mutex is held (control.cpp:1166 battery_low, :821 night), and a
    // 50 ms wait on a full CDC ring froze the entire control loop - the device
    // stopped pushing state, fb_ok froze and the head stayed parked. State
    // frames are periodic, so dropping one is correct; count it instead.
    const int n = usb_serial_jtag_write_bytes(out.data(), out.size(), 0);
    if (n == static_cast<int>(out.size())) {
        s_tx_ok.fetch_add(1, std::memory_order_relaxed);
        return;
    }
    s_tx_drop.fetch_add(1, std::memory_order_relaxed);
    // A truncated line would glue the next frame onto it and corrupt both:
    // terminate the partial line so the receiver resyncs at the next newline.
    static const char kNl = '\n';
    usb_serial_jtag_write_bytes(&kNl, 1, 0);
}

// Bridge IDF log output (console is pinned to UART0 in this build) onto the
// USB-Serial-JTAG port so boot/crash logs are visible over the same cable
// without touching sdkconfig. Returns the original byte count so the vprintf
// chain keeps working.
static int serial_log_bridge(const char* fmt, va_list args)
{
    char line[512];
    const int n = vsnprintf(line, sizeof(line), fmt, args);
    if (n > 0) {
        size_t len = (size_t)n < sizeof(line) ? (size_t)n : sizeof(line) - 1;
        // FW-5：日志行必须自带换行。vprintf 钩子拿到的是格式化后的整行，不补换行
        // 会和下一帧 JSON 粘成一行，两边都解析失败。
        if (len == 0 || line[len - 1] != '\n') {
            if (len < sizeof(line)) {
                line[len++] = '\n';
            } else {
                line[len - 1] = '\n';   // 缓冲满时把末字节改成换行：宁可截断也不粘行
            }
        }
        // FW-5：与 JSON 帧共用 s_tx_mtx 才能保证不交错；但绝不阻塞——抢不到锁就丢这行
        // 日志（调用方可能正持着引擎锁跑 tick()）。
        std::unique_lock<std::mutex> lk(s_tx_mtx, std::try_to_lock);
        if (lk.owns_lock()) {
            usb_serial_jtag_write_bytes(line, len, 0);
        }
    }
    return n;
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
    // A state frame is ~800 B and the log bridge shares this ring; 1024 B left
    // no headroom, so a slow host filled it almost immediately.
    cfg.tx_buffer_size = 4096;
    cfg.rx_buffer_size = 1024;
    esp_err_t err = usb_serial_jtag_driver_install(&cfg);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "usb_serial_jtag_driver_install: %s", esp_err_to_name(err));
        return;
    }
    xTaskCreatePinnedToCore(serial_task, "usbserial", 4096, nullptr, 5, nullptr, 0);
    esp_log_set_vprintf(serial_log_bridge);
    ESP_LOGI(TAG, "USB serial channel up");
}

uint32_t transport_serial_tx_ok()
{
    return s_tx_ok.load(std::memory_order_relaxed);
}

uint32_t transport_serial_tx_drop()
{
    return s_tx_drop.load(std::memory_order_relaxed);
}
