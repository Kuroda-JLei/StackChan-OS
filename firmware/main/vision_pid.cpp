// vision_pid.cpp — 人脸 PID 跟头闭环（PROTOCOL P4 §face；阈值镜像 face_pid.py）。
#include "vision_pid.h"

#include <algorithm>
#include <cmath>

namespace {
constexpr float kDeadzone = 3.0f;          // 契约 §1：静止死区
constexpr float kHysteresis = 1.5f;        // 契约 §1：启停迟滞带宽
constexpr float kTauS = 0.15f;             // 一阶低通：滤掉检测帧间噪声
constexpr float kKp = 1.0f;                // 比例增益（与参考实现一致）
constexpr float kTickS = 0.01f;            // 控制核 100Hz
constexpr float kMaxRateDegPerS = 60.0f;   // 契约 §4：目标模式限速（同示教回放）
constexpr uint64_t kStaleTimeoutUs = 500000ULL;  // 0.5s 无新帧交还控制权（15fps 下限）

float clampf(float v, float lo, float hi)
{
    return v < lo ? lo : (v > hi ? hi : v);
}

float sanitize(float v, float fallback)
{
    return std::isfinite(v) ? v : fallback;
}
}  // namespace

void VisionPid::enable(bool on, uint64_t now_us)
{
    // face{on} 与 face_target 互斥：任一显式开关都先退出目标模式，后到者接管。
    target_active_ = false;
    if (on == on_) {
        return;
    }
    on_ = on;
    if (on) {
        started_us_ = now_us;
        last_frame_us_ = now_us;
        last_seq_ = seq_.load(std::memory_order_relaxed);
        fy_ = fp_ = 0.0f;
        moving_y_ = moving_p_ = false;
        out_y_ = (yaw_lo_ + yaw_hi_) / 2.0f;    // 从中位起步，避免历史值突跳
        out_p_ = (pitch_lo_ + pitch_hi_) / 2.0f;
    }
}

void VisionPid::provide_error(float yaw_err, float pitch_err)
{
    // seqlock 单写者约定：奇数 = 写入中，偶数 = 完整帧。
    const uint32_t s = seq_.load(std::memory_order_relaxed);
    seq_.store(s + 1, std::memory_order_relaxed);                 // 奇
    err_y_.store(sanitize(yaw_err, 0.0f), std::memory_order_relaxed);
    err_p_.store(sanitize(pitch_err, 0.0f), std::memory_order_relaxed);
    seq_.store(s + 2, std::memory_order_release);                 // 偶 = 新帧完整
}

void VisionPid::set_target(float yaw, float pitch, uint64_t now_us)
{
    if (!enabled()) {
        enable(true, now_us);              // 目标模式直接驱动闭环
    }
    if (!target_active_) {
        fy_ = fp_ = 0.0f;                  // 进入目标模式：清掉上一模式的滤波历史
        moving_y_ = moving_p_ = false;
    }
    tgt_y_ = clampf(yaw, yaw_lo_, yaw_hi_);
    tgt_p_ = clampf(pitch, pitch_lo_, pitch_hi_);
    target_active_ = true;
    last_target_us_ = now_us;
}

void VisionPid::keep_target(uint64_t now_us)
{
    if (target_active_) {
        last_target_us_ = now_us;
    }
}

