#include "camera_link.h"

#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "board_pins.h"
#include "control.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#if CONFIG_STACKCHAN_CAMERA_ENABLE

#include "esp_camera.h"
#include "img_converters.h"
#include "mbedtls/base64.h"

static const char* TAG = "camera";

static bool s_ok = false;

// Set by camera_link_request_snap() from the control task, consumed by
// camera_task. exchange() so two snaps never collapse into one.
static std::atomic<bool> s_snap_req{false};

// Contract budget (PROTOCOL.md:119): b64 decodes to <=64KB; vision_api accepts
// the encoded form up to 96KB. QVGA JPEG @quality 12 is typically 10-30KB.
constexpr size_t kJpegMax = 64 * 1024;
constexpr size_t kB64Cap = ((kJpegMax + 2) / 3) * 4 + 1;
constexpr size_t kFrameCap = 96 + kB64Cap;
constexpr int kPeriodMs = 200;       // 5fps JPEG upload hard cap
constexpr int kTrackPeriodMs = 80;   // ~12.5Hz onboard hand tracking loop

// Single reusable PSRAM envelope buffer: avoids per-frame 40-85KB internal RAM
// heap churn that would otherwise starve Wi-Fi/event-loop allocations.
static char* s_frame_buf = nullptr;

sensor_t* probe_sensor()
{
    sensor_t* s = esp_camera_sensor_get();
    if (!s) {
        ESP_LOGW(TAG, "no sensor detected");
        return nullptr;
    }
    // framesize 一起打：GC0308 走 subsample 时 sensor 窗口与驱动期望的 QVGA 不是一回事，
    // 只看 PID 判断不出几何对不对。
    ESP_LOGI(TAG, "sensor PID=0x%02x (GC0308 expect 0x9b) framesize=%d", s->id.PID,
             (int)s->status.framesize);
    return s;
}

bool camera_link_init()
{
    if (s_ok) {
        return true;
    }
    if (!s_frame_buf) {
        s_frame_buf = static_cast<char*>(
            heap_caps_malloc(kFrameCap, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
        if (!s_frame_buf) {
            ESP_LOGW(TAG, "PSRAM frame buffer alloc failed (%u B); camera disabled",
                     (unsigned)kFrameCap);
            return false;
        }
    }

    camera_config_t cfg = {};
    cfg.pin_pwdn     = -1;                    // tied on-board (CoreS3 schematic)
    cfg.pin_reset    = -1;
    cfg.pin_xclk     = boards::kCamXclk;
    cfg.pin_sccb_sda = -1;                    // reuse shared i2c_bus (SDA=12)
    cfg.pin_sccb_scl = -1;                    // reuse shared i2c_bus (SCL=11)
    cfg.sccb_i2c_port = 1;                    // i2c_bus owns I2C_NUM_1
    cfg.pin_d7 = boards::kCamY9;
    cfg.pin_d6 = boards::kCamY8;
    cfg.pin_d5 = boards::kCamY7;
    cfg.pin_d4 = boards::kCamY6;
    cfg.pin_d3 = boards::kCamY5;
    cfg.pin_d2 = boards::kCamY4;
    cfg.pin_d1 = boards::kCamY3;
    cfg.pin_d0 = boards::kCamY2;
    cfg.pin_vsync = boards::kCamVsync;
    cfg.pin_href  = boards::kCamHref;
    cfg.pin_pclk  = boards::kCamPclk;
    cfg.xclk_freq_hz = 20000000;
    cfg.ledc_timer   = LEDC_TIMER_0;
    cfg.ledc_channel = LEDC_CHANNEL_0;
    cfg.pixel_format = PIXFORMAT_RGB565;      // GC0308 native; JPEG via fmt2jpg
    cfg.frame_size   = FRAMESIZE_QVGA;        // 320x240
    cfg.jpeg_quality = 12;
    cfg.fb_count     = 2;
    cfg.fb_location  = CAMERA_FB_IN_PSRAM;
    cfg.grab_mode    = CAMERA_GRAB_LATEST;

    esp_err_t err = esp_camera_init(&cfg);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "esp_camera_init failed: %s (degraded, no camera cap)", esp_err_to_name(err));
        heap_caps_free(s_frame_buf);
        s_frame_buf = nullptr;
        return false;
    }
    if (!probe_sensor()) {
        esp_camera_deinit();
        heap_caps_free(s_frame_buf);
        s_frame_buf = nullptr;
        return false;
    }
    s_ok = true;
    ESP_LOGI(TAG, "camera ready (QVGA RGB565 -> JPEG -> TCP frame, 5fps, PSRAM buf=%u B)",
             (unsigned)kFrameCap);
    return true;
}

