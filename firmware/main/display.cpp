#include "display.h"

#include <cmath>
#include <cstdio>
#include <cstring>

#include "board_pins.h"
#include "font8x16.h"

#include "driver/spi_master.h"
#include "esp_heap_caps.h"
#include "esp_lcd_io_spi.h"
#include "esp_lcd_panel_io.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const char* TAG = "display";

namespace {
constexpr uint16_t rgb565(uint8_t r, uint8_t g, uint8_t b)
{
    return (uint16_t)(((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3));
}
constexpr uint16_t kBg       = 0x0000;
constexpr uint16_t kFg       = 0xFFFF;
constexpr uint16_t kDim      = 0x8410;  // grey
constexpr uint16_t kGreen    = 0x07E0;
constexpr uint16_t kRed      = 0xF800;
constexpr uint16_t kYellow   = 0xFFE0;
constexpr uint16_t kCyan     = 0x07FF;
constexpr uint16_t kPanel    = 0x2104;

// flush() 的分带行数。fb_ 在 PSRAM（非 DMA-capable），SPI 驱动会为每笔 color 事务
// 分配一块等长的 MALLOC_CAP_DMA 临时缓冲，并一直持有到下次 tx_param/tx_color 回收事务。
// 整帧一发就是 320*240*2=153600 字节常驻内部 RAM（占内部堆 54%），Wi-Fi 因此 NO_MEM。
// 20 行一条带 = 320*20*2=12800 字节（32 字节对齐的整数倍），240/20=12 带整除。
constexpr int kBandLines = 20;

// 7x6 像素爱心点阵（.XX.XX. / XXXXXXX / XXXXXXX / .XXXXX. / ..XXX.. / ...X...）：
// 桃心眼（喜爱）与飘心（摸头/害羞）共用同一份点阵，同 web pet_renderer.js HEART_ROWS。
constexpr uint8_t kHeartRows[6] = {0x36, 0x7F, 0x7F, 0x3E, 0x1C, 0x08};

struct LcdInitCmd {
    uint8_t cmd;
    uint8_t data[15];
    uint8_t len;
    uint16_t delay_ms;
};

// ILI9342C/E bring-up sequence (verified on working hardware).
constexpr LcdInitCmd kInit[] = {
    {0xDD, {0x01}, 1, 0},
    {0x3A, {0x55}, 1, 0},
    {0x21, {}, 0, 0},
    {0x36, {0x08}, 1, 0},
    {0xD5, {0x00}, 1, 0},
    {0xB1, {0x22}, 1, 0},
    {0xC8, {0x38}, 1, 0},
    {0xCB, {0x1C}, 1, 0},
    {0xC9, {0x1A}, 1, 0},
    {0xCA, {0x1A}, 1, 0},
    {0xB7, {0x5A, 0x41, 0x11, 0x19}, 4, 0},
    {0xE4, {0x04, 0x08, 0x11, 0x06, 0x12, 0x07, 0x3A, 0x76, 0x47, 0x07, 0x0F, 0x0A, 0x11, 0x19, 0x05}, 15, 0},
    {0xE5, {0x02, 0x03, 0x07, 0x06, 0x12, 0x07, 0x36, 0x5F, 0x48, 0x06, 0x10, 0x0C, 0x16, 0x14, 0x09}, 15, 0},
    {0x11, {}, 0, 120},
    {0x29, {}, 0, 120},
};
}  // namespace

bool Display::init()
{
    width_  = boards::kLcdWidth;
    height_ = boards::kLcdHeight;

    spi_bus_config_t bus = {};
    bus.mosi_io_num     = boards::kLcdMosi;
    bus.miso_io_num     = GPIO_NUM_NC;
    bus.sclk_io_num     = boards::kLcdSclk;
    bus.quadwp_io_num   = GPIO_NUM_NC;
    bus.quadhd_io_num   = GPIO_NUM_NC;
    // 只按「一条带」申请总线能力：见 kBandLines 注释。给整帧会让驱动按 153600 字节
    // 备 DMA 缓冲，直接吃掉半个内部堆。
    bus.max_transfer_sz = width_ * kBandLines * sizeof(uint16_t);
    esp_err_t err = spi_bus_initialize(SPI3_HOST, &bus, SPI_DMA_CH_AUTO);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "spi_bus_initialize: %s", esp_err_to_name(err));
        return false;
    }

    esp_lcd_panel_io_spi_config_t io_cfg = {};
    io_cfg.cs_gpio_num       = boards::kLcdCs;
    io_cfg.dc_gpio_num       = boards::kLcdDc;
    io_cfg.spi_mode          = 2;
    io_cfg.pclk_hz           = 40 * 1000 * 1000;
    io_cfg.trans_queue_depth = 10;
    io_cfg.lcd_cmd_bits      = 8;
    io_cfg.lcd_param_bits    = 8;
    // R1c 注：SPI io 配置无 swap_color_bytes（仅 i80 有），字节交换在 flush() 内做，见下。
    esp_lcd_panel_io_handle_t io = nullptr;
    err = esp_lcd_new_panel_io_spi((esp_lcd_spi_bus_handle_t)SPI3_HOST, &io_cfg, &io);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "new_panel_io_spi: %s", esp_err_to_name(err));
        return false;
    }
    io_ = io;

    for (const auto& c : kInit) {
        const void* d = c.len ? c.data : nullptr;
        esp_lcd_panel_io_tx_param(io, c.cmd, d, c.len);
        if (c.delay_ms) {
            vTaskDelay(pdMS_TO_TICKS(c.delay_ms));
        }
    }

    size_t bytes = (size_t)width_ * height_ * sizeof(uint16_t);
    fb_ = (uint16_t*)heap_caps_malloc(bytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!fb_) {
        fb_ = (uint16_t*)heap_caps_malloc(bytes, MALLOC_CAP_DEFAULT);
    }
    if (!fb_) {
        ESP_LOGE(TAG, "framebuffer alloc failed (%u bytes)", (unsigned)bytes);
        return false;
    }
    fill_rect(0, 0, width_, height_, kBg);
    flush();
    ESP_LOGI(TAG, "ILI9342 %dx%d ready", width_, height_);
    return true;
}

