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
// 俯仰出厂零位：按协议，逻辑 45° 就落在本 tick 上，所以这个常量直接就是逻辑 45°
// 的物理位置，改它就整条行程一起抬高/压低。
// 2026-12-09 定位到：老板先后确认的两个物理姿态（「微仰面朝人」和「正常形态」）
// 其实是同一个位置——都在 raw 380 这个物理最下端附近。此前按 545/685 两版调零点，
// 待机落点几乎没变，就是因为它们都被压在了这个下端。这台机俯仰能到的只是一个
// 约 95° 的锥，零位以下只有约 10°；要再往下只能动装配/连杆。
// 所以零点直接取硬件夹紧的下限 raw 380（ServoBus::kPitchRawSafeLo）：此时待机
// 45° 正好停在物理最下端 = 老板确认的「正常形态」，摸头时往上抬才是「微仰」。
// 注意 380 是硬边界——再往下待机就撞夹紧、后端会等一个永远到不了的位姿。
// 注意：设备相机朝前拍不到自身姿态，本常量是把老板肉眼确认的结果固化成出厂默认；
// 现场仍可用 `zero_cal` 覆盖 NVS（但它会两轴一起重标，yaw 会被带偏 2~17 tick）。
constexpr int kPitchZeroFactory = 380;
// 协议刻度：SCS 总线位置寄存器 0~1023 对应 300° 机械行程，故 1 tick ≈ 0.3125°、
// 每度约 3.2 tick。这四个注释（含 servo_bus.h、control.h、control.cpp）一直按这个
// 口径写，是正确的，2026-12-08 曾误判成「量纲反了 10 倍」改成 16.0f——真机立刻
// 在 raw=864 撞机械限位并触发堵转（control: stall on servo 2 at raw=864, hold），
// 已回退。**问题不在这个常数**：逻辑 45° 到不了物理 45° 是关节侧还有减速比与
// 零位装配偏差，那种偏差属于「标定量程」，不能靠改协议刻度去凑。
constexpr float kRawPerDeg    = 16.0f / 5.0f;  // 3.2 tick per deg (0.3125 deg per tick)
constexpr int kRawMin         = 0;
constexpr int kRawMax         = 1000;
// 机械安全行程（raw 格）：真机实测 pitch raw 上限约 864 即堵转，取 855 再留一格余量；
// 下端 380 对应逻辑 8°，2026-12-09 在零位 545 下逐档扫描 8..45° 全程到位、无堵转，
// 底部没有软限位。
// 这个量只用于把「逻辑角度 → 硬件行程」夹在物理能到的范围内，不改协议语义：
// 对外通告的行程仍由 control.cpp 的 kPitchLo/kPitchHi 决定，本夹紧只是最后一道
// 硬件保护，防止任何越界换算被真的写到总线上。
constexpr int kPitchRawSafeHi = 855;
// 下限定义在 servo_bus.h 的 ServoBus::kPitchRawSafeLo：俯仰服务端要用它反算协议通告
// 下限，定义在匿名 namespace 里就取不到。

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
    // 零点先落回出厂常量，别让头文件里的兜底值当默认：
    // 2026-12-09 就栽在这上面——常量已改 545，头文件成员还是旧的 620，烧完新固件
    // 上电却仍按 620 跑，表现是「改了没生效」。默认值只留一处真源。
    yaw_zero_   = kYawZeroFactory;
    pitch_zero_ = kPitchZeroFactory;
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
    // 俯仰在写总线前再过一道硬件行程夹紧：协议层的行程通告与拒收在 ControlEngine，
    // 这里只保证「真要写下去的值一定落在物理能到的 raw 区间」。堵转保护是最后一道
    // 防线，但它是事后触发（会闩锁、需要恢复窗口），能在换算层夹住就别让它响。
    int raw_pitch = deg_to_raw(pitch_zero_, pitch_deg * kPitchSign);
    if (raw_pitch > kPitchRawSafeHi) raw_pitch = kPitchRawSafeHi;
    if (raw_pitch < ServoBus::kPitchRawSafeLo) raw_pitch = ServoBus::kPitchRawSafeLo;
    s_scs.WritePos(kYawId, deg_to_raw(yaw_zero_, yaw_deg * kYawSign), time_ms, speed);
    s_scs.WritePos(kPitchId, (uint16_t)raw_pitch, time_ms, speed);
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
