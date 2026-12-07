#pragma once

#include <cstdint>

// Minimal ILI9342C 320x240 SPI status display with a self-contained bitmap font.
class Display {
public:
    bool init();

    void fill_rect(int x, int y, int w, int h, uint16_t color);
    void draw_text(int x, int y, const char* text, int scale, uint16_t color);
    void flush();

    // 取走并清零 flush 统计（次数 / 最长微秒 / 平均微秒）。纯观测，用于验证分带后
    // 每帧耗时没有塌、且任意时刻只钉一条 DMA 带。
    void take_flush_stats(uint32_t* n, uint32_t* max_us, uint32_t* avg_us);

    // Render the whole status frame.
    void render_status(int battery, bool charging, bool net_online, const char* client,
                       const char* ip, float yaw, float pitch);

    // P3 vector face: port of web/js/pet_renderer.js (8 emotions, natural blink,
    // gaze drift + servo-follow bias, breathing bob, petting blush/hearts).
    // 审美红线：机身屏画面只允许表情，无常驻状态文字（电量/在线仅 Web 端展示）。
    // emotion: neutral/happy/surprised/sad/sleepy/dizzy/thinking/speaking (unknown -> neutral).
    // petting: 摸头进行中 -> 腮红 + 升起的小爱心。
    // gaze_x/gaze_y: -1..1 外部视线偏置（舵机朝向/事件 lookAt），会被夹进自动游离范围。
    // pose_override: 非空时以其 7 参（rx,ry,mouthW,curve,open,gx,gy）为姿态目标
    //                （PROTOCOL face_pose 帧，网页调试面板同步）；表情分支形状不变。
    void render_face(const char* emotion, bool petting = false, float gaze_x = 0.0f,
                     float gaze_y = 0.0f, const float* pose_override = nullptr);

private:
    void set_window(int x0, int y0, int x1, int y1);
    void draw_char(int x, int y, char c, int scale, uint16_t color);
    void draw_circle(int cx, int cy, int r, uint16_t color);
    void draw_bar(int x, int y, int w, int h, uint16_t color) { fill_rect(x, y, w, h, color); }
    // 填充椭圆；shear 为每行 x 偏移系数（委屈八字眼的近似倾斜）。
    void draw_ellipse(float cx, float cy, float rx, float ry, float shear, uint16_t color);
    void draw_heart(int x, int y, int scale, uint16_t color);

    // ---- P3 face animation state (persist across frames) ----
    float pose_[7] = {0};        // [rx, ry, mouthW, curve, open, gx, gy] 一阶阻尼跟随目标
    uint64_t last_frame_us_ = 0;
    int emotion_idx_ = 0;
    // 眨眼：phase<0.34 闭合（smooth），其余睁开；惊讶不眨眼。
    uint64_t blink_start_us_ = 0;
    uint32_t blink_dur_us_ = 0;
    uint64_t next_blink_us_ = 0;
    uint64_t last_blink_us_ = 0;
    // 眼神：目标点随机游离 + 外部偏置，一阶阻尼跟随。
    float gaze_x_ = 0.0f;
    float gaze_y_ = 0.0f;
    float gaze_tx_ = 0.0f;
    float gaze_ty_ = 0.0f;
    uint64_t next_gaze_us_ = 0;
    // speaking 口型电平的平滑值。
    float audio_lvl_ = 0.0f;

    uint64_t flush_us_max_ = 0;
    uint64_t flush_us_sum_ = 0;
    uint32_t flush_n_ = 0;

    void* io_ = nullptr;
    uint16_t* fb_ = nullptr;
    int width_ = 0;
    int height_ = 0;
};
