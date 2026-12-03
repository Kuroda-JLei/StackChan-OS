// audio_link.cpp — ES7210 双麦录音 / 播放与硬件 AEC 参考通道链路（骨架轮）。
//
// 契约：tests/P3_CONTRACT.md 总则 + 总监架构要求（firmware 新增独立 audio_link.cpp，
// 基于 ES7210 双麦参考通道实现硬件 AEC「说话随时打断」，严格限制 PSRAM 环形缓存防溢出）。
//
// 状态：骨架（编译门禁 + 状态机 + PSRAM 预算实现）。
//   I2S/ES7210 引脚未列入已验证引脚表（board_pins.h 铁律禁止猜测），
//   引脚确认前 start() 返回 false，链路保持 IDLE —— 不抢占、不崩溃、不伪造采集。
//   后端 voice_pipeline.py 负责 ASR/TTS/barge-in 编排；本模块负责音频进出与 AEC 缓冲。
#include "audio_link.h"

#include <cstring>

#include "esp_heap_caps.h"
#include "esp_log.h"

static const char* TAG = "audio_link";

// ---------- SPSC 环形缓冲（无锁，单生产者/单消费者） ----------

constexpr int AudioRing::kFrameBytes;
constexpr int AudioRing::kRingFrames;

bool AudioRing::init()
{
    if (buf_) {
        return true;
    }
    buf_ = static_cast<uint8_t*>(heap_caps_malloc(
        kRingFrames * kFrameBytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
    if (!buf_) {
        ESP_LOGE(TAG, "PSRAM ring alloc failed (%d bytes)", kRingFrames * kFrameBytes);
        return false;
    }
    head_ = tail_ = 0;
    dropped_ = 0;
    return true;
}

void AudioRing::free()
{
    heap_caps_free(buf_);
    buf_ = nullptr;
    head_ = tail_ = 0;
}

bool AudioRing::push(const uint8_t* data, int len)
{
    if (!buf_ || len <= 0 || len > kFrameBytes) {
        return false;
    }
    if (head_ - tail_ >= static_cast<uint32_t>(kRingFrames)) {
        dropped_++;               // 满：丢新帧并计数（PSRAM 硬上限，绝不越界写）
        return false;
    }
    std::memcpy(buf_ + (head_ % kRingFrames) * kFrameBytes, data, len);
    head_++;
    return true;
}

int AudioRing::pop(uint8_t* out, int cap)
{
    if (!buf_ || tail_ == head_ || cap <= 0) {
        return 0;
    }
    const int n = cap < kFrameBytes ? cap : kFrameBytes;
    std::memcpy(out, buf_ + (tail_ % kRingFrames) * kFrameBytes, n);
    tail_++;
    return n;
}

// ---------- AudioLink ----------

AudioLink& AudioLink::instance()
{
    static AudioLink link;
    return link;
}

bool AudioLink::start()
{
    // 引脚门禁：I2S/ES7210 未在已验证引脚表（board_pins.h）中出现，
    // 禁止猜测接线；硬件音频 bring-up 轮填好引脚后这里才会真正开 I2S。
    if (!hardware_pins_verified_) {
        state_ = State::IDLE;
        ESP_LOGW(TAG, "audio pins not verified yet — link stays IDLE (no-op skeleton)");
        return false;
    }
    if (!capture_.init() || !ref_.init() || !play_.init()) {
        stop();
        return false;
    }
    state_ = State::IDLE;
    return true;
}

void AudioLink::stop()
{
    state_ = State::IDLE;
    capture_.free();
    ref_.free();
    play_.free();
}

bool AudioLink::begin_play()
{
    if (!play_.allocated()) {   // start() 未成功时拒绝进入播放态
        return false;
    }
    state_ = State::PLAYING;
    return true;
}

void AudioLink::end_play()
{
    if (state_ == State::PLAYING) {
        state_ = State::IDLE;
    }
}

void AudioLink::abort_play()   // barge-in：丢弃待播帧并回 IDLE
{
    if (state_ != State::PLAYING) {
        return;
    }
    play_.reset();
    state_ = State::IDLE;
}

int AudioLink::write_play(const uint8_t* pcm, int len)
{
    if (state_ != State::PLAYING) {
        return 0;
    }
    return play_.push(pcm, len) ? len : 0;   // 满帧丢弃由 ring 计数，绝不越界
}

int AudioLink::read_capture(uint8_t* out, int cap)
{
    return capture_.pop(out, cap);
}

int AudioLink::read_ref(uint8_t* out, int cap)
{
    return ref_.pop(out, cap);
}

AudioLink::Stats AudioLink::stats() const
{
    return Stats{state_, capture_.dropped(), ref_.dropped(), play_.dropped()};
}