void Display::set_window(int x0, int y0, int x1, int y1)
{
    uint8_t c[4] = {(uint8_t)(x0 >> 8), (uint8_t)(x0 & 0xFF), (uint8_t)(x1 >> 8), (uint8_t)(x1 & 0xFF)};
    esp_lcd_panel_io_tx_param((esp_lcd_panel_io_handle_t)io_, 0x2A, c, 4);
    uint8_t r[4] = {(uint8_t)(y0 >> 8), (uint8_t)(y0 & 0xFF), (uint8_t)(y1 >> 8), (uint8_t)(y1 & 0xFF)};
    esp_lcd_panel_io_tx_param((esp_lcd_panel_io_handle_t)io_, 0x2B, r, 4);
}

void Display::fill_rect(int x, int y, int w, int h, uint16_t color)
{
    if (!fb_) {
        return;
    }
    for (int yy = y; yy < y + h; ++yy) {
        if (yy < 0 || yy >= height_) {
            continue;
        }
        for (int xx = x; xx < x + w; ++xx) {
            if (xx < 0 || xx >= width_) {
                continue;
            }
            fb_[yy * width_ + xx] = color;
        }
    }
}

void Display::draw_char(int x, int y, char ch, int scale, uint16_t color)
{
    if (!fb_ || ch < FONT8X16_FIRST || ch > FONT8X16_LAST) {
        return;
    }
    const uint8_t* glyph = kFont8x16[ch - FONT8X16_FIRST];
    for (int row = 0; row < FONT8X16_H; ++row) {
        uint8_t bits = glyph[row];
        for (int col = 0; col < FONT8X16_W; ++col) {
            if (!(bits & (0x80 >> col))) {
                continue;
            }
            for (int sy = 0; sy < scale; ++sy) {
                for (int sx = 0; sx < scale; ++sx) {
                    int px = x + col * scale + sx;
                    int py = y + row * scale + sy;
                    if (px >= 0 && px < width_ && py >= 0 && py < height_) {
                        fb_[py * width_ + px] = color;
                    }
                }
            }
        }
    }
}

