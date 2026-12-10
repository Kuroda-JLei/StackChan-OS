// motion.h — 手掰示教录制/回放 + 节拍跳舞（PROTOCOL P4 §motion，契约唯一真源）。
//
// 单写者纪律：command() 只在 ControlEngine::on_line（mtx_ 内）调用；
// target() 只在 ControlEngine::tick 调用。本模块输出期望位姿给控制核的
// pend submit 点，永不直接驱动 servo（enable_torque 由 tick 任务串行执行）。
//
// 状态机（mode_ 唯一写者 = command/tick）::
//
//   IDLE ──teach_start─▶ TEACH ──teach_stop / 5s 无动静──▶ IDLE（自动上力）
//   IDLE ──play(有帧)──▶ PLAY ──末帧播完──▶ IDLE
//   IDLE ──dance───────▶ DANCE ──序列走完──▶ IDLE
//   TEACH/PLAY/DANCE ──stop / 任意 cmd 到达──▶ IDLE（人类优先）
//
// 回放/跳舞输出经 60°/s 二阶弹簧平滑（N07，vmax 封顶满足 PROTOCOL P4 硬规 2），行程照常由控制核软限位。
#pragma once

#include <cstdint>

#include "action_registry.h"
#include "spring.h"

class ServoBus;

class MotionEngine {
public:
    enum class Mode : uint8_t { IDLE, TEACH, PLAY, DANCE, GESTURE };
    static constexpr int kMaxFrames = 2000;   // 与 backend/teach_replay.py 同上限
    // W9 社交原语关键帧：相对基线偏移（deg）+ 步时长（ms）。
    // N65：表结构由 action_registry.h（注册表生成物）承载，GStep 是其别名。
    using GStep = action_registry::Step;

    void init(ServoBus* servos);

    // 结果码（control 层据此回 error/event）：
    //   kOk         已受理且模式变化（调用方广播 motion_mode event）
    //   kUnchanged  已受理但模式不变（clear）
    //   kBadState   与当前模式不匹配（空轨迹 play / 非录制态 teach_stop 等）
    //   kUnknown    cmd 不在契约枚举内
    enum Result : uint8_t { kOk, kUnchanged, kBadState, kUnknown };
    Result command(const char* cmd, uint64_t now_us);

    Mode mode() const { return mode_; }
    bool teaching() const { return mode_ == Mode::TEACH; }
    int frames() const { return count_; }

    // 100Hz tick：TEACH 采样；PLAY/DANCE/GESTURE 输出斜率限幅后的期望位姿。
    // 返回 true = 本拍有驱动目标；序列自然结束会自行回 IDLE（返回 false）。
    bool target(uint64_t now_us, float& yaw, float& pitch);

private:
    struct Frame {
        float yaw, pitch;
        uint32_t t_ms;
    };

    void enter(Mode m, uint64_t now_us);
    float step_dt(uint64_t now_us);
    void record_sample(uint64_t now_us);
    void play_pose(uint64_t now_us, float& yaw, float& pitch) const;   // 未限幅原始插值
    bool dance_done(uint64_t now_us) const;

    ServoBus* servos_ = nullptr;
    Mode mode_ = Mode::IDLE;

    Frame* frames_ = nullptr;     // PSRAM 环（容量硬上限 kMaxFrames，满丢最旧）
    int start_ = 0;
    int count_ = 0;
    uint64_t teach_t0_us_ = 0;
    uint64_t last_sample_us_ = 0;
    uint64_t last_motion_us_ = 0;
    float last_y_ = 0.0f, last_p_ = 45.0f;    // 示教动静判定

    uint64_t seq_start_us_ = 0;
    uint64_t last_target_us_ = 0;              // 自适应 dt 的上次推进时刻
    float out_y_ = 0.0f, out_p_ = 45.0f;      // 弹簧平滑输出状态
    Spring2 spr_y_, spr_p_;                   // N07 输出弹簧（60°/s 临界阻尼档）

    // W9/N65: GESTURE 播放态（基线位姿 + 注册表手势定义，含 settle_ms 收尾窗）。
    const action_registry::Gesture* gesture_def_ = nullptr;
    uint32_t gesture_span_ms_ = 0;
    float base_y_ = 0.0f, base_p_ = 45.0f;
};