bool camera_link_available()
{
    return s_ok;
}

bool camera_link_request_snap()
{
    if (!s_ok) {
        return false;
    }
    s_snap_req.store(true, std::memory_order_relaxed);
    return true;
}

static bool track_hand_rgb565(const camera_fb_t* fb, float& nx, float& ny)
{
    if (!fb || fb->format != PIXFORMAT_RGB565 || fb->width < 80 || fb->height < 60) {
        return false;
    }
    constexpr int kCols = 40;
    constexpr int kRows = 30;
    static uint8_t prev_y[kCols * kRows];
    static bool has_prev = false;

    const int w = fb->width;
    const int h = fb->height;
    const int step_x = w / kCols;
    const int step_y = h / kRows;
    const uint16_t* px = reinterpret_cast<const uint16_t*>(fb->buf);

    double sum_w = 0.0;
    double sum_x = 0.0;
    double sum_y = 0.0;
    int skin_cnt = 0;

    for (int gy = 0; gy < kRows; ++gy) {
        const int py = gy * step_y + (step_y >> 1);
        const uint16_t* row = px + py * w;
        for (int gx = 0; gx < kCols; ++gx) {
            const int px_x = gx * step_x + (step_x >> 1);
            const uint16_t c = row[px_x];
            // ESP32-CAM RGB565 is big-endian on wire (swap bytes) or little-endian;
            // compute both byte orders? GC0308 RGB565 on ESP-S3 is big-endian (BE).
            const uint16_t be = static_cast<uint16_t>((c >> 8) | (c << 8));
            const int r = ((be >> 11) & 0x1F) * 255 / 31;
            const int g = ((be >> 5) & 0x3F) * 255 / 63;
            const int b = (be & 0x1F) * 255 / 31;

            const int y_luma = (77 * r + 150 * g + 29 * b) >> 8;
            const int cb = 128 + ((-43 * r - 85 * g + 128 * b) >> 8);
            const int cr = 128 + ((128 * r - 107 * g - 21 * b) >> 8);

            const int idx = gy * kCols + gx;
            const int diff = has_prev ? std::abs(y_luma - static_cast<int>(prev_y[idx])) : 0;
            prev_y[idx] = static_cast<uint8_t>(y_luma);

            const bool skin = (y_luma >= 45 && y_luma <= 235)
                           && (cb >= 77 && cb <= 130)
                           && (cr >= 133 && cr <= 178)
                           && (r > b + 12);
            if (!skin) {
                continue;
            }
            ++skin_cnt;
            const double w_pt = (diff >= 10) ? 2.5 : 1.0;
            sum_w += w_pt;
            sum_x += w_pt * ((static_cast<double>(gx) + 0.5) / kCols - 0.5) * 2.0;
            sum_y += w_pt * ((static_cast<double>(gy) + 0.5) / kRows - 0.5) * 2.0;
        }
    }
    has_prev = true;
    if (skin_cnt < 18 || sum_w < 1.0) {
        return false;
    }
    nx = static_cast<float>(sum_x / sum_w);
    ny = static_cast<float>(sum_y / sum_w);
    return true;
}

void push_frame(const uint8_t* jpg, size_t len, uint32_t seq)
{
    if (!s_frame_buf || len > kJpegMax) {
        return;
    }
    // Manual envelope in pre-allocated PSRAM buffer.
    // {"type":"frame","fmt":"jpg","seq":N,"t":MS,"b64":"<...>"}
    const uint64_t t_ms = (uint64_t)(esp_timer_get_time() / 1000);
    const size_t b64_cap = ((len + 2) / 3) * 4 + 1;
    if (96 + b64_cap > kFrameCap) {
        return;
    }
    int head = snprintf(s_frame_buf, kFrameCap,
        "{\"type\":\"frame\",\"fmt\":\"jpg\",\"seq\":%lu,\"t\":%llu,\"b64\":\"",
        (unsigned long)seq, (unsigned long long)t_ms);
    if (head <= 0) {
        return;
    }
    size_t out_len = 0;
    if (mbedtls_base64_encode((unsigned char*)s_frame_buf + head, kFrameCap - (size_t)head - 4,
                              &out_len, jpg, len) != 0) {
        return;
    }
    char* tail = s_frame_buf + head + out_len;
    *tail++ = (char)0x22;  // closing quote of b64
    *tail++ = (char)0x7D;  // }
    *tail = 0;
    ControlEngine::instance().broadcast_frame(std::string(s_frame_buf, (size_t)(tail - s_frame_buf)));
}