void Display::draw_text(int x, int y, const char* text, int scale, uint16_t color)
{
    int cx = x;
    for (const char* p = text; *p; ++p) {
        draw_char(cx, y, *p, scale, color);
        cx += FONT8X16_W * scale;
    }
}

void Display::flush()
{
    if (!io_ || !fb_) {
        return;
    }
    // R1c 紫屏实锤：ILI9342 经 SPI 要大端 RGB565，fb_ 为小端；tx_color 按内存字节序直发。
    // IDF v5.5.4 SPI io 无 swap_color_bytes（仅 i80 有），等价地在发送前原地交换。
    // 安全前提：render_status/render_face 每帧 fill_rect 全屏覆写 fb_（已逐行核实）。
    const size_t px_total = (size_t)width_ * height_;
    for (size_t i = 0; i < px_total; ++i) {
        fb_[i] = __builtin_bswap16(fb_[i]);
    }
    // 分带发送（2026-12-07 内存取证后加）：
    // tx_color 走 spi_device_queue_trans 是异步的，驱动为它备的 DMA 临时缓冲要等下一次
    // tx_param/tx_color 调 spi_device_get_trans_result 才释放。每带先 set_window 正好顺带
    // 回收上一带的 inflight 事务，所以任意时刻只钉一条带。
    const uint64_t t0 = esp_timer_get_time();
    for (int y = 0; y < height_; y += kBandLines) {
        const int lines = (height_ - y < kBandLines) ? (height_ - y) : kBandLines;
        set_window(0, y, width_ - 1, y + lines - 1);
        esp_lcd_panel_io_tx_color((esp_lcd_panel_io_handle_t)io_, 0x2C,
                                  fb_ + (size_t)y * width_,
                                  (size_t)width_ * lines * sizeof(uint16_t));
    }
    const uint64_t dt = esp_timer_get_time() - t0;
    if (dt > flush_us_max_) {
        flush_us_max_ = dt;
    }
    flush_us_sum_ += dt;
    ++flush_n_;
}

void Display::take_flush_stats(uint32_t* n, uint32_t* max_us, uint32_t* avg_us)
{
    if (n) {
        *n = flush_n_;
    }
    if (max_us) {
        *max_us = (uint32_t)(flush_us_max_ > 0xFFFFFFFFull ? 0xFFFFFFFFull : flush_us_max_);
    }
    if (avg_us) {
        *avg_us = flush_n_ ? (uint32_t)(flush_us_sum_ / flush_n_) : 0u;
    }
    flush_n_ = 0;
    flush_us_max_ = 0;
    flush_us_sum_ = 0;
}

void Display::render_status(int battery, bool charging, bool net_online, const char* client,
                            const char* ip, float yaw, float pitch)
{
    char buf[48];
    fill_rect(0, 0, width_, height_, kBg);

    // Header
    fill_rect(0, 0, width_, 36, kPanel);
    draw_text(10, 10, "STACKCHAN-OS", 2, kFg);
    draw_text(230, 12, "P0", 2, kCyan);

    // Battery
    draw_text(12, 48, "BATTERY", 2, kDim);
    snprintf(buf, sizeof(buf), "%3d%%", battery < 0 ? 0 : battery);
    draw_text(12, 72, buf, 3, charging ? kYellow : kFg);
    // battery bar
    int bw = 180, bh = 22, bx = 120, by = 72;
    fill_rect(bx, by, bw, bh, kDim);
    fill_rect(bx + 2, by + 2, bw - 4, bh - 4, kBg);
    int fillw = (battery < 0 ? 0 : battery) * (bw - 6) / 100;
    if (fillw > 0) {
        fill_rect(bx + 3, by + 3, fillw, bh - 6, charging ? kYellow : kGreen);
    }

    draw_text(12, 108, charging ? "CHG: CHARGING" : "CHG: NO", 2, charging ? kYellow : kDim);

    draw_text(12, 136, "NET:", 2, kDim);
    draw_text(72, 136, net_online ? "ONLINE" : "OFFLINE", 2, net_online ? kGreen : kRed);

    draw_text(12, 164, "CLIENT:", 2, kDim);
    draw_text(100, 164, client, 2, kFg);

    draw_text(12, 192, "IP:", 2, kDim);
    draw_text(52, 192, ip, 2, kFg);

    snprintf(buf, sizeof(buf), "YAW %+6.1f  PITCH %5.1f", yaw, pitch);
    draw_text(12, 216, buf, 1, kCyan);

    flush();
}

