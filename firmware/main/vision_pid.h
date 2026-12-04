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

    // 控制核 100Hz 调用：返回 true 时 yaw/pitch 为本拍期望位姿。
    // 超过 kStaleTimeoutUs 收不到新帧会保持输出并返回 false（交还控制权）。
    bool tick(uint64_t now_us, float& yaw, float& pitch);

    // 行程由控制核传入（运行时软限位，堵转收窄自动生效）。
    void set_travel(float yaw_lo, float yaw_hi, float pitch_lo, float pitch_hi);

private:
    bool on_ = false;

    // 跨任务帧快照（唯一允许被外部写的数据）。
    std::atomic<uint32_t> seq_{0};
    std::atomic<float> err_y_{0.0f};
    std::atomic<float> err_p_{0.0f};

    uint32_t last_seq_ = 0;             // 以下均为控制核任务私有
    float fy_ = 0.0f, fp_ = 0.0f;       // 低通后的误差
    bool moving_y_ = false, moving_p_ = false;
    float out_y_ = 0.0f, out_p_ = 45.0f;
    float yaw_lo_ = -123.0f, yaw_hi_ = 123.0f;
    float pitch_lo_ = 8.0f, pitch_hi_ = 82.0f;
    uint64_t started_us_ = 0;
    uint64_t last_frame_us_ = 0;
};
