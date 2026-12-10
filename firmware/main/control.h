#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <map>
#include <mutex>
#include <string>

#include "motion.h"
#include "spring.h"
#include "vision_pid.h"

class ServoBus;
class AXP2101;

// Single-threaded control core: protocol, safety, limits, heartbeat, mutex.
// Transports (serial / TCP) call attach/on_line/detach; two tasks call tick/push.
class ControlEngine {
public:
    static ControlEngine& instance();

    void init(ServoBus* servos, AXP2101* pmu);
    void start_tasks();

    // Transport link lifecycle. attach returns the assigned role string.
    std::string attach(const std::string& cid, std::function<void(const std::string&)> send);
    void detach(const std::string& cid);

    // Feed one newline-stripped JSON line from a transport.
    void on_line(const std::string& cid, const std::string& line);

    // Periodic work.
    void tick();         // 100 Hz: apply latest target, heartbeat, power, feedback
    void push_states();  // 20 Hz: broadcast state frames

    // Status accessors for the UI.
    int battery();
    bool charging();
    bool has_controller();
    bool has_tcp_link();
    std::string controller();
    float yaw();
    float pitch();
    std::string emotion();
    // P3 face feed: 摸头进行中（腮红/爱心）；gaze_* 为 -1..1 视线偏置（随舵机朝向）。
    bool petting();
    float gaze_x();
    float gaze_y();
    // P3 face_pose 屏幕姿态覆盖（PROTOCOL face_pose 帧）：返回是否有覆盖，out 取 7 参。
    bool face_pose_active();
    void face_pose(float out[7]);

    // P2 sensor event entry points (called from sensor tasks).
    void on_touch(const std::string& gesture);
    void on_imu_shake();
    void on_imu_pickup();

    // 2026-12-07 真机排障：Si12T 链路回报（state.touch_ok / touch_rd_fail / touch_raw）。
    void set_touch_sensor_ok(bool ok);
    void report_touch_raw(const uint8_t intensity[3], bool read_ok);

    // T1: Wi-Fi reconfiguration events (PROTOCOL name=wifi, state
    // connecting/connected/failed_ap; ip only for connected). Called from the
    // transport's reconfiguration tasks; thread-safe (broadcast_json locks).
    void emit_wifi_event(const std::string& state, const std::string& ip);

    // P4 camera frame uplink (called from the camera task on core 1). Sends to
    // the "tcp" link only - serial never carries frames (PROTOCOL P4). Thread-safe:
    // the sink is copied under mtx_ and invoked after the lock is released.
    void broadcast_frame(const std::string& msg);

    // P4 onboard camera hand/target tracking (lock-free calls from camera_task).
    bool vision_enabled() const { return vision_.enabled(); }
    void vision_pose(float& yaw, float& pitch) const;
    float vision_pitch_mid() const;   // FW-8(a)：视觉环路俯仰零偏基准（与 VisionPid 中位同源）
    void provide_vision_error(float yaw_err, float pitch_err);

    // P2: the LED ring lives outside the control core; install a sink so the
    // engine can drive it from emotion / rgb commands / power state.
    void set_rgb_hook(std::function<void(int)> hook);
    // Optional hook that re-asserts the servo power rail (PY32 expander);
    // invoked by the boot bus scan when no servo answers.
    void set_servo_power_hook(std::function<void()> hook) { servo_power_hook_ = std::move(hook); }

private:
    struct Link {
        std::function<void(const std::string&)> send;
    };

    std::string hello_json(const std::string& role);
    std::string state_json();
    void handle_cmd(const std::string& cid, void* root, const std::function<void(const std::string&)>& send);
    void refresh_power();
    // 软件关机收尾：卸力 + 灭背光 + 断 PMIC。在 tick 里延迟执行，
    // 保证 shutdown 回执先出链路再断电。
    void do_shutdown();
    void emit_event(const std::string& name, const std::string& field, const std::string& value);
    void broadcast_json(const std::string& msg);
    std::string motion_mode() const;   // P4: state.motion field

    std::mutex mtx_;
    ServoBus* servos_ = nullptr;
    AXP2101* pmu_ = nullptr;

    std::map<std::string, Link> links_;
    std::string controller_;

    // Pose (degrees). yaw_/pitch_ = actual reported; t* = target.
    float yaw_ = 0.0f;
    float pitch_ = 45.0f;
    float tyaw_ = 0.0f;
    float tpitch_ = 45.0f;
    std::atomic<float> rt_pose_yaw_{0.0f};
    std::atomic<float> rt_pose_pitch_{45.0f};

