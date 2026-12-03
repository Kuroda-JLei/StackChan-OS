#include "servo_bus.h"

#include <cmath>

#include "board_pins.h"
#include "driver/uart.h"
#include "esp_log.h"

#include "SCSCL.h"

static const char* TAG = "servo";

namespace {
constexpr int kYawId          = 1;
constexpr int kPitchId        = 2;
constexpr int kYawZero        = 460;  // verified per-servo zero tick
constexpr int kPitchZero      = 620;
constexpr float kRawPerDeg    = 16.0f / 5.0f;  // 0.3125 deg per tick
constexpr int kRawMin         = 0;
constexpr int kRawMax         = 1000;

SCSCL s_scs;
}  // namespace

int ServoBus::deg_to_raw(int zero, float deg)
{
    int raw = (int)lroundf(zero + deg * kRawPerDeg);
    if (raw < kRawMin) raw = kRawMin;
    if (raw > kRawMax) raw = kRawMax;
    return raw;
}

float ServoBus::raw_to_deg(int zero, int raw)
{
    return (raw - zero) / kRawPerDeg;
}

bool ServoBus::init()
{
    if (!s_scs.begin(boards::kServoUart, boards::kServoBaud, boards::kServoTx, boards::kServoRx)) {
        ESP_LOGE(TAG, "SCS bus begin failed");
        return false;
    }
    begun_ = true;
    enable_torque(true);
    // Center: yaw 0 deg, pitch mid of the 3..87 range.
    set_targets_deg(0.0f, 45.0f);
    ESP_LOGI(TAG, "servo bus ready (yaw=%d pitch=%d)", kYawId, kPitchId);
    return true;
}

void ServoBus::set_targets_deg(float yaw_deg, float pitch_deg)
{
    if (!begun_) {
        return;
    }
    s_scs.WritePos(kYawId, deg_to_raw(kYawZero, yaw_deg), 0, 0);
    s_scs.WritePos(kPitchId, deg_to_raw(kPitchZero, pitch_deg), 0, 0);
}

bool ServoBus::read_deg(float& yaw_deg, float& pitch_deg)
{
    if (!begun_) {
        return false;
    }
    int y = s_scs.ReadPos(kYawId);
    int p = s_scs.ReadPos(kPitchId);
    if (y < 0 || p < 0) {
        return false;
    }
    yaw_deg   = raw_to_deg(kYawZero, y);
    pitch_deg = raw_to_deg(kPitchZero, p);
    return true;
}

bool ServoBus::read_feedback(int id, int& pos, int& current, int& load)
{
    if (!begun_ || s_scs.FeedBack(id) < 0) {
        return false;
    }
    pos     = s_scs.ReadPos(-1);
    current = s_scs.ReadCurrent(-1);
    load    = s_scs.ReadLoad(-1);
    return pos >= 0;
}

void ServoBus::enable_torque(bool on)
{
    if (!begun_) {
        return;
    }
    s_scs.EnableTorque(kYawId, on ? 1 : 0);
    s_scs.EnableTorque(kPitchId, on ? 1 : 0);
}
