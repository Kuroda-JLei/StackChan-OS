#pragma once

#include <cstdint>

// Minimal ILI9342C 320x240 SPI status display with a self-contained bitmap font.
class Display {
public:
    bool init();

    void fill_rect(int x, int y, int w, int h, uint16_t color);
    void draw_text(int x, int y, const char* text, int scale, uint16_t color);
    void flush();

    // Render the whole status frame.
    void render_status(int battery, bool charging, bool net_online, const char* client,
                       const char* ip, float yaw, float pitch);

    // P2 vector face. emotion: neutral/happy/surprised/sad/sleepy/dizzy.
    // 审美红线：机身屏画面只允许表情，无常驻状态文字（电量/在线仅 Web 端展示）。
    void render_face(const char* emotion, int battery, bool charging, bool online, bool blink = false);

private:
    void set_window(int x0, int y0, int x1, int y1);
    void draw_char(int x, int y, char c, int scale, uint16_t color);
    void draw_circle(int cx, int cy, int r, uint16_t color);
    void draw_bar(int x, int y, int w, int h, uint16_t color) { fill_rect(x, y, w, h, color); }

    void* io_ = nullptr;
    uint16_t* fb_ = nullptr;
    int width_ = 0;
    int height_ = 0;
};
