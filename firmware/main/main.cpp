#include <cstdint>
#include <cstdio>
#include <string>

#include "axp2101.h"
#include "aw9523.h"
#include "board_pins.h"
#include "camera_link.h"
#include "control.h"
#include "display.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "i2c_bus.h"
#include "rgb.h"
#include "sensors.h"
#include "servo_bus.h"
#include "transport.h"
#include "usb_net.h"

#include "PY32IOExpander_Class.hpp"

static const char* TAG = "app";

static Display g_display;
static AXP2101 g_pmu;
static AW9523 g_io;
static ServoBus g_servo;
static m5::PY32IOExpander_Class* g_py32 = nullptr;

static void ui_task(void*)
{
    // 320x240 panel over SPI: redraw only when something visible changes,
    // plus a natural blink frame every few seconds. The LED ring is driven by
    // the control engine through its rgb hook, so this task never touches it.
    std::string last_emo;
    int last_bat = -999;
    bool last_chg = false;
    bool last_on = false;
    bool last_blink = false;
    uint64_t next_blink_us = 0;
    uint64_t blink_until_us = 0;

    for (;;) {
        ControlEngine& ctl = ControlEngine::instance();
        const std::string emo = ctl.emotion();
        const int bat = ctl.battery();
        const bool chg = ctl.charging();
        const bool on = ctl.has_controller();
        const uint64_t now = (uint64_t)esp_timer_get_time();

        if (now >= next_blink_us) {
            blink_until_us = now + 120000;                    // 120 ms lids closed
            next_blink_us = now + 3200000 + (now % 2400000);  // every 3.2..5.6 s
        }
        const bool blink = (now < blink_until_us) && emo != "sleepy";

        if (emo != last_emo || bat != last_bat || chg != last_chg ||
            on != last_on || blink != last_blink) {
            g_display.render_face(emo.c_str(), bat, chg, on, blink);
            last_emo = emo;
            last_bat = bat;
            last_chg = chg;
            last_on = on;
            last_blink = blink;
        }
        vTaskDelay(pdMS_TO_TICKS(40));
    }
}

#if CONFIG_STACKCHAN_USB_NET_ENABLE
// CoreS3 routes its single USB-C through the S3 internal PHY mux:
// USB-Serial-JTAG (flash/log port, PID_1001) vs USB-OTG (tinyusb NCM net,
// PID_4000). Installing the OTG device steals the port from the flash port.
static void usb_net_task(void*)
{
    vTaskDelay(pdMS_TO_TICKS(8000));
    if (usb_net_start() != ESP_OK) {
        ESP_LOGW(TAG, "usb_net start failed; continuing without USB networking");
    }
    vTaskDelete(nullptr);
}
#endif

extern "C" void app_main(void)
{
    ESP_LOGI(TAG, "StackChan-OS P0 booting");

    if (!i2c_bus::init()) {
        ESP_LOGE(TAG, "I2C bus init failed");
    }

    if (!g_pmu.init(i2c_bus::handle(), boards::kAddrAxp2101)) {
        ESP_LOGW(TAG, "AXP2101 not available");
    }

    // Servo power rail enable via PY32 (pin 0 = VM EN).
    g_py32 = new m5::PY32IOExpander_Class(i2c_bus::handle(), boards::kAddrPy32);
    bool py_ok = false;
    for (int i = 0; i < 6 && !py_ok; ++i) {
        py_ok = g_py32->begin();
        if (!py_ok) {
            vTaskDelay(pdMS_TO_TICKS(200));
        }
    }
    if (py_ok) {
        g_py32->setDirection(0, true);
        g_py32->setPullMode(0, true);
        g_py32->digitalWrite(0, true);
        vTaskDelay(pdMS_TO_TICKS(200));
        ESP_LOGI(TAG, "servo power enabled");
    } else {
        ESP_LOGW(TAG, "PY32 not available; servo power not switched");
    }

    // Display: AW9523 provides the panel reset line.
    if (g_io.init(i2c_bus::handle(), boards::kAddrAw9523)) {
        g_io.reset_lcd();
    }
    if (!g_display.init()) {
        ESP_LOGE(TAG, "display init failed");
    }

    // Servos: enable + center (yaw 0, pitch 45).
    if (!g_servo.init()) {
        ESP_LOGW(TAG, "servo init failed");
    }

    ControlEngine::instance().init(&g_servo, &g_pmu);
    ControlEngine::instance().start_tasks();

    // Camera is optional hardware: probe after I2C is up, degrade (no camera
    // cap) on failure. Never blocks boot/transport (design v2 §3.3).
    if (camera_link_init()) {
        camera_link_start();
    }

    rgb_start(py_ok ? g_py32 : nullptr);
    ControlEngine::instance().set_rgb_hook([](int preset) { rgb_set_preset(preset); });
    sensors_start();

    // Serial bridge first: it reroutes IDF log output to USB-Serial-JTAG,
    // so anything after this line (wifi bring-up, runtime errors) is
    // observable over the USB cable.
    transport_serial_start();
    transport_tcp_start();

#if CONFIG_STACKCHAN_USB_NET_ENABLE
    // USB NCM net on the OTG port (delayed, see usb_net_task comment).
    if (xTaskCreatePinnedToCoreWithCaps(usb_net_task, "usbnet", 4096, nullptr, 3, nullptr, 0,
                                        MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT) != pdPASS) {
        xTaskCreatePinnedToCore(usb_net_task, "usbnet", 4096, nullptr, 3, nullptr, 0);
    }
#endif

    if (xTaskCreatePinnedToCoreWithCaps(ui_task, "ui", 6144, nullptr, 3, nullptr, 1,
                                        MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT) != pdPASS) {
        xTaskCreatePinnedToCore(ui_task, "ui", 6144, nullptr, 3, nullptr, 1);
    }

    ESP_LOGI(TAG, "boot complete (int_free=%u)",
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL));
}