bool VisionPid::tick(uint64_t now_us, float cur_yaw, float cur_pitch,
                     float& yaw, float& pitch)
{
    if (!on_) {
        return false;
    }

    // 目标模式（PROTOCOL face_target）：误差 = 绝对目标角 - 实测位姿，
    // 复用同一组死区/迟滞/低通，输出限速逼近目标。
    if (target_active_) {
        if (now_us - last_target_us_ > kStaleTimeoutUs) {
            target_active_ = false;        // 断供：交还控制权，位姿保持不动
            enable(false, now_us);
            return false;
        }
        const float alpha = kTickS / (kTickS + kTauS);
        fy_ += alpha * ((tgt_y_ - cur_yaw) - fy_);
        fp_ += alpha * ((tgt_p_ - cur_pitch) - fp_);
        const float stop_level = kDeadzone - kHysteresis;
        moving_y_ = std::fabs(fy_) > (moving_y_ ? stop_level : kDeadzone);
        moving_p_ = std::fabs(fp_) > (moving_p_ ? stop_level : kDeadzone);
        const float max_step = kMaxRateDegPerS * kTickS;
        // 步长不超过到目标的真实距离；滤波方向与真误差相反时视为到点，
        // 原地保持——绝对目标角永不被越过、也不反向爬。
        const float true_ey = tgt_y_ - cur_yaw;
        if (moving_y_ && fy_ * true_ey > 0.0f) {
            const float step = std::min(std::min(std::fabs(fy_) - stop_level, max_step),
                                        std::fabs(true_ey));
            out_y_ = clampf(cur_yaw + std::copysign(step, fy_), yaw_lo_, yaw_hi_);
        } else {
            out_y_ = clampf(cur_yaw, yaw_lo_, yaw_hi_);   // 到点保持
        }
        const float true_ep = tgt_p_ - cur_pitch;
        if (moving_p_ && fp_ * true_ep > 0.0f) {
            const float step = std::min(std::min(std::fabs(fp_) - stop_level, max_step),
                                        std::fabs(true_ep));
            out_p_ = clampf(cur_pitch + std::copysign(step, fp_), pitch_lo_, pitch_hi_);
        } else {
            out_p_ = clampf(cur_pitch, pitch_lo_, pitch_hi_);
        }
        yaw = out_y_;
        pitch = out_p_;
        return true;                       // 在位保持：呼吸/省电不得抢走控制权
    }

    // 无新帧（seq 未推进/撕裂）：低通冻结，输出保持，交还控制权判定如下。
    const uint32_t s1 = seq_.load(std::memory_order_acquire);
    float ey = 0.0f, ep = 0.0f;
    bool fresh = false;
    if (s1 != last_seq_ && (s1 & 1U) == 0U) {
        ey = err_y_.load(std::memory_order_relaxed);
        ep = err_p_.load(std::memory_order_relaxed);
        const uint32_t s2 = seq_.load(std::memory_order_acquire);
        if (s2 == s1) {                            // 同一完整帧：采纳
            last_seq_ = s1;
            last_frame_us_ = now_us;
            fresh = true;
        }
    }

    if (now_us - last_frame_us_ > kStaleTimeoutUs) {
        return false;                              // 视觉断供：不驱动，人类/其他模式接管
    }

    if (fresh) {
        const float alpha = kTickS / (kTickS + kTauS);
        fy_ += alpha * (ey - fy_);
        fp_ += alpha * (ep - fp_);
    }

    const float stop_level = kDeadzone - kHysteresis;
    moving_y_ = std::fabs(fy_) > (moving_y_ ? stop_level : kDeadzone);
    moving_p_ = std::fabs(fp_) > (moving_p_ ? stop_level : kDeadzone);

    if (moving_y_) {
        const float mid = (yaw_lo_ + yaw_hi_) / 2.0f;
        const float drive = (std::fabs(fy_) - stop_level) * kKp;
        out_y_ = clampf(mid + std::copysign(drive, fy_), yaw_lo_, yaw_hi_);
    }
    if (moving_p_) {
        const float mid = pitch_mid();   // FW-8(a)：与相机侧零偏基准同源
        const float drive = (std::fabs(fp_) - stop_level) * kKp;
        out_p_ = clampf(mid + std::copysign(drive, fp_), pitch_lo_, pitch_hi_);
    }

    yaw = out_y_;
    pitch = out_p_;
    return moving_y_ || moving_p_;
}

void VisionPid::set_travel(float yaw_lo, float yaw_hi, float pitch_lo, float pitch_hi)
{
    yaw_lo_ = yaw_lo;
    yaw_hi_ = yaw_hi;
    pitch_lo_ = pitch_lo;
    pitch_hi_ = pitch_hi;
    pitch_mid_.store((pitch_lo + pitch_hi) / 2.0f, std::memory_order_relaxed);
}