void camera_task(void*)
{
    // Let Wi-Fi / netif finish initializing before starting JPEG conversions.
    vTaskDelay(pdMS_TO_TICKS(1000));
    uint32_t seq = 0;
    int64_t last_jpg_us = 0;
    for (;;) {
        const bool track_on = ControlEngine::instance().vision_enabled();
        const bool tcp_on = ControlEngine::instance().has_tcp_link();
        // A snap is best-effort: without TCP there is no legal frame path
        // (control.cpp broadcast_frame / camera_link.h contract), so drop it
        // loudly instead of silently starving the JPEG queue.
        const bool snap = s_snap_req.exchange(false, std::memory_order_relaxed);
        if (snap && !tcp_on) {
            ESP_LOGW(TAG, "snap dropped: no TCP uplink (serial never carries frames)");
        }
        if (track_on || tcp_on) {
            camera_fb_t* fb = esp_camera_fb_get();
            if (fb) {
                if (track_on) {
                    float nx = 0.0f;
                    float ny = 0.0f;
                    if (track_hand_rgb565(fb, nx, ny)) {
                        float cur_yaw = 0.0f;
                        float cur_pitch = 0.0f;   // FW-8(a)：初值无意义，vision_pose 立刻覆盖
                        ControlEngine::instance().vision_pose(cur_yaw, cur_pitch);
                        const float pitch_mid = ControlEngine::instance().vision_pitch_mid();
                        const float img_yaw_err = nx * 24.0f;
                        const float img_pitch_err = -ny * 18.0f;
                        const float tgt_yaw = cur_yaw + img_yaw_err * 0.7f;
                        // FW-8(a)：零偏基准与 VisionPid 中位同源（原来写死 45°，实际中位 38°）。
                        const float tgt_pitch_off = (cur_pitch - pitch_mid) + img_pitch_err * 0.7f;
                        ControlEngine::instance().provide_vision_error(tgt_yaw, tgt_pitch_off);
                    }
                }
                const int64_t now_us = esp_timer_get_time();
                // snap bypasses the 5fps cap: one explicit request = one frame now.
                if (tcp_on && (snap || (now_us - last_jpg_us) >= static_cast<int64_t>(kPeriodMs) * 1000)) {
                    last_jpg_us = now_us;
                    uint8_t* jpg = nullptr;
                    size_t jpg_len = 0;
                    bool ok = fmt2jpg(fb->buf, fb->len, fb->width, fb->height,
                                      PIXFORMAT_RGB565, 12, &jpg, &jpg_len);
                    if (ok && jpg_len > kJpegMax) {
                        free(jpg);
                        jpg = nullptr;
                        ok = fmt2jpg(fb->buf, fb->len, fb->width, fb->height,
                                     PIXFORMAT_RGB565, 20, &jpg, &jpg_len);
                    }
                    if (ok && jpg && jpg_len <= kJpegMax) {
                        push_frame(jpg, jpg_len, seq++);
                    } else if (ok && jpg) {
                        ESP_LOGW(TAG, "frame still oversized (%u B), dropped", (unsigned)jpg_len);
                    }
                    free(jpg);
                }
                esp_camera_fb_return(fb);
            }
        }
        vTaskDelay(pdMS_TO_TICKS(track_on ? kTrackPeriodMs : kPeriodMs));
    }
}

void camera_link_start()
{
    if (!s_ok) {
        return;
    }
    if (xTaskCreatePinnedToCoreWithCaps(camera_task, "camera", 8192, nullptr, 3, nullptr, 1,
                                        MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT) != pdPASS) {
        xTaskCreatePinnedToCore(camera_task, "camera", 8192, nullptr, 3, nullptr, 1);
    }
}

#else

bool camera_link_init() { return false; }
bool camera_link_available() { return false; }
void camera_link_start() {}
bool camera_link_request_snap() { return false; }

#endif
