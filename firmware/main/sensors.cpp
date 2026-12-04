#include "sensors.h"

#include <cmath>
#include <memory>

#include "Si12T.h"
#include "bmi270.h"
#include "control.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "i2c_bus.h"

static const char* TAG = "sensors";

namespace {
constexpr uint8_t kAddrSi12t = 0x68;
constexpr uint8_t kAddrBmi270 = 0x69;

// ---- Head touch -----------------------------------------------------------
enum class TouchState { Idle, Touched, Swiping };

struct TouchTracker {
    TouchState state = TouchState::Idle;
    int initial = 0;
    const int swipe_threshold = 40;  // percent

    // Returns a gesture name or nullptr.
    const char* update(const uint8_t intensity[3])
    {
        int total = intensity[0] + intensity[1] + intensity[2];
        bool touched = (intensity[0] || intensity[1] || intensity[2]);
        int pos = 0;
        if (total > 0) {
            pos = (intensity[0] * -100 + intensity[1] * 0 + intensity[2] * 100) / total;
        }
        switch (state) {
            case TouchState::Idle:
                if (touched) {
                    state = TouchState::Touched;
                    initial = pos;
                    return "Press";
                }
                break;
            case TouchState::Touched:
                if (!touched) {
                    state = TouchState::Idle;
                    return "Release";
                } else if (pos - initial > swipe_threshold) {
                    state = TouchState::Swiping;
                    return "SwipeForward";
                } else if (pos - initial < -swipe_threshold) {
                    state = TouchState::Swiping;
                    return "SwipeBackward";
                }
                break;
            case TouchState::Swiping:
                if (!touched) {
                    state = TouchState::Idle;
                    return "Release";
                }
                break;
        }
        return nullptr;
    }
};

void head_touch_task(void*)
{
    si12t_config_t cfg = {};
    cfg.i2c_bus = i2c_bus::handle();
    cfg.dev_addr = kAddrSi12t;
    si12t_handle_t h = nullptr;
    if (si12t_init(&cfg, &h) != ESP_OK || h == nullptr) {
        ESP_LOGW(TAG, "Si12T init failed");
        vTaskDelete(nullptr);
        return;
    }
    si12t_setup(h, SI12T_TYPE_LOW, SI12T_SENSITIVITY_LEVEL_3);
    vTaskDelay(pdMS_TO_TICKS(200));

    TouchTracker tracker;
    uint8_t result = 0;
    uint8_t intensity[3] = {0, 0, 0};
    for (;;) {
        if (si12t_read_touch_result(h, &result) == ESP_OK) {
            si12t_parse_touch_result_to(result, intensity);
            const char* g = tracker.update(intensity);
            if (g) {
                ControlEngine::instance().on_touch(g);
            }
        }
        vTaskDelay(pdMS_TO_TICKS(50));
    }
}

// ---- IMU ------------------------------------------------------------------
void imu_task(void*)
{
    auto imu = std::make_unique<BMI270>(i2c_bus::handle(), kAddrBmi270);
    if (!imu->begin()) {
        ESP_LOGW(TAG, "BMI270 init failed");
        vTaskDelete(nullptr);
        return;
    }
    bool shaking = false;
    int above = 0;
    for (;;) {
        if (imu->update()) {
            auto& d = imu->getData();
            const float mag = std::sqrt(d.accel_x * d.accel_x + d.accel_y * d.accel_y + d.accel_z * d.accel_z);
            // ~1g at rest; a shake produces a strong deviation from 1.0.
            if (mag > 1.8f || mag < 0.3f) {
                if (++above >= 2 && !shaking) {
                    shaking = true;
                    ControlEngine::instance().on_imu_shake();
                }
            } else {
                above = 0;
                shaking = false;
            }
        }
        vTaskDelay(pdMS_TO_TICKS(100));
    }
}
}  // namespace

void sensors_start()
{
    if (xTaskCreatePinnedToCoreWithCaps(head_touch_task, "headtouch", 6144, nullptr, 3, nullptr, 1,
                                        MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT) != pdPASS) {
        xTaskCreatePinnedToCore(head_touch_task, "headtouch", 6144, nullptr, 3, nullptr, 1);
    }
    if (xTaskCreatePinnedToCoreWithCaps(imu_task, "imu", 6144, nullptr, 2, nullptr, 1,
                                        MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT) != pdPASS) {
        xTaskCreatePinnedToCore(imu_task, "imu", 6144, nullptr, 2, nullptr, 1);
    }
}
