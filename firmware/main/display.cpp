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
    // 视频参考：近黑屏幕、小白点眼睛、短横线嘴；不显示常驻状态文字。
    // battery/charging/online 暂不参与绘制，保留签名以兼容既有调用点。
    (void)battery;
    (void)charging;
    (void)online;

    const std::string e = emotion ? emotion : "neutral";
    const float t = static_cast<float>(esp_timer_get_time() / 1000000.0);
    const int dx = static_cast<int>(std::round(std::sin(t * 0.67f) * 1.2f));
    const int dy = static_cast<int>(std::round(std::sin(t * 1.25f) * 0.6f));
    const uint16_t ink = rgb565(238, 237, 240);

    fill_rect(0, 0, width_, height_, rgb565(19, 18, 23));

    // 与网页参考脸共用锚点：眼睛 (116,105)/(204,105)，嘴线 y=139。
    const int eye_y = 105 + dy;
    const int cxL = 116 + dx;
    const int cxR = 204 + dx;
    const int r = (e == "surprised") ? 8 : 6;
    const int mouth_y = 139;

    if (blink || e == "sleepy") {
        // 闭眼/眨眼：小点压成短横线，不改变眼距。
        draw_bar(cxL - 6, eye_y - 1, 12, 2, ink);
        draw_bar(cxR - 6, eye_y - 1, 12, 2, ink);
    } else if (e == "happy") {
        // 开心：两条小弧线，保持视频里的克制比例。
        for (int x = -9; x <= 9; ++x) {
            const int yy = eye_y - (81 - x * x) / 15;
            draw_bar(cxL + x, yy, 2, 3, ink);
            draw_bar(cxR + x, yy, 2, 3, ink);
        }
    } else if (e == "dizzy") {
        // 眩晕：两只小 X。
        for (int d = -6; d <= 6; ++d) {
            draw_bar(cxL + d, eye_y + d, 2, 2, ink);
            draw_bar(cxL + d, eye_y - d, 2, 2, ink);
            draw_bar(cxR + d, eye_y + d, 2, 2, ink);
            draw_bar(cxR + d, eye_y - d, 2, 2, ink);
        }
    } else {
        // neutral / sad / surprised：实心小圆眼。
        draw_circle(cxL, eye_y, r, ink);
        draw_circle(cxR, eye_y, r, ink);
    }

    // 短嘴线居中，表情变化限制在原有锚点附近。
    if (e == "happy" || e == "sad") {
        const int direction = e == "happy" ? 1 : -1;
        for (int x = -26; x <= 26; ++x) {
            const float u = static_cast<float>(x) / 26.0f;
            draw_bar(160 + x, static_cast<int>(mouth_y + direction * 5 * (1 - u * u)), 2, 3, ink);
        }
    } else if (e == "surprised") {
        for (int a = 0; a < 40; ++a) {  // 小 O 形嘴轮廓。
            const float ang = static_cast<float>(a) / 40.0f * 6.283f;
            draw_bar(160 + static_cast<int>(7 * std::cos(ang)), mouth_y + static_cast<int>(10 * std::sin(ang)), 2, 2, ink);
        }
    } else if (e == "sleepy" || blink) {
        draw_bar(139, mouth_y, 42, 3, ink);
    } else if (e == "dizzy") {
        // 晕开的短波浪嘴。
        for (int x = -25; x <= 25; ++x) {
            const int offset = static_cast<int>(3 * std::sin(static_cast<float>(x) / 7.0f));
            draw_bar(160 + x, mouth_y + offset, 2, 3, ink);
        }
    } else {
        draw_bar(132, mouth_y, 56, 3, ink);
    }

    flush();
}