    int  battery_ = -1;
    bool charging_ = false;
    bool mode_safe_ = false;

    bool  have_pending_ = false;
    float pend_yaw_ = 0.0f;
    float pend_pitch_ = 45.0f;

    uint64_t last_apply_us_ = 0;
    uint64_t last_rx_us_ = 0;      // 链路活跃：任何入站帧（含 ping/hello），仅用于心跳超时
    uint64_t last_user_us_ = 0;    // 用户真实互动：cmd/触摸/IMU/AI/视觉/设置，驱动待机省电与张望
    uint64_t last_power_us_ = 0;
    uint64_t shutdown_at_us_ = 0;   // 非 0 = 到点执行软件关机（0 表示没排程）
    uint64_t last_fb_us_ = 0;
    uint64_t last_stall_us_ = 0;

    // Runtime soft limits (shrunk by stall protection, restored after recovery).
    float rt_yaw_lo_ = 0.0f;
    float rt_yaw_hi_ = 0.0f;
    float rt_pitch_lo_ = 0.0f;
    float rt_pitch_hi_ = 0.0f;
    bool  rt_shrunk_ = false;
    uint64_t last_stall_hit_us_ = 0;

    int last_pos_[2] = {-1, -1};
    int stall_cnt_[2] = {0, 0};
    int last_delta_[2] = {0, 0};   // 堵转判据用：上一步朝目标的方向（换向不算堵转）

    // P2: avatar
    std::string emotion_ = "neutral";
    // 2026-12-07 真机排障计数（state 帧只读观测口）。
    std::atomic<bool> touch_ok_{false};
    std::atomic<uint32_t> touch_cnt_{0};
    std::atomic<uint32_t> touch_rd_fail_{0};
    std::atomic<uint32_t> touch_raw_packed_{0};
    int backlight_pct_ = 100;
    float breath_y_ = 0.0f;
    float breath_p_ = 45.0f;
    // N07 spring submit: the output eases toward (tyaw_, tpitch_) through
    // critically-damped 2nd-order springs configured from slew_dps_ (set per
    // command source); stall protection teleports the springs immediately.
    float smooth_yaw_ = 0.0f;
    float smooth_pitch_ = 45.0f;
    float slew_dps_ = 240.0f;
    Spring2 spr_yaw_;
    Spring2 spr_pitch_;
    // Write sparsity: the half-duplex servo bus stays quiet unless the smoothed
    // output actually moved (or a 1 s keep-alive rewrite is due).
    float last_wr_yaw_ = 999.0f;
    float last_wr_pitch_ = 999.0f;
    uint64_t last_wr_us_ = 0;
    // 静止卸力计时：last_move=写总线的目标真变了；last_target=有新目标提交进来。
    uint64_t last_move_us_ = 0;
    uint64_t last_target_us_ = 0;
    // 写总线只认整格 raw（0.3125°/格）：-1 保证上电第一拍必写。
    int last_wr_raw_yaw_ = -1;
    int last_wr_raw_pitch_ = -1;
    // 观测：写总线尝试 / 因整格未变而跳过的累计（state 里 wr_att / wr_skip）。
    uint32_t wr_att_ = 0;
    uint32_t wr_skip_ = 0;
    // 纯保活重发次数（目标未变、只是到点重发），与目标变化写分开观测。
    uint32_t wr_keep_ = 0;

    // Diagnostic: realised control-loop rate, refreshed once per second.
    uint32_t tick_cnt_ = 0;
    uint32_t tick_hz_ = 0;
    uint64_t last_hz_us_ = 0;
    // Diagnostic: worst tick body duration (us) within the current 1 s window.
    uint32_t tick_max_us_ = 0;
    uint32_t tick_max_win_us_ = 0;
    // Servo feedback liveness: consecutive read failures and total counters.
    uint32_t fb_fail_streak_ = 0;
    uint32_t fb_ok_cnt_ = 0;
    uint32_t fb_fail_cnt_ = 0;
    // Two-phase boot bus scan: 0=pending, 1=first pass done, 2=rescan done.
    // servo_scan_ = responder count (-1 while unknown), exposed in state.
    int bus_scan_state_ = 0;
    int servo_scan_ = -1;
    std::function<void()> servo_power_hook_;   // re-assert the PY32 servo rail

