#pragma once

#include <cstdint>

// Feetech SCS serial-bus servos (yaw id=1, pitch id=2), position mode only
// (WritePos/ReadPos). Maps degrees <-> raw ticks (0.3125 deg/tick) + feedback.
class ServoBus {
public:
    bool init();

    // Write both targets (degrees, already clamped by caller).
    void set_targets_deg(float yaw_deg, float pitch_deg);

    // Read actual angles; returns false if either read is invalid.
    bool read_deg(float& yaw_deg, float& pitch_deg);

    // Read a servo's status block. Returns false on comm error.
    bool read_feedback(int id, int& pos, int& current, int& load);

    void enable_torque(bool on);

    static int deg_to_raw(int zero, float deg);
    static float raw_to_deg(int zero, int raw);

private:
    bool begun_ = false;
};
