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

private:
    void set_window(int x0, int y0, int x1, int y1);
    void draw_char(int x, int y, char c, int scale, uint16_t color);

    void* io_ = nullptr;
    uint16_t* fb_ = nullptr;
    int width_ = 0;
    int height_ = 0;
};
