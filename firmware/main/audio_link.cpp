// audio_link.cpp — ES7210 双麦录音 / 播放与硬件 AEC 参考通道链路（骨架轮）。
//
// 契约：tests/P3_CONTRACT.md §0（总监定稿：2KB/帧、64ms、深度 8、每方向 16KB、
// PSRAM 48KB 硬预算）+ 独立 audio_link.cpp + ES7210 双麦参考通道 AEC 打断。
//
// 状态：骨架（编译门禁 + 状态机 + 定帧环形缓冲）。
//   I2S/ES7210 引脚未列入已验证引脚表（board_pins.h 铁律禁止猜测），
//   引脚确认前 start() 返回 false，链路保持 IDLE —— 不抢占、不崩溃、不伪造采集。
//   后端 voice_pipeline.py 负责 ASR/TTS/barge-in 编排；本模块负责音频进出与 AEC 缓冲。
#include "audio_link.h"

#include <cstring>

#include "esp_heap_caps.h"
#include "esp_log.h"

static const char* TAG = "audio_link";

constexpr int AudioRing::kFrameBytes;
constexpr int AudioRing::kRingFrames;

// ---------- 定帧 SPSC 环形缓冲（单写者/单读者；槽位永远是完整帧） ----------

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
    head_.store(0, std::memory_order_relaxed);
    tail_.store(0, std::memory_order_relaxed);
    read_off_ = 0;
    dropped_.store(0, std::memory_order_relaxed);
    flush_request_.store(false, std::memory_order_relaxed);
    return true;
}

void AudioRing::free()
{
    heap_caps_free(buf_);
    buf_ = nullptr;
    head_.store(0, std::memory_order_relaxed);
    tail_.store(0, std::memory_order_relaxed);
    read_off_ = 0;
    flush_request_.store(false, std::memory_order_relaxed);
    // FW-7：dropped_ 不再清零——barge-in 与 stop/start 的丢帧统计要留得住。
}

bool AudioRing::push(const uint8_t* data, int len)
{
    if (!buf_ || !data) {
        return false;
    }
    if (len != kFrameBytes) {     // 定帧纪律：半帧/超长一律拒收并计数
        dropped_.fetch_add(1, std::memory_order_relaxed);
        return false;
    }
    const uint32_t head = head_.load(std::memory_order_relaxed);
    const uint32_t tail = tail_.load(std::memory_order_acquire);
    if (head - tail >= static_cast<uint32_t>(kRingFrames)) {
        dropped_.fetch_add(1, std::memory_order_relaxed);   // 满：丢新帧并计数，绝不越界写
        return false;
    }
    std::memcpy(buf_ + (head % kRingFrames) * kFrameBytes, data, kFrameBytes);
    head_.store(head + 1, std::memory_order_release);
    return true;
}

int AudioRing::pop(uint8_t* out, int cap)
{
    // FW-7：先应用控制侧的清空请求——唯一允许动 tail_ 的另一条路径，改由消费端执行。
    if (flush_request_.exchange(false, std::memory_order_acq_rel)) {
        tail_.store(head_.load(std::memory_order_acquire), std::memory_order_release);
        read_off_ = 0;
    }
    if (!buf_ || !out || cap <= 0) {
        return 0;
    }
    const uint32_t tail = tail_.load(std::memory_order_relaxed);
    const uint32_t head = head_.load(std::memory_order_acquire);
    if (head == tail) {
        return 0;
    }
    const uint8_t* slot = buf_ + (tail % kRingFrames) * kFrameBytes;
    const int remaining = kFrameBytes - read_off_;
    const int n = cap < remaining ? cap : remaining;
    std::memcpy(out, slot + read_off_, n);
    read_off_ += n;
    if (read_off_ >= kFrameBytes) {   // 帧完整消费后才前进，cap 不足时剩余留在原帧
        read_off_ = 0;
        tail_.store(tail + 1, std::memory_order_release);
    }
    return n;
}

int AudioRing::available() const
{
    if (!buf_) {
        return 0;
    }
    const int frames = static_cast<int>(head_.load(std::memory_order_acquire)
                                        - tail_.load(std::memory_order_acquire));
    return frames * kFrameBytes - read_off_;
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
    State expected = State::PLAYING;
    state_.compare_exchange_strong(expected, State::IDLE);
}

void AudioLink::abort_play()   // barge-in：丢弃待播帧并回 IDLE
{
    State expected = State::PLAYING;
    if (state_.compare_exchange_strong(expected, State::IDLE)) {
        play_.reset();   // FW-7：只置清空请求，消费端在 pop() 顶部应用，不与它抢下标
    }
}

int AudioLink::write_play(const uint8_t* pcm, int len)
{
    if (state_.load() != State::PLAYING) {
        return 0;
    }
    return play_.push(pcm, len) ? len : 0;   // 定帧纪律与满计数都在 ring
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
    return Stats{state_.load(), capture_.dropped(), ref_.dropped(), play_.dropped()};
}
