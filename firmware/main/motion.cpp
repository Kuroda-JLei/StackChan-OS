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
constexpr float kMaxSlewDegPerS = 60.0f;         // 示教回放速度上限（硬规 2）
constexpr float kGestureSlewDegPerS = 240.0f;    // 社交原语：与 cmd 同级，单层弹簧直达关键帧
constexpr float kTickS = 0.01f;                  // 固定步长兜底（首拍/无时间戳时）
constexpr float kMinDtS = 0.005f;                // 自适应 dt 下限（防抖）
constexpr float kMaxDtS = 0.05f;                 // 自适应 dt 上限（防长阻塞后跳变）
constexpr float kGestureDownRoomDeg = 0.5f;      // 手势相对基线的最大下探（物理下沿保护）
constexpr uint64_t kDanceStepUs = 260000;        // 节拍 260ms/步（与 Web dance 同拍）
constexpr uint64_t kPlayTailUs = 200000;         // 末帧后再对齐 200ms 收场

// N65：跳舞绝对位姿序列与社交原语关键帧全部由 action_registry.h（注册表生成物）
// 承载——手势相对触发时基线位姿、播完自回 IDLE；仰头 = pitch 正方向（45 平视、65 上限、执行 60）。
// 末帧对齐收尾窗随各手势 settle_ms（注册表字段，原固定 200ms 同值）。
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
    // W9/N65 社交原语：一帧动作名即播（PROTOCOL §motion gesture，表=注册表生成物）。
    for (const auto& g : action_registry::kGestures) {
        if (c == g.name) {
            if (mode_ != Mode::IDLE) {
                return Result::kBadState;
            }
            gesture_def_ = &g;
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

// 自适应积分步长：控制环实测 66–68Hz，固定 0.01s 会让弹簧在墙钟上慢 1.47 倍。
// 用相邻 target() 的真实间隔，夹在 5–50ms；首拍用 10ms 兜底。
float MotionEngine::step_dt(uint64_t now_us)
{
    float dt = kTickS;
    if (last_target_us_ != 0 && now_us > last_target_us_) {
        dt = static_cast<float>(now_us - last_target_us_) / 1e6f;
    }
    if (dt < kMinDtS) {
        dt = kMinDtS;
    } else if (dt > kMaxDtS) {
        dt = kMaxDtS;
    }
    last_target_us_ = now_us;
    return dt;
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
        // 手势与 cmd 同级：单层 240°/s，避免 motion 60°/s + control 60°/s 串联把
        // 220ms 的关键帧压成 1/3 行程（2026-12-09 真机实测 16° → 3.15°）。
        spr_y_.configure(kGestureSlewDegPerS);
        spr_p_.configure(kGestureSlewDegPerS);
        spr_y_.teleport(y);
        spr_p_.teleport(p);
        last_target_us_ = 0;                     // 从首拍重新计 dt，避免录制期时间戳污染
        uint32_t span = 0;
        for (int i = 0; i < gesture_def_->len; ++i) {
            span += gesture_def_->steps[i].ms;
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
        const float dt = step_dt(now_us);
        yaw = out_y_ = spr_y_.update(dt, want_y);
        pitch = out_p_ = spr_p_.update(dt, want_p);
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
        const float want_y = static_cast<float>(action_registry::kDance[step].a);
        const float want_p = static_cast<float>(action_registry::kDance[step].b);
        const float dt = step_dt(now_us);
        yaw = out_y_ = spr_y_.update(dt, want_y);
        pitch = out_p_ = spr_p_.update(dt, want_p);
        return true;
    }
    case Mode::GESTURE: {
        const uint64_t el_us = now_us - seq_start_us_;
        const uint32_t el_ms = static_cast<uint32_t>(el_us / 1000ULL);
        // 当前步：按时长累加定位；超出末帧保持末帧偏移（= 回基线帧结尾）。
        uint32_t acc = 0;
        int idx = gesture_def_->len - 1;
        for (int i = 0; i < gesture_def_->len; ++i) {
            acc += gesture_def_->steps[i].ms;
            if (el_ms < acc) {
                idx = i;
                break;
            }
        }
        const float want_y = base_y_ + static_cast<float>(gesture_def_->steps[idx].a);
        float want_p = base_p_ + static_cast<float>(gesture_def_->steps[idx].b);
        // 物理下沿保护（2026-12-09 真机）：静置基线已贴近机械下沿（约 44.7°），
        // nod 的 −9° 会把目标压到 35.7°，直接堵转并把 pitch_lo 抬到 44.7~54°。
        // 手势允许的最大下探暂定为 0.5°，宁可少一个下点头，也不能触发 5s 行程收缩。
        if (want_p < base_p_ - kGestureDownRoomDeg) {
            want_p = base_p_ - kGestureDownRoomDeg;
        }
        const float dt = step_dt(now_us);
        yaw = out_y_ = spr_y_.update(dt, want_y);
        pitch = out_p_ = spr_p_.update(dt, want_p);
        const bool settled = spr_y_.settled(want_y) && spr_p_.settled(want_p);
        if (el_us > static_cast<uint64_t>(gesture_span_ms_ + gesture_def_->settle_ms) * 1000ULL && settled) {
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
    return now_us - seq_start_us_ >= static_cast<uint64_t>(action_registry::kDanceLen) * kDanceStepUs;
}
