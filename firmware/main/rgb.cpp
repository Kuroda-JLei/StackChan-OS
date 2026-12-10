#include "rgb.h"

#include <cmath>
#include <cstring>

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
                    case 1: {  // 静谧冰蓝 Icy Blue (Morandi, low saturation)
                        const float v = 0.18f + 0.16f * (0.5f + 0.5f * std::sin(t * 0.9f));
                        c = hsv(198.0f, 0.38f, v);
                        break;
                    }
                    case 2: {  // 暖阳琥珀 Amber Warm
                        const float v = 0.20f + 0.20f * (0.5f + 0.5f * std::sin(t * 0.7f + phase));
                        c = hsv(34.0f, 0.52f, v);
                        break;
                    }
                    case 3: {  // 柔光薄荷绿 Mint
                        const float v = 0.16f + 0.16f * (0.5f + 0.5f * std::sin(t * 0.8f + phase * 2.0f));
                        c = hsv(150.0f, 0.40f, v);
                        break;
                    }
                    case 4: {  // 微醺落日粉 Sunset Pink
                        const float v = 0.18f + 0.18f * (0.5f + 0.5f * std::sin(t * 0.6f + phase));
                        c = hsv(340.0f, 0.45f, v);
                        break;
                    }
                    case 5: {  // 深夜月光微白 Moonlight (dim, almost white)
                        const float v = 0.08f + 0.06f * (0.5f + 0.5f * std::sin(t * 0.4f));
                        c = hsv(210.0f, 0.12f, v);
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

int rgb_preset_for_emotion(const char* emotion)
{
    if (!emotion) {
        return 1;
    }
    if (std::strcmp(emotion, "happy") == 0) return 2;      // 暖阳琥珀
    if (std::strcmp(emotion, "surprised") == 0) return 3;  // 柔光薄荷绿
    if (std::strcmp(emotion, "sad") == 0) return 4;        // 微醺落日粉
    if (std::strcmp(emotion, "shy") == 0) return 4;        // 害羞腮红：落日粉
    if (std::strcmp(emotion, "love") == 0) return 2;       // 爱心眼：暖阳琥珀
    if (std::strcmp(emotion, "sleepy") == 0) return 5;     // 深夜月光
    return 1;                                              // 静谧冰蓝
}
