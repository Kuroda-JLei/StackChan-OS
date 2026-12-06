// motion.cpp — 手掰示教/回放/节拍舞实现（PROTOCOL P4 §motion 硬规 1-2）。
// 时间轴语义与 backend/teach_replay.py 对齐：帧按录制时刻排序，早于首帧保持首帧，
// 晚于末帧保持末帧，回放进度 = 已过时间映射到 [首帧时刻, 末帧时刻]。
#include "motion.h"

#include <cmath>
#include <string>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "servo_bus.h"

static const char* TAG = "motion";

namespace {
constexpr uint64_t kSampleIntervalUs = 50000;    // 示教采样 20Hz
constexpr uint64_t kTeachIdleUs = 5000000;       // 卸力 5s 无人掰 → 自动收尾上力
constexpr float kJogEpsilonDeg = 0.8f;           // 动静判定阈值（抑制量化噪声）
constexpr float kMaxSlewDegPerS = 60.0f;         // 输出速度上限（硬规 2，弹簧 vmax 档）
constexpr float kTickS = 0.01f;                  // 100Hz tick 步进
constexpr uint64_t kDanceStepUs = 260000;        // 节拍 260ms/步（与 Web dance 同拍）
constexpr uint64_t kPlayTailUs = 200000;         // 末帧后再对齐 200ms 收场

const float kDancePoses[][2] = {
    {-28.0f, 56.0f}, {28.0f, 40.0f}, {-22.0f, 54.0f},
    {22.0f, 46.0f}, {-14.0f, 60.0f}, {14.0f, 34.0f}, {0.0f, 45.0f},
};
constexpr int kDanceSteps = sizeof(kDancePoses) / sizeof(kDancePoses[0]);

// ---- W9 社交原语（PROTOCOL §motion gesture，2026-12-06）--------------------
// 关键帧 = {yaw 偏移, pitch 偏移, 步时长 ms}，相对触发时基线位姿；播完自回 IDLE。
// 仰头 = pitch 正方向（45 平视、87 上限），低头为负。
using G = MotionEngine::GStep;
const G kGreet[]    = {{18, 6, 240}, {-18, 2, 260}, {13, 6, 240}, {-8, 0, 240}, {0, 0, 320}};
const G kNod[]      = {{0, -9, 220}, {0, 7, 240}, {0, 0, 300}};
const G kShakeHead[]= {{16, 0, 280}, {-16, 0, 300}, {9, 0, 260}, {0, 0, 320}};
const G kTilt[]     = {{15, -4, 380}, {15, -4, 620}, {0, 0, 420}};
const G kThink[]    = {{9, 15, 520}, {9, 15, 560}, {0, 0, 480}};
const G kStretch[]  = {{0, 20, 560}, {-11, 14, 420}, {11, 14, 420}, {0, 20, 380}, {0, 0, 640}};
const G kSing[]     = {{-15, 4, 260}, {15, 4, 260}, {-13, 0, 260}, {13, 0, 260}, {-9, 6, 260}, {9, 6, 260}, {0, 0, 380}};
const G kSnooze[]   = {{0, -7, 430}, {0, -2, 430}, {0, -12, 560}, {0, -2, 500}, {0, 0, 700}};

struct GestureDef {
    const char* name;
    const G* steps;
    uint8_t len;
};
const GestureDef kGestures[] = {
    {"greet", kGreet, 5},       {"nod", kNod, 3},         {"shake_head", kShakeHead, 4},
    {"tilt", kTilt, 3},         {"think", kThink, 3},     {"stretch", kStretch, 5},
    {"sing", kSing, 7},         {"snooze", kSnooze, 5},
};
constexpr uint64_t kGestureTailUs = 200000;    // 末帧对齐 200ms 收场（同 PLAY）
}  // namespace