    // P2: emotion auto-fallback, RGB override, low-battery, night mode.
    bool low_batt_ = false;
    bool night_ = false;
    bool muted_ = false;
    // 2026-12-08 老板裁决：闲时不动，待机张望默认关闭（config.idle_motion=true 才开）；
    // 静止卸力**默认关闭**（2026-12-09 改，config.torque_relax=true 才开）：
    // 原来是 true + 静止 400ms 就断力矩，舵机一松力头部就被重力拽下去，
    // 真机表现为 pitch 目标 63 却停在 6.5°、target 与实测长期差 50° 以上，
    // 看起来像「怎么调零点都仰着/垂着」，实际是保持力被切断了。
    // 关掉卸力后 20/26/32/38/45° 五档全部稳停、八秒无漂移。
    bool idle_motion_ = false;
    bool relax_enabled_ = false;
    bool torque_relaxed_ = false;
    uint32_t relax_cnt_ = 0;
    // P3: 摸头状态（Si12T Press/Swipe 置位，Release 清除，tick 12s 兜底）。
    bool petting_ = false;
    uint64_t petting_since_us_ = 0;
    // P3: face_pose 屏幕姿态覆盖；emotion/touch/imu 事件清除（PROTOCOL face_pose 帧）。
    bool face_pose_active_ = false;
    float face_pose_[7] = {12, 13, 26, 0, 0, 0, 0};

    // P4 行为仲裁（PROTOCOL W9）：手动 cmd 后 800ms 内一切自动段让位。
    uint64_t last_cmd_us_ = 0;
    // W9b 手动保持态：cmd 定位后 IdleMotion 永久让位（指哪停哪）；
    // 仅显式 center 回正或触摸/IMU/视觉/AI 等主动交互接管时解除。
    bool manual_hold_ = false;
    // IdleMotion 待机张望：next=UINT64_MAX 表示 pause（有高级活动/看护状态）。
    uint64_t next_idle_look_us_ = UINT64_MAX;
    uint64_t last_idle_look_us_ = 0;         // 最近触发时刻（state.motion="look" 观测窗）
    // HeadPet 蹭手：抚摸前基线 + 恢复排程。
    float pet_prev_yaw_ = 0.0f;
    float pet_prev_pitch_ = 8.0f;      // 摸头前的实测俯仰基准（不是待机常量，见 kIdlePitchDeg）
    std::string pet_prev_emotion_ = "neutral";
    bool pet_prev_transient_ = false;   // FW-3：抚摸前表情是否在计时（Release 时按它恢复）
    uint64_t pet_next_wiggle_us_ = 0;
    uint64_t pet_restore_us_ = UINT64_MAX;
    // 2026-12-09 摸头强化：Press 沿立即出手感小抬（不等 400ms）；连晃第二拍；松手余韵。
    bool pet_impulse_pending_ = false;
    uint8_t pet_bob_phase_ = 0;          // 0=无连晃，2/1=剩余拍数
    uint64_t pet_bob_next_us_ = 0;
    uint64_t pet_love_us_ = 0;           // 本次抚摸起始（love→shy 1.5s 转场用）
    uint64_t pet_afterglow_until_us_ = 0;
    bool pet_afterglow_active_ = false;
    // IMU：晃后摇摆（1.5s 衰减正弦）+ 停稳缓速扶正。
    uint64_t shake_wobble_until_us_ = 0;
    bool shake_recover_pending_ = false;
    int volume_ = 80;      // T3: 0..100 绝对值，NVS stackchan/volume 持久化
    bool volume_dirty_ = false;   // T3: NVS 防抖——值变化后 500ms 空闲才落盘
    uint64_t volume_dirty_us_ = 0;
    int rgb_preset_ = 1;
    bool rgb_user_override_ = false;
    bool emotion_transient_ = false;
    uint64_t emotion_until_us_ = 0;
    std::function<void(int)> rgb_hook_;

    // P4: motion (teach/play/dance) and face-follow. Driven exclusively from
    // on_line (commands, under mtx_) and tick (targets); outputs feed the same
    // 50 Hz submit point as manual cmds - single writer preserved.
    MotionEngine motion_;
    VisionPid vision_;
    bool auto_active_ = false;
    float auto_yaw_ = 0.0f;
    float auto_pitch_ = 45.0f;
};
