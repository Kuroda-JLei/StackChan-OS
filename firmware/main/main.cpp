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
#include "esp_system.h"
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

// 内部 RAM 预算快照（2026-12-07）：启动完成只剩 41~55KB，Wi-Fi 因 ESP_ERR_NO_MEM 起不来。
// 逐子系统记录把「谁吃掉的」从猜测变成测量；纯观测，不改任何行为。
// 记录在 init 期、打印放到 transport_serial_start() 之后——那之前 IDF 日志还走 UART0，
// USB-Serial-JTAG 上看不到（第一版直接打日志，只拿到 heap@serial 之后的四个点）。
struct HeapMark {
    const char* stage;
    unsigned int_free;
    unsigned int_min;
    unsigned spiram_free;
};
static HeapMark s_heap_marks[16];
static int s_heap_mark_n = 0;

static void log_heap(const char* stage)
{
    if (s_heap_mark_n >= 16) {
        return;
    }
    s_heap_marks[s_heap_mark_n++] = HeapMark{
        stage,
        (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
        (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL),
        (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM)};
}

static void dump_heap()
{
    for (int i = 0; i < s_heap_mark_n; ++i) {
        const HeapMark& m = s_heap_marks[i];
        ESP_LOGI(TAG, "heap@%-12s int_free=%6u int_min=%6u spiram_free=%7u",
                 m.stage, m.int_free, m.int_min, m.spiram_free);
    }
}

static Display g_display;
static AXP2101 g_pmu;
static AW9523 g_io;
static ServoBus g_servo;
static m5::PY32IOExpander_Class* g_py32 = nullptr;

static void ui_task(void*)
{
    // P3: 连续动画脸（眨眼/眼神游离/呼吸/口型/摸头装饰），固定 20fps 全帧重绘。
    // LED 环由 control engine 经 rgb hook 驱动，本任务不碰。
    uint32_t frame = 0;
    for (;;) {
        ControlEngine& ctl = ControlEngine::instance();
        const std::string emo = ctl.emotion();
        float po[7];
        const float* pov = nullptr;
        if (ctl.face_pose_active()) {
            ctl.face_pose(po);
            pov = po;
        }
        g_display.render_face(emo.c_str(), ctl.petting(), ctl.gaze_x(), ctl.gaze_y(), pov);
        // 每 100 帧（5 秒）报一次稳态内存与 flush 耗时：确认「只钉一条 DMA 带」以及
        // 分带后帧率没有塌。纯观测，不改任何行为。
        if (++frame % 100 == 0) {
            uint32_t n = 0, max_us = 0, avg_us = 0;
            g_display.take_flush_stats(&n, &max_us, &avg_us);
            ESP_LOGI(TAG, "ui steady: int_free=%u int_min=%u spiram_free=%u flush n=%u avg_us=%u max_us=%u",
                     (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
                     (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL),
                     (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM),
                     (unsigned)n, (unsigned)avg_us, (unsigned)max_us);
        }
        vTaskDelay(pdMS_TO_TICKS(50));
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
    log_heap("start");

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

    log_heap("pmu+py32");

    // Display: AW9523 provides the panel reset line.
    if (g_io.init(i2c_bus::handle(), boards::kAddrAw9523)) {
        g_io.reset_lcd();
    }
    if (!g_display.init()) {
        ESP_LOGE(TAG, "display init failed");
    }
    log_heap("display");

    // Servos: enable torque only; the control engine reads the actual pose and
    // glides to center (PROTOCOL W7 - no power-on snap into the end stop).
    if (!g_servo.init()) {
        ESP_LOGW(TAG, "servo init failed");
    }
    log_heap("servo");

    ControlEngine::instance().init(&g_servo, &g_pmu);
    ControlEngine::instance().set_servo_power_hook([] {
        if (g_py32) {
            g_py32->setDirection(0, true);
            g_py32->setPullMode(0, true);
            g_py32->digitalWrite(0, true);
        }
    });
    ControlEngine::instance().start_tasks();
    log_heap("control");

    // Camera is optional hardware: probe after I2C is up, degrade (no camera
    // cap) on failure. Never blocks boot/transport (design v2 §3.3).
    if (camera_link_init()) {
        camera_link_start();
    }
    log_heap("camera");

    rgb_start(py_ok ? g_py32 : nullptr);
    log_heap("rgb");
    ControlEngine::instance().set_rgb_hook([](int preset) { rgb_set_preset(preset); });
    sensors_start();
    log_heap("sensors");

    // Serial bridge first: it reroutes IDF log output to USB-Serial-JTAG,
    // so anything after this line (wifi bring-up, runtime errors) is
    // observable over the USB cable.
    transport_serial_start();
    log_heap("serial");
    dump_heap();
    transport_tcp_start();
    log_heap("tcp");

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
    log_heap("ui");
    // 第二次 dump：tcp / ui 两个打点在第一次 dump 之后才记录，
    // 不补这一处就永远打不出来（第一次 dump 只能覆盖 start~serial 共 9 个点）。
    dump_heap();

    // 复位原因必须开机就打：探针/后端都抓不到 ROM 横幅之后的 panic，不打就只能猜。
    // 落盘靠 device_link.record_raw()。
    // 事实校准（2026-12-07）：实测到的复位全部是 ESP_RST_USB(11)，且都紧贴 8765 后端
    // 释放/重占 COM3 的时刻；「每 8~12 分钟自发重启」的说法已被撤回，不要再当事实引用。
    ESP_LOGI(TAG, "reset reason=%d (1=POWERON 2=EXT 3=SW 4=PANIC 5=INT_WDT 6=TASK_WDT 7=WDT 9=BROWNOUT)",
             (int)esp_reset_reason());
    ESP_LOGI(TAG, "boot complete (int_free=%u spiram_free=%u)",
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
}
