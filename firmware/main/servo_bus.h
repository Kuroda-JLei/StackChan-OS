#pragma once

#include <cstdint>

// Feetech SCS serial-bus servos (yaw id=1, pitch id=2), position mode only
// (WritePos/ReadPos). Maps degrees <-> raw ticks (0.3125 deg/tick) + feedback.
// Assembly zero ticks are runtime values persisted in NVS (stackchan/zyaw,
// stackchan/zpitch) so each unit can be calibrated in place (PROTOCOL W7).
class ServoBus {
public:
    // 俯仰物理下限（raw 格）。协议通告与总线夹紧共用这一个数，避免出现「固件以为
    // 还能往下、总线却已经贴在 380 不动」的假到位。2026-12-09 加，值仍是真机实测的
    // 380，只把原来散在 .cpp 里的数字挪成公开常量。
    static constexpr int kPitchRawSafeLo = 380;

    bool init();

    // Write both targets (degrees, already clamped by caller). time_ms is the
    // SCS "time-to-target" parameter: 0 = full speed (jarring); matching the
    // caller's update period makes the servo glide between steps. speed fills
    // the SCS goal-speed register (46/47): 0 = no limit, otherwise a cap in
    // raw ticks per second (see speed_from_dps).
    void set_targets_deg(float yaw_deg, float pitch_deg, uint16_t time_ms = 0, uint16_t speed = 0);

    // 角速度档（deg/s）换算成 SCS 速度寄存器值，按 raw 格/秒解释（0.3125°/格）。
    // 仓库里没有飞特速度单位的权威文档，真机若发现单位不同只改这一处。
    static uint16_t speed_from_dps(float dps);

    // Read actual angles; returns false if either read is invalid.
    bool read_deg(float& yaw_deg, float& pitch_deg);

    // Read raw ticks (calibration path; bypasses the zero mapping).
    bool read_raw(int& yaw_raw, int& pitch_raw);

    // Read a servo's status block. Returns false on comm error.
    bool read_feedback(int id, int& pos, int& current, int& load);

    // One-shot bus diagnostic: ping IDs 1..16 with ReadPos, store the IDs
    // that answered into out_ids, return the responder count. Used to detect
    // unprogrammed servo IDs / dead bus in the field.
    int scan_responders(int* out_ids, int capacity);

    // Last-resort diagnostic: sweep common Feetech baud rates scanning IDs
    // 1..8 at each. On a hit the bus STAYS at the working baud (recovery from
    // a servo whose baud was reprogrammed), out_baud gets the rate and the
    // responder count is returned. On total failure the bus is restored to
    // the configured baud and 0 is returned.
    int sweep_baud_responders(int* out_ids, int capacity, int* out_baud);

    void enable_torque(bool on);

    static int deg_to_raw(int zero, float deg);
    static float raw_to_deg(int zero, int raw);

    // Active assembly zero ticks (NVS calibration, else the factory constant).
    int yaw_zero() const { return yaw_zero_; }
    int pitch_zero() const { return pitch_zero_; }
    // Persist new zeros to NVS and apply immediately.
    bool calibrate_zero(int yaw_zero, int pitch_zero);
    void factory_zero();

private:
    bool begun_ = false;
    int yaw_zero_ = 460;    // last-resort fallback; ServoBus::init() overwrites this
    int pitch_zero_ = 685;  // from kYawZeroFactory/kPitchZeroFactory, so no second copy
};
