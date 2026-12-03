#include <cstdio>
#include <string>

#include "axp2101.h"
#include "aw9523.h"
#include "board_pins.h"
#include "control.h"
#include "display.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "i2c_bus.h"
#include "rgb.h"
#include "sensors.h"
#include "servo_bus.h"
#include "transport.h"

#include "PY32IOExpander_Class.hpp"

static const char* TAG = "app";

static Display g_display;
static AXP2101 g_pmu;
static AW9523 g_io;
static ServoBus g_servo;
static m5::PY32IOExpander_Class* g_py32 = nullptr;

static int preset_for_emotion(const std::string& emo)
{
    if (emo == "happy") return 5;
    if (emo == "surprised") return 3;
    if (emo == "sad") return 2;
    if (emo == "sleepy") return 4;
    if (emo == "dizzy") return 1;
    return 1;  // neutral -> aurora
}

static void ui_task(void*)
{
    for (;;) {
        std::string emo = ControlEngine::instance().emotion();
        g_display.render_face(emo.c_str(), ControlEngine::instance().battery(),
                              ControlEngine::instance().charging(),
                              ControlEngine::instance().has_controller());
        rgb_set_preset(preset_for_emotion(emo));
        vTaskDelay(pdMS_TO_TICKS(200));
    }
}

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

    rgb_start(g_py32);
    sensors_start();

    transport_serial_start();
    transport_tcp_start();

    xTaskCreatePinnedToCore(ui_task, "ui", 6144, nullptr, 3, nullptr, 1);

    ESP_LOGI(TAG, "boot complete");
}
