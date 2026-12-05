#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <map>
#include <mutex>
#include <string>

#include "motion.h"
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

    // P2 sensor event entry points (called from sensor tasks).
    void on_touch(const std::string& gesture);
    void on_imu_shake();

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
    void provide_vision_error(float yaw_err, float pitch_err);

    // P2: the LED ring lives outside the control core; install a sink so the
    // engine can drive it from emotion / rgb commands / power state.
    void set_rgb_hook(std::function<void(int)> hook);

private:
    struct Link {
        std::function<void(const std::string&)> send;
    };

    std::string hello_json(const std::string& role);
    std::string state_json();
    void handle_cmd(const std::string& cid, void* root, const std::function<void(const std::string&)>& send);
    void refresh_power();
    void emit_event(const std::string& name, const std::string& field, const std::string& value);
    void broadcast_json(const std::string& msg);
    void wake_from_power_save();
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
    uint64_t last_rx_us_ = 0;
    uint64_t last_power_us_ = 0;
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

    // P2: avatar + power save
    std::string emotion_ = "neutral";
    bool dimmed_ = false;
    bool torque_released_ = false;
    float breath_y_ = 0.0f;
    float breath_p_ = 45.0f;
    uint64_t last_breath_us_ = 0;

    // P2: emotion auto-fallback, RGB override, low-battery, night mode.
    bool low_batt_ = false;
    bool night_ = false;
    bool muted_ = false;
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
