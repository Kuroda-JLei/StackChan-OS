#include "display.h"

#include <cmath>
#include <cstdio>
#include <string>

#include "board_pins.h"
#include "font8x16.h"

#include "driver/spi_master.h"
#include "esp_heap_caps.h"
#include "esp_lcd_io_spi.h"
#include "esp_lcd_panel_io.h"
#include "esp_log.h"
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
    bus.max_transfer_sz = width_ * height_ * sizeof(uint16_t);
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
    set_window(0, 0, width_ - 1, height_ - 1);
    esp_lcd_panel_io_tx_color((esp_lcd_panel_io_handle_t)io_, 0x2C, fb_,
                              (size_t)width_ * height_ * sizeof(uint16_t));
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

void Display::render_face(const char* emotion, int battery, bool charging, bool online, bool blink)
{
    // 审美红线（老板 2026-12-04）：机身屏 100% 纯黑只留表情，无常驻电量/在线文字。
    // battery/charging/online 暂不参与绘制，保留签名以兼容既有调用点。
    (void)battery;
    (void)charging;
    (void)online;

    const std::string e = emotion ? emotion : "neutral";

    fill_rect(0, 0, width_, height_, kBg);

    // 双眼跨度 (cxR+r)-(cxL-r) = 184px = 57.5% 屏宽（红线 55%~65%）。
    const int eye_y = 86;
    const int cxL = 88;
    const int cxR = 232;
    const int r = (e == "surprised") ? 24 : 20;
    const int mouth_y = 162;

    if (blink || e == "sleepy") {
        // 闭眼/眨眼：一条利落横线，宽度与睁眼态等效（双眼跨度不变）
        draw_bar(cxL - 22, eye_y - 3, 44, 6, kFg);
        draw_bar(cxR - 22, eye_y - 3, 44, 6, kFg);
    } else if (e == "happy") {
        // 开心：上扬月牙 ^ ^（与睁眼态等效跨度 ±20）
        for (int x = -20; x <= 20; x += 2) {
            const int yy = eye_y + 6 - (400 - x * x) / 26;
            draw_bar(cxL + x, yy, 3, 5, kFg);
            draw_bar(cxR + x, yy, 3, 5, kFg);
        }
    } else if (e == "dizzy") {
        // 眩晕：两只 X
        for (int d = -18; d <= 18; d += 3) {
            draw_bar(cxL + d, eye_y + d, 3, 3, kFg);
            draw_bar(cxL + d, eye_y - d, 3, 3, kFg);
            draw_bar(cxR + d, eye_y + d, 3, 3, kFg);
            draw_bar(cxR + d, eye_y - d, 3, 3, kFg);
        }
    } else {
        // neutral / sad / surprised：实心圆眼（surprised 更大一圈）
        draw_circle(cxL, eye_y, r, kFg);
        draw_circle(cxR, eye_y, r, kFg);
    }

    // 嘴部（纵向包围盒到 ~186px：眼顶 66 → 嘴底 186 = 120px = 50% 屏高）
    if (e == "happy") {
        for (int x = -46; x <= 46; x += 2) {
            const float t = (float)x / 46.0f;
            draw_bar(160 + x, (int)(mouth_y + 16 * (1 - t * t)), 3, 4, kFg);
        }
    } else if (e == "sad") {
        for (int x = -46; x <= 46; x += 2) {
            const float t = (float)x / 46.0f;
            draw_bar(160 + x, (int)(mouth_y + 16 - 16 * (1 - t * t)), 3, 4, kFg);
        }
    } else if (e == "surprised") {
        for (int a = 0; a < 24; ++a) {  // O 形嘴轮廓（8 分圆近似）
            const float ang = (float)a / 24.0f * 6.283f;
            draw_bar(160 + (int)(14 * std::cos(ang)), mouth_y + 8 + (int)(18 * std::sin(ang)), 3, 3, kFg);
        }
    } else if (e == "sleepy" || blink) {
        draw_bar(146, mouth_y + 6, 28, 4, kDim);
    } else if (e == "dizzy") {
        // 晕开的波浪嘴
        for (int x = -40; x <= 40; x += 2) {
            const int dy = (int)(6 * std::sin((float)x / 9.0f));
            draw_bar(160 + x, mouth_y + 6 + dy, 3, 3, kFg);
        }
    } else {
        draw_bar(138, mouth_y + 4, 44, 6, kFg);
    }

    flush();
}
