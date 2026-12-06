// spring.h — 二阶弹簧平滑内核（N07）。
//
// 移植自原厂 stackchan Servo::map_speed_to_spring_options，半隐式欧拉积分：
//   v += ((target - x) * k - v * c) * dt
//   x += v * dt
// 刚度按速度档二次映射（speed 归一 0..1000）：k = 10 + (speed/1000)^2 * 640，
// 阻尼 c = 2*sqrt(k) 恒为临界阻尼 ζ=1 —— 无过冲、最快稳定，舵机不冲不抖。
// 速度上限 vmax 单独封顶，保留 PROTOCOL §硬性 0.1 的速度分级语义；高速档
//（norm>800）静止阈值放宽到 0.5，抑制离散微抖（原厂同款）。进入静止窗口
// 即吸附目标并清零速度，消除长尾微写。
//
// 物理安全约束（SDD-01 §M1 老板钦定）：内置最大角速度/角加速度钳制，
// 所有速度档不得突破；保守占位默认值由现有行程+20ms 下发节拍反推，
// 真机标定只改参数（kOmegaMaxDps / kAlphaMaxDps2 或 set_physical_limits）。
//
// 与 tests/test_p8_motion_easing.py 的 Spring2Sim 逐行对应：改公式/常量必须同步。
#pragma once

#include <cmath>

class Spring2 {
public:
    // 物理安全上限（SDD-01 §M1，保守占位值，真机标定只改参数）：
    // ω_max=240°/s（= 现最快档 cmd），α_max=4000°/s²（0→满速 60ms）。
    static constexpr float kOmegaMaxDps = 240.0f;
    static constexpr float kAlphaMaxDps2 = 4000.0f;

    void set_physical_limits(float omega_max, float alpha_max)
    {
        omega_max_ = omega_max > 1.0f ? omega_max : 1.0f;
        alpha_max_ = alpha_max > 1.0f ? alpha_max : 1.0f;
    }

    // dps：期望最大角速度（deg/s）；<=0 按 1 处理防僵死，超 ω_max 钳回。
    // 240 dps 为基准满档（norm=1000），与 kSlewCmdDps 对应。
    void configure(float dps)
    {
        if (dps < 1.0f) {
            dps = 1.0f;
        }
        if (dps > omega_max_) {
            dps = omega_max_;   // 物理上限钳制（先于映射）
        }
        vmax_ = dps;
        float norm = dps / 240.0f * 1000.0f;
        if (norm > 1000.0f) {
            norm = 1000.0f;
        }
        const float s = norm / 1000.0f;
        k_ = 10.0f + s * s * 640.0f;
        c_ = 2.0f * std::sqrt(k_);
        const bool fast = norm > 800.0f;
        rest_delta_ = fast ? 0.5f : 0.1f;
        rest_speed_ = fast ? 0.5f : 0.1f;
    }

    // 瞬间落位（零速）：换目标源/上电/校准/急停时对齐当前真实姿态。
    void teleport(float x)
    {
        x_ = x;
        v_ = 0.0f;
    }

    // 推进 dt 秒并返回新位置；dt<=0 直接返回当前值。
    float update(float dt, float target)
    {
        if (dt <= 0.0f) {
            return x_;
        }
        float v = v_ + ((target - x_) * k_ - v_ * c_) * dt;
        // 角加速度钳制（物理安全约束，先于速度帽）
        const float dv_max = alpha_max_ * dt;
        const float dv = v - v_;
        if (dv > dv_max) {
            v = v_ + dv_max;
        } else if (dv < -dv_max) {
            v = v_ - dv_max;
        }
        if (v > vmax_) {
            v = vmax_;
        } else if (v < -vmax_) {
            v = -vmax_;
        }
        x_ += v * dt;
        v_ = v;
        if (std::fabs(target - x_) < rest_delta_ && std::fabs(v_) < rest_speed_) {
            x_ = target;   // 静止吸附：消尾部微写
            v_ = 0.0f;
        }
        return x_;
    }

    bool settled(float target) const
    {
        return std::fabs(target - x_) < rest_delta_ && std::fabs(v_) < rest_speed_;
    }

    float x() const { return x_; }
    float v() const { return v_; }

private:
    float x_ = 0.0f;
    float v_ = 0.0f;
    float k_ = 650.0f;        // 默认 240 dps 满档
    float c_ = 51.0f;         // ≈ 2*sqrt(650)
    float vmax_ = 240.0f;
    float rest_delta_ = 0.5f;
    float rest_speed_ = 0.5f;
    float omega_max_ = kOmegaMaxDps;
    float alpha_max_ = kAlphaMaxDps2;
};
