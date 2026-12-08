// vision_pid.h — GC0308 本地人脸检测 + PID 平滑跟头闭环（PROTOCOL P4 §face）。
//
// 阈值镜像 backend/face_pid.py（契约 tests/P4_CONTRACT.md §1，改实现先改契约）：
//   deadzone 3.0° / hysteresis 1.5° / 低通 tau 0.15s / Kp 1.0 / 行程内缩 5°。
//
// 单写者纪律：
//   - enable()/set_travel() 只在 ControlEngine::on_line（持 mtx_）调用；
//   - tick() 只在 ControlEngine::tick 调用（控制核任务，本模块状态唯一写者）；
//   - 检测误差由视觉任务经 provide_error() 跨任务投递（seq/yaw/pitch 三个独立
//     atomic 快照；seq 为单写者递增序号，读侧以「读 seq → 读两值 → 复读 seq」
//     判定是否同一帧，撕裂即沿用上一帧）。除此之外无任何外部可变状态。
//
// 采集现状：GC0308 引脚不在 board_pins.h 已验证表（铁律禁猜线），摄像头抓帧与
// 人脸检测在 bring-up 轮接 esp32-camera；在此之前 provide_error() 无人调用，
// tick() 因「新帧 seq 未推进」自然冻结输出，不产生任何运动。
// 联调与门禁由 backend/face_pid.py 参考实现承接（契约 §1 同一组用例）。
#pragma once

#include <atomic>
#include <cstdint>

class VisionPid {
public:
    void enable(bool on, uint64_t now_us);
    bool enabled() const { return on_; }

    // 视觉任务调用：投递一帧人脸误差（相对当前位姿，deg）。
    void provide_error(float yaw_err, float pitch_err);

    // T3（PROTOCOL face_target）：绝对目标角模式。只在 ControlEngine::on_line
    // （持 mtx_）调用；目标角立即夹紧到 set_travel 行程。进入目标模式即接管，
    // 不再消费 provide_error 帧（与设备端跟头互斥）。
    void set_target(float yaw, float pitch, uint64_t now_us);

    // 回放（PLAY/DANCE）期间目标让位给动作但保持活跃：tick 未被调用时由控制核
    // 刷新保持时间，回放结束/stop 后仍按最后目标生效（PROTOCOL face_target）。
    void keep_target(uint64_t now_us);

    // 控制核 100Hz 调用：返回 true 时 yaw/pitch 为本拍期望位姿。
    // cur_yaw/cur_pitch 是实测位姿（目标模式用它算误差；误差模式忽略）。
    // 目标模式超过 kStaleTimeoutUs 无新目标、误差模式收不到新帧时返回 false
    // （交还控制权，位姿保持）。
    bool tick(uint64_t now_us, float cur_yaw, float cur_pitch,
              float& yaw, float& pitch);

    // 行程由控制核传入（运行时软限位，堵转收窄自动生效）。
    void set_travel(float yaw_lo, float yaw_hi, float pitch_lo, float pitch_hi);

    // FW-8(a)：俯仰中位（= (pitch_lo+pitch_hi)/2）的唯一真源，跨任务可读。
    float pitch_mid() const { return pitch_mid_.load(std::memory_order_relaxed); }

private:
    std::atomic<bool> on_{false};

    // 跨任务帧快照（唯一允许被外部写的数据）。
    std::atomic<uint32_t> seq_{0};
    std::atomic<float> err_y_{0.0f};
    std::atomic<float> err_p_{0.0f};

    uint32_t last_seq_ = 0;             // 以下均为控制核任务私有
    float fy_ = 0.0f, fp_ = 0.0f;       // 低通后的误差
    bool moving_y_ = false, moving_p_ = false;
    float out_y_ = 0.0f, out_p_ = 45.0f;
    float yaw_lo_ = -123.0f, yaw_hi_ = 123.0f;
    float pitch_lo_ = 8.0f, pitch_hi_ = 60.0f;   // 执行行程：机械 3..65° 内缩 5°
    std::atomic<float> pitch_mid_{34.0f};           // FW-8(a)：set_travel 时刷新，供相机侧读
    uint64_t started_us_ = 0;
    uint64_t last_frame_us_ = 0;

    // T3 目标模式（on_line 与 tick 都在 mtx_ 内，互斥安全）。
    bool target_active_ = false;
    uint64_t last_target_us_ = 0;
    float tgt_y_ = 0.0f, tgt_p_ = 45.0f;
};
