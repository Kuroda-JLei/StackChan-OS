#include "servo_bus.h"

#include <cmath>

#include "board_pins.h"
#include "driver/uart.h"
#include "esp_log.h"
#include "nvs.h"
#include "nvs_flash.h"

#include "SCSCL.h"

static const char* TAG = "servo";

namespace {
constexpr int kYawId          = 1;
constexpr int kPitchId        = 2;
constexpr int kYawZeroFactory = 460;  // verified per-servo zero tick
constexpr int kPitchZeroFactory = 620;
constexpr float kRawPerDeg    = 16.0f / 5.0f;  // 0.3125 deg per tick
constexpr int kRawMin         = 0;
constexpr int kRawMax         = 1000;

// Axis sign: +1 keeps the verified mapping (larger raw = larger logical
// degree). Flip here only when a unit's horn is mounted mirrored.
constexpr float kYawSign   = 1.0f;
constexpr float kPitchSign = 1.0f;

constexpr char kNvsNs[] = "stackchan";
constexpr char kNvsYawZeroKey[] = "zyaw";
constexpr char kNvsPitchZeroKey[] = "zpitch";

// End=1（大端，与默认一致；官方 SCSCL 内存表 reg 2）/ Level=0：位置写不等舵机应答。
// 默认 Level=1 时每次 WritePos 都要等 Ack（超时 10ms），50Hz 位置写会把 20ms 控制
// 周期与半双工总线吃满，反馈读被饿死——2026-12-07 真机实测 fb_streak=181、tick_hz 68→46。
SCSCL s_scs(1, 0);

bool nvs_ready()
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        if (nvs_flash_erase() == ESP_OK) {
            err = nvs_flash_init();
        }
    }
    return err == ESP_OK;
}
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
    // Assembly zeros: NVS calibration beats the factory defaults.
    if (nvs_ready()) {
        nvs_handle_t h;
        if (nvs_open(kNvsNs, NVS_READONLY, &h) == ESP_OK) {
            int32_t v = 0;
            if (nvs_get_i32(h, kNvsYawZeroKey, &v) == ESP_OK && v >= kRawMin && v <= kRawMax) {
                yaw_zero_ = (int)v;
            }
            if (nvs_get_i32(h, kNvsPitchZeroKey, &v) == ESP_OK && v >= kRawMin && v <= kRawMax) {
                pitch_zero_ = (int)v;
            }
            nvs_close(h);
        }
    }
    begun_ = true;
    enable_torque(true);
    // W7: no snap-to-center here. The control engine reads the actual pose and
    // glides to center itself; an instant jump to (0,45) is what slammed units
    // with assembly offset into the mechanical stop at power-on.
    ESP_LOGI(TAG, "servo bus ready (yaw=%d pitch=%d, zeros=%d/%d)",
             kYawId, kPitchId, yaw_zero_, pitch_zero_);
    return true;
}

uint16_t ServoBus::speed_from_dps(float dps)
{
    if (!(dps > 0.0f)) {
        return 1;
    }
    const float v = dps * kRawPerDeg;
    if (v > 65535.0f) {
        return 65535;
    }
    return (uint16_t)(v < 1.0f ? 1.0f : v);
}

void ServoBus::set_targets_deg(float yaw_deg, float pitch_deg, uint16_t time_ms, uint16_t speed)
{
    if (!begun_) {
        return;
    }
    s_scs.WritePos(kYawId, deg_to_raw(yaw_zero_, yaw_deg * kYawSign), time_ms, speed);
    s_scs.WritePos(kPitchId, deg_to_raw(pitch_zero_, pitch_deg * kPitchSign), time_ms, speed);
}

bool ServoBus::read_deg(float& yaw_deg, float& pitch_deg)
{
    int y = 0, p = 0;
    if (!read_raw(y, p)) {
        return false;
    }
    yaw_deg   = raw_to_deg(yaw_zero_, y) * kYawSign;
    pitch_deg = raw_to_deg(pitch_zero_, p) * kPitchSign;
    return true;
}

bool ServoBus::read_raw(int& yaw_raw, int& pitch_raw)
{
    if (!begun_) {
        return false;
    }
    int y = s_scs.ReadPos(kYawId);
    int p = s_scs.ReadPos(kPitchId);
    if (y < 0 || p < 0) {
        return false;
    }
    yaw_raw = y;
    pitch_raw = p;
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

int ServoBus::scan_responders(int* out_ids, int capacity)
{
    int n = 0;
    if (!begun_) {
        return 0;
    }
    for (int id = 1; id <= 16 && n < capacity; ++id) {
        if (s_scs.ReadPos(id) >= 0) {
            out_ids[n++] = id;
        }
    }
    return n;
}

int ServoBus::sweep_baud_responders(int* out_ids, int capacity, int* out_baud)
{
    static const int kBauds[] = {115200, 500000, 250000, 128000, 57600, 38400};
    if (!begun_) {
        return 0;
    }
    for (size_t b = 0; b < sizeof(kBauds) / sizeof(kBauds[0]); ++b) {
        uart_set_baudrate(s_scs.uart_num, kBauds[b]);
        uart_flush(s_scs.uart_num);
        int n = 0;
        for (int id = 1; id <= 8 && n < capacity; ++id) {
            if (s_scs.ReadPos(id) >= 0) {
                out_ids[n++] = id;
            }
        }
        if (n > 0) {
            if (out_baud) {
                *out_baud = kBauds[b];
            }
            return n;   // bus stays at the working baud
        }
    }
    uart_set_baudrate(s_scs.uart_num, boards::kServoBaud);
    uart_flush(s_scs.uart_num);
    return 0;
}

void ServoBus::enable_torque(bool on)
{
    if (!begun_) {
        return;
    }
    s_scs.EnableTorque(kYawId, on ? 1 : 0);
    s_scs.EnableTorque(kPitchId, on ? 1 : 0);
}

bool ServoBus::calibrate_zero(int yaw_zero, int pitch_zero)
{
    if (yaw_zero < kRawMin || yaw_zero > kRawMax ||
        pitch_zero < kRawMin || pitch_zero > kRawMax) {
        return false;
    }
    if (!nvs_ready()) {
        return false;
    }
    nvs_handle_t h;
    if (nvs_open(kNvsNs, NVS_READWRITE, &h) != ESP_OK) {
        return false;
    }
    esp_err_t err = nvs_set_i32(h, kNvsYawZeroKey, (int32_t)yaw_zero);
    if (err == ESP_OK) {
        err = nvs_set_i32(h, kNvsPitchZeroKey, (int32_t)pitch_zero);
    }
    if (err == ESP_OK) {
        err = nvs_commit(h);
    }
    nvs_close(h);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "zero save failed: %s", esp_err_to_name(err));
        return false;
    }
    yaw_zero_ = yaw_zero;
    pitch_zero_ = pitch_zero;
    ESP_LOGI(TAG, "zero calibrated: yaw=%d pitch=%d", yaw_zero_, pitch_zero_);
    return true;
}

void ServoBus::factory_zero()
{
    yaw_zero_ = kYawZeroFactory;
    pitch_zero_ = kPitchZeroFactory;
    if (!nvs_ready()) {
        return;
    }
    nvs_handle_t h;
    if (nvs_open(kNvsNs, NVS_READWRITE, &h) == ESP_OK) {
        nvs_erase_key(h, kNvsYawZeroKey);
        nvs_erase_key(h, kNvsPitchZeroKey);
        nvs_commit(h);
        nvs_close(h);
    }
    ESP_LOGI(TAG, "zero restored to factory (%d/%d)", yaw_zero_, pitch_zero_);
}