void MotionEngine::init(ServoBus* servos)
{
    servos_ = servos;
    if (!frames_) {
        frames_ = static_cast<Frame*>(heap_caps_malloc(
            kMaxFrames * sizeof(Frame), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
        if (!frames_) {
            ESP_LOGE(TAG, "PSRAM frame ring alloc failed (%d bytes)",
                     static_cast<int>(kMaxFrames * sizeof(Frame)));
        }
    }
}

MotionEngine::Result MotionEngine::command(const char* cmd, uint64_t now_us)
{
    if (!cmd) {
        return Result::kUnknown;
    }
    const std::string c(cmd);
    if (c == "teach_start") {
        if (!frames_ || mode_ == Mode::TEACH) {
            return Result::kBadState;            // 已在录制 / PSRAM 未就绪
        }
        enter(Mode::TEACH, now_us);
        if (servos_) {
            servos_->enable_torque(false);       // 手掰：卸力
        }
        return Result::kOk;
    }
    if (c == "teach_stop") {
        if (mode_ != Mode::TEACH) {
            return Result::kBadState;
        }
        if (servos_) {
            servos_->enable_torque(true);        // 收尾保持当前姿态上力
        }
        enter(Mode::IDLE, now_us);
        ESP_LOGI(TAG, "teach recorded %d frames", count_);
        return Result::kOk;
    }
    if (c == "play") {
        if (mode_ != Mode::IDLE || count_ == 0) {
            return Result::kBadState;            // 空轨迹/忙时不演（teach_replay 同语义）
        }
        enter(Mode::PLAY, now_us);
        return Result::kOk;
    }
    if (c == "dance") {
        if (mode_ != Mode::IDLE) {
            return Result::kBadState;
        }
        enter(Mode::DANCE, now_us);
        return Result::kOk;
    }
    // W9 社交原语：一帧动作名即播（PROTOCOL §motion gesture）。
    for (const auto& g : kGestures) {
        if (c == g.name) {
            if (mode_ != Mode::IDLE) {
                return Result::kBadState;
            }
            gesture_ = g.steps;
            gesture_len_ = g.len;
            enter(Mode::GESTURE, now_us);
            return Result::kOk;
        }
    }
    if (c == "clear") {
        if (mode_ != Mode::IDLE) {
            return Result::kBadState;            // 只有闲置态能清轨迹
        }
        start_ = count_ = 0;
        return Result::kUnchanged;
    }
    if (c == "stop") {
        if (mode_ == Mode::TEACH && servos_) {
            servos_->enable_torque(true);        // 中断录制也必须先上力
        }
        const bool was_active = mode_ != Mode::IDLE;
        enter(Mode::IDLE, now_us);
        return was_active ? Result::kOk : Result::kBadState;
    }
    return Result::kUnknown;
}

void MotionEngine::enter(Mode m, uint64_t now_us)
{
    mode_ = m;
    seq_start_us_ = now_us;
    if (m == Mode::TEACH) {
        start_ = count_ = 0;
        teach_t0_us_ = now_us;
        last_sample_us_ = 0;
        last_motion_us_ = now_us;
        float y = 0, p = 0;
        if (servos_ && servos_->read_deg(y, p)) {
            last_y_ = y;
            last_p_ = p;
        }
    }
    if (m == Mode::PLAY || m == Mode::DANCE) {
        // 从当前真实姿态平滑起振：last_y_/p_ 只反映示教采样，中途 stop 过可能过期。
        float y = last_y_, p = last_p_;
        if (servos_ && servos_->read_deg(y, p)) {
            last_y_ = y;
            last_p_ = p;
        }
        out_y_ = y;
        out_p_ = p;
        // N07: 弹簧零速起振（teleport），杜绝换目标瞬间的速度冲击。
        spr_y_.configure(kMaxSlewDegPerS);
        spr_p_.configure(kMaxSlewDegPerS);
        spr_y_.teleport(y);
        spr_p_.teleport(p);
    }
    if (m == Mode::GESTURE) {
        // 基线 = 当前真实姿态；舵机总线失联时退回平滑层已知位姿（逻辑仍可跑）。
        float y = last_y_, p = last_p_;
        if (servos_ && servos_->read_deg(y, p)) {
            last_y_ = y;
            last_p_ = p;
        }
        base_y_ = y;
        base_p_ = p;
        out_y_ = y;
        out_p_ = p;
        spr_y_.configure(kMaxSlewDegPerS);
        spr_p_.configure(kMaxSlewDegPerS);
        spr_y_.teleport(y);
        spr_p_.teleport(p);
        uint32_t span = 0;
        for (int i = 0; i < gesture_len_; ++i) {
            span += gesture_[i].ms;
        }
        gesture_span_ms_ = span;
    }
}

bool MotionEngine::target(uint64_t now_us, float& yaw, float& pitch)
{
    switch (mode_) {
    case Mode::TEACH: {
        if (now_us - last_sample_us_ < kSampleIntervalUs) {
            return false;
        }
        last_sample_us_ = now_us;
        record_sample(now_us);
        if (now_us - last_motion_us_ > kTeachIdleUs) {
            ESP_LOGI(TAG, "teach idle timeout, auto stop (%d frames)", count_);
            if (servos_) {
                servos_->enable_torque(true);
            }
            enter(Mode::IDLE, now_us);
        }
        return false;                            // 录制期不驱动（手掰跟随）
    }
    case Mode::PLAY: {
        float want_y, want_p;
        play_pose(now_us, want_y, want_p);
        yaw = out_y_ = spr_y_.update(kTickS, want_y);
        pitch = out_p_ = spr_p_.update(kTickS, want_p);
        const uint64_t el = now_us - seq_start_us_;
        const uint64_t span_us =
            static_cast<uint64_t>(
                frames_[(start_ + count_ - 1) % kMaxFrames].t_ms - frames_[start_].t_ms) *
            1000ULL;                             // 录制有效时长（首→末）
        const bool settled = spr_y_.settled(want_y) && spr_p_.settled(want_p);
        if (el > span_us + kPlayTailUs && settled) {
            enter(Mode::IDLE, now_us);           // 末帧对齐后自然收场
            return false;
        }
        return true;
    }
    case Mode::DANCE: {
        if (dance_done(now_us)) {
            enter(Mode::IDLE, now_us);
            return false;
        }
        const int step = static_cast<int>((now_us - seq_start_us_) / kDanceStepUs);
        const float want_y = kDancePoses[step][0];
        const float want_p = kDancePoses[step][1];
        yaw = out_y_ = spr_y_.update(kTickS, want_y);
        pitch = out_p_ = spr_p_.update(kTickS, want_p);
        return true;
    }
    case Mode::GESTURE: {
        const uint64_t el_us = now_us - seq_start_us_;
        const uint32_t el_ms = static_cast<uint32_t>(el_us / 1000ULL);
        // 当前步：按时长累加定位；超出末帧保持末帧偏移（= 回基线帧结尾）。
        uint32_t acc = 0;
        int idx = gesture_len_ - 1;
        for (int i = 0; i < gesture_len_; ++i) {
            acc += gesture_[i].ms;
            if (el_ms < acc) {
                idx = i;
                break;
            }
        }
        const float want_y = base_y_ + static_cast<float>(gesture_[idx].dyaw);
        const float want_p = base_p_ + static_cast<float>(gesture_[idx].dpitch);
        yaw = out_y_ = spr_y_.update(kTickS, want_y);
        pitch = out_p_ = spr_p_.update(kTickS, want_p);
        const bool settled = spr_y_.settled(want_y) && spr_p_.settled(want_p);
        if (el_us > static_cast<uint64_t>(gesture_span_ms_) * 1000ULL + kGestureTailUs && settled) {
            enter(Mode::IDLE, now_us);           // 播完自回 IDLE（PROTOCOL gesture）
            return false;
        }
        return true;
    }
    default:
        return false;
    }
}

void MotionEngine::record_sample(uint64_t now_us)
{
    float y = 0, p = 0;
    if (!servos_ || !servos_->read_deg(y, p)) {
        return;                                  // 读失败不产生毛刺帧
    }
    const bool moved = count_ == 0 ||
                       std::fabs(y - last_y_) > kJogEpsilonDeg ||
                       std::fabs(p - last_p_) > kJogEpsilonDeg;
    if (!moved) {
        return;
    }
    if (count_ == kMaxFrames) {
        start_ = (start_ + 1) % kMaxFrames;      // 满：丢最旧（teach_replay 同策略）
    } else {
        count_++;
    }
    const int slot = (start_ + count_ - 1) % kMaxFrames;
    frames_[slot] = Frame{y, p,
                          static_cast<uint32_t>((now_us - teach_t0_us_) / 1000ULL)};
    last_y_ = y;
    last_p_ = p;
    last_motion_us_ = now_us;
}

// 帧时间严格递增（采样节拍决定）：线性扫描在本长度内 O(n) 可接受，
// 100Hz 下 2000 帧上限 ≈ 40 万次比较/秒，远低于控制核预算。
void MotionEngine::play_pose(uint64_t now_us, float& yaw, float& pitch) const
{
    if (count_ == 0 || !frames_) {
        yaw = out_y_;
        pitch = out_p_;
        return;
    }
    const uint32_t key = frames_[start_].t_ms +
                         static_cast<uint32_t>((now_us - seq_start_us_) / 1000ULL);
    if (key <= frames_[start_].t_ms) {
        yaw = frames_[start_].yaw;               // 首帧即刻开播（含示教开头静止段之后）
        pitch = frames_[start_].pitch;
        return;
    }
    int lo = count_ - 2;                         // 默认落在最后一个区间
    for (int i = 0; i < count_ - 1; ++i) {
        const int b = (start_ + i + 1) % kMaxFrames;
        if (key < frames_[b].t_ms) {
            lo = i;
            break;
        }
    }
    const Frame& fa = frames_[(start_ + lo) % kMaxFrames];
    const Frame& fb = frames_[(start_ + lo + 1) % kMaxFrames];
    if (key >= frames_[(start_ + count_ - 1) % kMaxFrames].t_ms) {
        yaw = frames_[(start_ + count_ - 1) % kMaxFrames].yaw;   // 晚于末帧：保持末帧
        pitch = frames_[(start_ + count_ - 1) % kMaxFrames].pitch;
        return;
    }
    const uint32_t span = fb.t_ms > fa.t_ms ? fb.t_ms - fa.t_ms : 1;
    const float f = static_cast<float>(key - fa.t_ms) / static_cast<float>(span);
    yaw = fa.yaw + (fb.yaw - fa.yaw) * f;
    pitch = fa.pitch + (fb.pitch - fa.pitch) * f;
}

bool MotionEngine::dance_done(uint64_t now_us) const
{
    return now_us - seq_start_us_ >= static_cast<uint64_t>(kDanceSteps) * kDanceStepUs;
}