void Display::draw_circle(int cx, int cy, int r, uint16_t color)
{
    if (!fb_) {
        return;
    }
    for (int y = -r; y <= r; ++y) {
        for (int x = -r; x <= r; ++x) {
            if (x * x + y * y > r * r) {
                continue;
            }
            const int px = cx + x;
            const int py = cy + y;
            if (px >= 0 && px < width_ && py >= 0 && py < height_) {
                fb_[py * width_ + px] = color;
            }
        }
    }
}

void Display::draw_ellipse(float cx, float cy, float rx, float ry, float shear, uint16_t color)
{
    if (!fb_ || ry < 0.5f || rx < 0.5f) {
        return;
    }
    const int iry = (int)std::ceil(ry);
    for (int dy = -iry; dy <= iry; ++dy) {
        const float v = (float)dy / ry;
        if (v * v > 1.0f) {
            continue;
        }
        const float halfw = rx * std::sqrt(1.0f - v * v);
        const int x0 = (int)std::lround(cx - halfw + dy * shear);
        const int x1 = (int)std::lround(cx + halfw + dy * shear);
        fill_rect(x0, (int)std::lround(cy) + dy, x1 - x0 + 1, 1, color);
    }
}

void Display::draw_heart(int x, int y, int scale, uint16_t color)
{
    // 7x6 像素爱心：.XX.XX. / XXXXXXX / XXXXXXX / .XXXXX. / ..XXX.. / ...X...
    for (int r = 0; r < 6; ++r) {
        for (int c = 0; c < 7; ++c) {
            if (kHeartRows[r] & (0x40 >> c)) {
                fill_rect(x + c * scale, y + r * scale, scale, scale, color);
            }
        }
    }
}

namespace {
// [rx, ry, mouthW, curve, open, gx, gy] —— 与 web/js/pet_renderer.js POSES 逐项一致。
constexpr float kPoses[14][7] = {
    /*neutral*/   {12, 13, 26, 0, 0, 0, 0},
    /*happy*/     {14, 10, 34, 7.0f, 0, 0, -1},
    /*thinking*/  {11, 12, 16, 0, 0, 6, -4},
    /*speaking*/  {12, 13, 28, 2.8f, 5, 0, 0},
    /*sleepy*/    {13, 3.6f, 16, 0.5f, 0, 0, 4},
    /*surprised*/ {13, 17, 11, 0, 10, 0, -2},
    /*sad*/       {11, 9, 20, -4.8f, 0, 0, 3},
    /*dizzy*/     {12, 12, 20, -1.5f, 1, 0, 0},
    /*shy*/       {12, 9, 20, 4.5f, 0, 0, 2},
    /*love*/      {14, 14, 30, 8, 0, 0, -1},
    /*angry*/     {12, 8, 18, -5, 0, 0, 0},
    /*curious*/   {12, 15, 14, 0, 4, 4, -3},
    /*proud*/     {13, 11, 32, 6.5f, 0, 3, -1},
    /*focused*/   {13, 8.5f, 22, 1.5f, 0, 0, 0},
};

int emotion_index(const char* e)
{
    if (!e) return 0;
    if (!std::strcmp(e, "happy")) return 1;
    if (!std::strcmp(e, "thinking")) return 2;
    if (!std::strcmp(e, "speaking")) return 3;
    if (!std::strcmp(e, "sleepy")) return 4;
    if (!std::strcmp(e, "surprised")) return 5;
    if (!std::strcmp(e, "sad")) return 6;
    if (!std::strcmp(e, "dizzy")) return 7;
    if (!std::strcmp(e, "shy")) return 8;
    if (!std::strcmp(e, "love")) return 9;
    if (!std::strcmp(e, "angry")) return 10;
    if (!std::strcmp(e, "curious")) return 11;
    if (!std::strcmp(e, "proud")) return 12;
    if (!std::strcmp(e, "focused")) return 13;
    return 0;
}

// 眨眼时长：惊讶不眨；开心/困倦/喜爱慢眨 300ms；其余 180ms（web blinkDurFor）。
uint32_t blink_dur_for(int idx)
{
    if (idx == 5) return 0;
    return (idx == 1 || idx == 4 || idx == 9) ? 300000 : 180000;
}

float randf()
{
    return (float)(esp_random() & 0xFFFFFF) / 16777216.0f;
}

float followf(float a, float b, float dt, float speed)
{
    return a + (b - a) * (1.0f - std::exp(-dt * speed));
}

float smoothf(float x)
{
    return x * x * (3.0f - 2.0f * x);
}

float clampf(float v, float lo, float hi)
{
    return v < lo ? lo : (v > hi ? hi : v);
}
}  // namespace

