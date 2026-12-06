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
    const uint8_t floor = 15;        // 噪声门限：单通道强度 <15% 视为未触摸（Si12T 底噪）
    int touch_votes = 0;             // 连续原始触摸读数计数（按下消抖）
    int clean_votes = 0;             // 连续干净读数计数（松开消抖）

    // Returns a gesture name or nullptr.
    const char* update(const uint8_t intensity[3])
    {
        // 真机底噪会让强度在 0 附近抖动，Press/Release 幻影连发、把表情保持
        // 反复冲掉：门限 + 3 次连续投票（50ms 周期 => 150ms 确认）才认状态翻转。
        const bool raw = intensity[0] >= floor || intensity[1] >= floor || intensity[2] >= floor;
        if (raw) {
            if (touch_votes < 8) ++touch_votes;
            clean_votes = 0;
        } else {
            if (clean_votes < 8) ++clean_votes;
            touch_votes = 0;
        }
        const bool touched = state == TouchState::Idle ? touch_votes >= 3 : clean_votes < 3;
        uint8_t v[3] = {0, 0, 0};
        int total = 0;
        for (int i = 0; i < 3; ++i) {
            v[i] = intensity[i] >= floor ? intensity[i] : 0;
            total += v[i];
        }
        int pos = 0;
        if (total > 0) {
            pos = (v[0] * -100 + v[1] * 0 + v[2] * 100) / total;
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
    // W9 拿起检测：mag 偏离静息窗口（[1.25,1.8]∪[0.3,0.75]）持续 3 拍（~300ms）
    // 触发 pickup；回到静息窗口（0.85~1.15）复位锁存。摇晃（>1.8/<0.3）优先。
    int offwin = 0;
    bool picked = false;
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
                offwin = 0;
            } else if (mag >= 1.25f || mag <= 0.75f) {
                above = 0;
                shaking = false;
                if (!picked && ++offwin >= 3) {
                    picked = true;
                    ControlEngine::instance().on_imu_pickup();
                }
            } else {
                above = 0;
                shaking = false;
                offwin = 0;
                if (mag >= 0.85f && mag <= 1.15f) {
                    picked = false;   // 放回桌面静息后才允许再次触发
                }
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
