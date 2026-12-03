// audio_link.h — ES7210 双麦 + 硬件 AEC 参考通道的音频链路接口（骨架轮）。
//
// 数据面：capture（双麦 16kHz mono 16bit）与 ref（功放回采，供 AEC 对齐消除）
// 各用一个 PSRAM 环形缓冲（8 帧 × 2KB，满则丢帧计数，绝不越界写）；play 方向同预算。
// 控制面：begin/end/abort_play 驱动 IDLE→PLAYING→IDLE 状态机；abort 即 barge-in
//（后端 voice_pipeline 的 interrupt 最终落到这里，播到哪都立刻停）。
//
// 引脚纪律：board_pins.h 未验证前 start() 返回 false（不猜线）。
#pragma once

#include <cstdint>

class AudioRing {
public:
    static constexpr int kFrameBytes = 2048;   // 16kHz mono 16bit × 64ms
    static constexpr int kRingFrames = 8;      // 每方向 16 KB PSRAM 硬预算

    bool init();
    void free();
    bool allocated() const { return buf_ != nullptr; }
    void reset() { head_ = tail_ = 0; }      // 丢弃全部未播/未读帧
    bool push(const uint8_t* data, int len);   // 满：false + dropped++
    int pop(uint8_t* out, int cap);            // 空：0
    uint32_t dropped() const { return dropped_; }

private:
    uint8_t* buf_ = nullptr;
    uint32_t head_ = 0;   // 单调计数，取模定位（SPSC）
    uint32_t tail_ = 0;
    uint32_t dropped_ = 0;
};

class AudioLink {
public:
    enum class State : uint8_t { IDLE, PLAYING };

    struct Stats {
        State state = State::IDLE;
        uint32_t capture_dropped = 0;
        uint32_t ref_dropped = 0;
        uint32_t play_dropped = 0;
    };

    static AudioLink& instance();

    bool start();                 // 引脚未验证 → false（IDLE）
    void stop();

    bool begin_play();            // IDLE → PLAYING
    void end_play();              // PLAYING → IDLE（正常播完）
    void abort_play();            // PLAYING → IDLE（barge-in 丢弃待播）

    int write_play(const uint8_t* pcm, int len);
    int read_capture(uint8_t* out, int cap);
    int read_ref(uint8_t* out, int cap);

    Stats stats() const;

    /// 硬件 bring-up 轮把已验证引脚填入 board_pins.h 后置 true 再接 I2S。
    void set_hardware_pins_verified(bool v) { hardware_pins_verified_ = v; }

private:
    bool hardware_pins_verified_ = false;
    State state_ = State::IDLE;
    AudioRing capture_;
    AudioRing ref_;
    AudioRing play_;
};