void Display::render_face(const char* emotion, bool petting, float gaze_bx, float gaze_by,
                          const float* pose_override)
{
    // 视频参考审美：近黑底、胶囊眼、短嘴；无常驻状态文字。
    const uint16_t ink = rgb565(245, 247, 250);
    const uint16_t kBlush = rgb565(233, 110, 128);
    const uint16_t kHeart = rgb565(255, 96, 122);
    constexpr int kEyeSpan = 64;   // 双眼中心 160±64
    constexpr int kEyeY = 96;
    constexpr int kMouthY = 152;

    const int eidx = emotion_index(emotion);
    const uint64_t now = (uint64_t)esp_timer_get_time();
    float dt = last_frame_us_ ? (float)(now - last_frame_us_) / 1e6f : 0.0f;
    dt = clampf(dt, 0.0f, 0.1f);
    const bool first = (last_frame_us_ == 0);
    last_frame_us_ = now;
    const float t = (float)now / 1e6f;

    // ---- 表情切换：姿态目标换 + 耦合一次眨眼（惊讶改为清掉进行中的眨眼）----
    if (eidx != emotion_idx_ || first) {
        emotion_idx_ = eidx;
        const uint32_t d = blink_dur_for(eidx);
        if (d == 0) {
            blink_dur_us_ = 0;
        } else if (now - last_blink_us_ > 400000) {
            blink_start_us_ = now;
            blink_dur_us_ = d;
            last_blink_us_ = now;
        }
    }
    if (first) {
        const float* init = pose_override ? pose_override : kPoses[eidx];
        for (int i = 0; i < 7; ++i) pose_[i] = init[i];
        next_blink_us_ = now + 2000000;
        next_gaze_us_ = now + 1500000;
    }

    // ---- 姿态一阶阻尼（speed 12）；face_pose 覆盖时以覆盖参数为目标 ----
    const float* target = pose_override ? pose_override : kPoses[eidx];
    for (int i = 0; i < 7; ++i) {
        pose_[i] = followf(pose_[i], target[i], dt, 12.0f);
    }

    // ---- 眨眼调度：间隔 2.2~5.4s，20% 连眨两下 ----
    if (now >= next_blink_us_) {
        const uint32_t d = blink_dur_for(eidx);
        if (d > 0) {
            blink_start_us_ = now;
            blink_dur_us_ = d;
            last_blink_us_ = now;
            next_blink_us_ = now + (randf() < 0.2f ? 320000 : (uint64_t)(2200000 + randf() * 3200000));
        } else {
            next_blink_us_ = now + (uint64_t)(1200000 + randf() * 2000000);   // 惊讶跳过
        }
    }
    float blink = 1.0f;
    if (blink_dur_us_ > 0) {
        const float phase = (float)(now - blink_start_us_) / (float)blink_dur_us_;
        if (phase >= 0.0f && phase < 1.0f) {
            blink = phase < 0.34f ? 1.0f - smoothf(phase / 0.34f) : smoothf((phase - 0.34f) / 0.66f);
        }
    }
    const float h = blink < 0.1f ? 0.1f : blink;

    // ---- 眼神：随机游离 + 舵机跟随偏置 ----
    // 舵机跟随 ±12/±7px 为主导（P4c：肉眼明确可见眼睛看向头转的方向）；
    // 头偏离正中时游离衰减到 22% 并暂停重掷，静止居中后恢复 ±5/±3px 自然游离。
    const float bx = clampf(gaze_bx, -1.0f, 1.0f);
    const float by = clampf(gaze_by, -1.0f, 1.0f);
    const float bmag = std::sqrt(bx * bx + by * by);
    const float wander_k = bmag > 0.12f ? 0.22f : 1.0f;
    if (bmag <= 0.12f && now >= next_gaze_us_) {
        gaze_tx_ = (randf() - 0.5f) * 10.0f;
        gaze_ty_ = (randf() - 0.5f) * 6.0f;
        next_gaze_us_ = now + (randf() < 0.2f ? 180000 : (uint64_t)(800000 + randf() * 1800000));
    }
    const float tx = clampf(gaze_tx_ * wander_k + bx * 12.0f, -14.0f, 14.0f);
    const float ty = clampf(gaze_ty_ * wander_k + by * 7.0f, -8.0f, 8.0f);
    // 目标跳变 >3px 带一次眨眼（web blinkJump/blinkGuard）。
    const float jx = tx - gaze_x_, jy = ty - gaze_y_;
    if (jx * jx + jy * jy > 9.0f && now - last_blink_us_ > 400000 && blink_dur_for(eidx) > 0) {
        blink_start_us_ = now;
        blink_dur_us_ = blink_dur_for(eidx);
        last_blink_us_ = now;
    }
    gaze_x_ = followf(gaze_x_, tx, dt, 35.0f);
    gaze_y_ = followf(gaze_y_, ty, dt, 35.0f);

    // ---- speaking 口型电平：无真实音频电平，用双正弦模拟开合节奏 ----
    const float lvl_target = (eidx == 3)
        ? clampf((0.5f + 0.5f * std::sin(t * 8.5f)) * (0.7f + 0.3f * std::sin(t * 2.3f)), 0.0f, 1.0f)
        : 0.0f;
    audio_lvl_ = followf(audio_lvl_, lvl_target, dt, 24.0f);

    // ---- 呼吸：4.8s 周期 ±1.3px 纵向微浮 ----
    const float breath = std::sin(t * 6.2832f / 4.8f) * 1.3f;

    fill_rect(0, 0, width_, height_, rgb565(9, 10, 13));

    const float rx = pose_[0], ry = pose_[1], mouthW = pose_[2], curve = pose_[3];
    const float open = pose_[4], gx = pose_[5], gy = pose_[6];
    const float eye_y = kEyeY + gaze_y_ + gy + breath;

    for (int idx = 0; idx < 2; ++idx) {
        const float cx = (idx == 0 ? 160 - kEyeSpan : 160 + kEyeSpan) + gaze_x_ + gx;
        if (eidx == 1) {
            // 开心 ^ ^ 弯月眼：二次贝塞尔弧线（ctrl y-14h），线宽 ~5.4px。
            for (int i = 0; i <= 24; ++i) {
                const float u = (float)i / 24.0f * 2.0f - 1.0f;
                const float yy = eye_y + 3.0f + (1.0f - u * u) * 0.5f * (-14.0f * h - 3.0f);
                draw_circle((int)std::lround(cx + u * rx), (int)std::lround(yy), 3, ink);
            }
        } else if (eidx == 7) {
            // 头晕 X X：两条对角线随时间轻摆动。
            const float wob = std::sin(t / 0.12f + idx * 1.4f) * 0.16f;
            const float cw = std::cos(wob), sw = std::sin(wob);
            for (int d = -9; d <= 9; ++d) {
                const float x1 = cx + d * cw - d * sw, y1 = eye_y + d * sw + d * cw;
                const float x2 = cx + d * cw + d * sw, y2 = eye_y + d * sw - d * cw;
                draw_bar((int)std::lround(x1) - 1, (int)std::lround(y1) - 1, 3, 3, ink);
                draw_bar((int)std::lround(x2) - 1, (int)std::lround(y2) - 1, 3, 3, ink);
            }
        } else if (eidx == 6) {
            // 委屈：八字微倾胶囊（shear 近似旋转 ±0.34，P4c 拉开与常态差距）。
            const float tilt = idx == 0 ? -0.34f : 0.34f;
            draw_ellipse(cx, eye_y + 2, rx, ry * h * 0.85f > 2.0f ? ry * h * 0.85f : 2.0f, tilt, ink);
        } else if (eidx == 9) {
            // 喜爱：桃心眼（7x6 点阵，缩放 s=2.6×(0.45+0.55h)，眨眼时压扁）。
            const float s = 2.6f * (0.45f + 0.55f * h);
            const float hx = cx - 3.5f * s;
            const float hy = eye_y - 3.0f * s;
            const int cell = (int)std::ceil(s);
            for (int r = 0; r < 6; ++r) {
                for (int c = 0; c < 7; ++c) {
                    if (kHeartRows[r] & (0x40 >> c)) {
                        fill_rect((int)std::lround(hx + c * s), (int)std::lround(hy + r * s),
                                  cell, cell, ink);
                    }
                }
            }
        } else if (eidx == 12) {
            // 得意：左眼饱满胶囊，右眼眨成一条上扬弧（ctrl y-7h），线宽 ~5px。
            if (idx == 0) {
                draw_ellipse(cx, eye_y, rx, ry * h > 1.8f ? ry * h : 1.8f, 0.0f, ink);
            } else {
                for (int i = 0; i <= 24; ++i) {
                    const float u = (float)i / 24.0f * 2.0f - 1.0f;
                    const float yy = eye_y + 1.0f + (1.0f - u * u) * 0.5f * (-7.0f * h - 1.0f);
                    draw_circle((int)std::lround(cx + u * rx), (int)std::lround(yy), 2, ink);
                }
            }
        } else {
            // 饱满胶囊眼；thinking 大小眼（右眼 0.60 高、左眼上挑 3px）、curious 右眼 0.72 高。
            float eh = (eidx == 2 && idx == 1) ? ry * h * 0.60f : ry * h;
            if (eidx == 11 && idx == 1) {
                eh = ry * h * 0.72f;
            }
            const float ey = (eidx == 2 && idx == 0) ? eye_y - 3 : eye_y;
            draw_ellipse(cx, ey, rx, eh > 1.8f ? eh : 1.8f, 0.0f, ink);
            if (eidx == 13) {
                // 专注：眼内一颗朝视线方向的暗瞳孔，「盯着看」一眼可辨。
                const float pr = rx * 0.36f > 1.6f ? rx * 0.36f : 1.6f;
                draw_circle((int)std::lround(cx + gaze_x_ * 0.25f),
                            (int)std::lround(eye_y + gaze_y_ * 0.2f),
                            (int)std::lround(pr), rgb565(9, 10, 13));
            }
        }
    }

    // ---- 眉：拟人表情眉形（同 web pet_renderer.js 眉眼结构层）----
    if (eidx == 10) {
        // 傲娇：倒八字锐眉（内端下压、外端上挑），与委屈八字眉相反，线宽 ~4.6px。
        for (int idx = 0; idx < 2; ++idx) {
            const float x = (idx == 0 ? 160 - kEyeSpan : 160 + kEyeSpan) + gaze_x_ + gx;
            const float inner = idx == 0 ? 1.0f : -1.0f;
            const float ax = x - rx * 0.95f * inner;
            const float ay = eye_y - ry - 15.0f;
            const float bx = x + rx * 0.95f * inner;
            const float by = eye_y - ry - 5.0f;
            for (int i = 0; i <= 16; ++i) {
                const float u = (float)i / 16.0f;
                draw_circle((int)std::lround(ax + (bx - ax) * u),
                            (int)std::lround(ay + (by - ay) * u), 2, ink);
            }
        }
    } else if (eidx == 11 || eidx == 12) {
        // 好奇/得意：单侧挑眉（右眉上扬），线宽 ~4.2px。
        const float x = 160 + kEyeSpan + gaze_x_ + gx;
        for (int i = 0; i <= 20; ++i) {
            const float u = (float)i / 20.0f;
            const float om = 1.0f - u;
            const float bx = om * om * (x - rx * 0.8f) + 2.0f * om * u * x + u * u * (x + rx * 0.8f);
            const float by = om * om * (eye_y - ry - 12.0f)
                           + 2.0f * om * u * (eye_y - ry - 22.0f)
                           + u * u * (eye_y - ry - 12.0f);
            draw_circle((int)std::lround(bx), (int)std::lround(by), 2, ink);
        }
    }

    // ---- 嘴：情绪弧度 + 说话口型开合 ----
    const float mouth_open = open + audio_lvl_ * 9.0f;
    const float my = kMouthY + gaze_y_ * 0.3f + breath * 0.6f;
    if (eidx == 7 && mouth_open < 2.2f) {
        // 晕眩波浪嘴。
        for (int i = 0; i <= 16; ++i) {
            const float u = (float)i / 16.0f;
            const float mx = 160 - mouthW + mouthW * 2.0f * u;
            const float wy = my + std::sin(u * 3.1416f * 2.5f + t / 0.18f) * 3.4f;
            draw_bar((int)std::lround(mx) - 1, (int)std::lround(wy) - 1, 3, 3, ink);
        }
    } else {
        const int mw = (int)std::ceil(mouthW);
        for (int x = -mw; x <= mw; ++x) {
            const float u = mw > 0 ? (float)x / mouthW : 0.0f;
            const float s = 1.0f - u * u;
            if (s <= 0.0f) continue;
            const float ytop = my + s * (curve - mouth_open * 0.5f);
            const float ybot = my + s * (curve + mouth_open * 0.5f);
            if (mouth_open > 0.3f) {
                draw_bar(160 + x, (int)std::lround(ytop), 1,
                         (int)std::lround(ybot) - (int)std::lround(ytop) + 1, ink);
            } else {
                draw_bar(160 + x, (int)std::lround(my + s * curve) - 2, 1, 4, ink);
            }
        }
    }

    // ---- 摸头装饰：腮红 + 升起的小爱心 ----
    if (petting) {
        draw_ellipse(160 - kEyeSpan + gaze_x_, eye_y + 24, 9, 4, 0.0f, kBlush);
        draw_ellipse(160 + kEyeSpan + gaze_x_, eye_y + 24, 9, 4, 0.0f, kBlush);
        for (int i = 0; i < 2; ++i) {
            const float rise = std::fmod(t * 26.0f + i * 23.0f, 46.0f);
            const int hx = 160 + (i == 0 ? -44 : 34) + (int)(std::sin(t * 2.0f + i * 1.7f) * 6.0f);
            const int hy = 74 - (int)rise;
            if (hy > 8) {
                draw_heart(hx, hy, 2, kHeart);
            }
        }
    }

    // ---- 害羞/喜爱自带装饰：同样的腮红 + 升起的小爱心（不依赖摸头驱动）----
    // 参数与颜色与上面摸头段一致（腮红 kBlush / 爱心 kHeart），升起动画同一套节奏。
    if (eidx == 8 || eidx == 9) {
        draw_ellipse(160 - kEyeSpan + gaze_x_, eye_y + 24, 9, 4, 0.0f, kBlush);
        draw_ellipse(160 + kEyeSpan + gaze_x_, eye_y + 24, 9, 4, 0.0f, kBlush);
        for (int i = 0; i < 2; ++i) {
            const float rise = std::fmod(t * 26.0f + i * 23.0f, 46.0f);
            const int hx = 160 + (i == 0 ? -44 : 34) + (int)(std::sin(t * 2.0f + i * 1.7f) * 6.0f);
            const int hy = 74 - (int)rise;
            if (hy > 8) {
                draw_heart(hx, hy, 2, kHeart);
            }
        }
    }

    flush();
}
