#include "rgb.h"

#include <cmath>

#include "PY32IOExpander_Class.hpp"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

namespace {
constexpr int kLeds = 12;
m5::PY32IOExpander_Class* s_py32 = nullptr;
volatile int s_preset = 1;  // 0 off, 1..5

struct Rgb {
    uint8_t r, g, b;
};

Rgb hsv(float h, float s, float v)
{
    h = std::fmod(h, 360.0f);
    if (h < 0) h += 360.0f;
    const float c = v * s;
    const float x = c * (1 - std::fabs(std::fmod(h / 60.0f, 2.0f) - 1));
    const float m = v - c;
    float r = 0, g = 0, b = 0;
    if (h < 60) { r = c; g = x; }
    else if (h < 120) { r = x; g = c; }
    else if (h < 180) { g = c; b = x; }
    else if (h < 240) { g = x; b = c; }
    else if (h < 300) { r = x; b = c; }
    else { r = c; b = x; }
    return {(uint8_t)((r + m) * 255), (uint8_t)((g + m) * 255), (uint8_t)((b + m) * 255)};
}

void rgb_task(void*)
{
    float t = 0.0f;
    for (;;) {
        if (s_py32) {
            const int preset = s_preset;
            for (int i = 0; i < kLeds; ++i) {
                Rgb c{0, 0, 0};
                const float phase = (float)i / kLeds;
                switch (preset) {
                    case 1: {  // Aurora: cyan->violet breathing
                        const float v = 0.25f + 0.25f * (0.5f + 0.5f * std::sin(t * 1.1f));
                        c = hsv(180.0f + 60.0f * phase, 0.85f, v);
                        break;
                    }
                    case 2: {  // Sunset: warm orange breathing
                        const float v = 0.25f + 0.30f * (0.5f + 0.5f * std::sin(t * 0.8f + phase));
                        c = hsv(20.0f + 15.0f * phase, 0.95f, v);
                        break;
                    }
                    case 3: {  // Ocean: blue chase
                        const float head = std::fmod(t * 0.8f, 1.0f);
                        float d = std::fabs(phase - head);
                        if (d > 0.5f) d = 1.0f - d;
                        const float v = 1.0f - d * 1.6f;
                        c = hsv(205.0f, 0.95f, v < 0 ? 0 : v);
                        break;
                    }
                    case 4: {  // Forest: calm green
                        const float v = 0.20f + 0.20f * (0.5f + 0.5f * std::sin(t * 0.6f + phase * 3.0f));
                        c = hsv(125.0f, 0.8f, v);
                        break;
                    }
                    case 5: {  // Party: rainbow chase
                        c = hsv(t * 120.0f + phase * 300.0f, 0.9f, 0.7f);
                        break;
                    }
                    default:
                        break;
                }
                s_py32->setLedColor(i, c.r, c.g, c.b);
            }
            s_py32->refreshLeds();
        }
        t += 0.033f;
        vTaskDelay(pdMS_TO_TICKS(33));
    }
}
}  // namespace

void rgb_start(m5::PY32IOExpander_Class* py32)
{
    s_py32 = py32;
    xTaskCreatePinnedToCore(rgb_task, "rgb", 3072, nullptr, 2, nullptr, 1);
}

void rgb_set_preset(int preset)
{
    if (preset < 0) preset = 0;
    if (preset > 5) preset = 5;
    s_preset = preset;
}
