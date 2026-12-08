// audio_link.h — ES7210 双麦 + 硬件 AEC 参考通道的音频链路接口（骨架轮）。
//
// 口径唯一真源：tests/P3_CONTRACT.md §0（总监 2026-12-04 定稿）：
// PCM 16kHz/mono/16bit，2KB/帧、64ms、深度 8，capture/ref/play 每方向 16KB，
// 三方向合计 PSRAM 48KB 硬预算。
//
// 变长块安全：push 只收恰好一帧（len == kFrameBytes），其余 reject+dropped 计数——
// 槽内永远是完整帧，pop 不会返回上一帧残留。pop 支持 cap < 帧长的分次读取：
// 保存剩余偏移（read_off_）续读，绝不静默吞帧。
//
// 控制面：begin/end/abort_play 驱动 IDLE→PLAYING→IDLE；abort 即 barge-in。
// state_ 为 std::atomic：barge-in（控制任务）与音频任务跨核读写可见。
// 环形索引 head_/tail_ 是无锁 SPSC 单写者模型：bring-up 轮接 I2S DMA 回调时生产/
// 消费各一端，勿加第二写者。read_off_ 归消费端独占；控制侧要清空只能走 reset()
// 的「清空请求」，由 pop() 应用（FW-7）。
//
// 引脚纪律：board_pins.h 未验证前 start() 返回 false（不猜线）。
#pragma once

#include <atomic>
#include <cstdint>

class AudioRing {
public:
    static constexpr int kFrameBytes = 2048;   // 64ms @16kHz mono 16bit
    static constexpr int kRingFrames = 8;      // 深度 8 → 每方向 16KB

    bool init();
    void free();
    bool allocated() const { return buf_ != nullptr; }
    // FW-7：只置「清空请求」，由消费端在 pop() 顶部应用。控制侧直接改下标会和
    // 消费端的 pop() 抢同一组变量（abort_play 就是这么调的）。
    void reset() { flush_request_.store(true, std::memory_order_release); }
    // len 必须恰为 kFrameBytes：其余（含超长/半帧）一律 false + dropped++
    bool push(const uint8_t* data, int len);
    // 返回实际拷出字节数：cap 不足时留下帧续读（read_off_），不吞帧；空为 0
    int pop(uint8_t* out, int cap);
    int available() const;
    uint32_t dropped() const { return dropped_.load(std::memory_order_relaxed); }

private:
    uint8_t* buf_ = nullptr;
    std::atomic<uint32_t> head_{0};     // 单调帧计数（写端 +1）
    std::atomic<uint32_t> tail_{0};     // 单调帧计数（读端完整消费后 +1）
    int read_off_ = 0;                  // 当前帧已读偏移（cap < 帧长时的续读点），消费端独占
    std::atomic<uint32_t> dropped_{0};  // FW-7：跨 barge-in 保留，不再被清零
    std::atomic<bool> flush_request_{false};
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
    // I2S RX 回调侧（bring-up 轮）写入采集/回采：整帧接收，半帧 reject+计数
    int write_capture(const uint8_t* pcm, int len) { return capture_.push(pcm, len) ? len : 0; }
    int write_ref(const uint8_t* pcm, int len) { return ref_.push(pcm, len) ? len : 0; }

    State state() const { return state_.load(); }
    Stats stats() const;

    /// 硬件 bring-up 轮把已验证引脚填入 board_pins.h 后置 true 再接 I2S。
    void set_hardware_pins_verified(bool v) { hardware_pins_verified_ = v; }

private:
    bool hardware_pins_verified_ = false;
    std::atomic<State> state_{State::IDLE};
    AudioRing capture_;
    AudioRing ref_;
    AudioRing play_;
};
