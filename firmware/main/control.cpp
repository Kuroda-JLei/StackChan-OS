#include "control.h"

#include "action_registry.h"
#include "camera_link.h"
#include "transport.h"

#include <cmath>
#include <cstring>
#include <vector>

#include "axp2101.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs.h"
#include "nvs_flash.h"

#include "cJSON.h"
#include "rgb.h"
#include "servo_bus.h"

#ifndef FIRMWARE_VERSION
#define FIRMWARE_VERSION "0.1.0"
#endif

static const char* TAG = "control";

namespace {
// Mechanical soft travel (director spec / verified servo range).
constexpr float kYawLo = -128.0f;
constexpr float kYawHi = 128.0f;
constexpr float kPitchLo = 3.0f;
// 俯仰行程两端都是真机实测的 raw 极限，折成逻辑角度时要跟上当前零点：
//   上限：pitch raw 到 864 就堵转（control: stall on servo 2 at raw=864），
//         总线夹在 855。零点 380 时即 380 + deg*3.2 <= 855 → deg <= 148，
//         远大于通告值，上限这一侧不再是约束。
//   下限：零点 380 就是机械边界（raw 低于它没有间隙），逻辑 0°。
//         协议通告下端 3° 再内缩 5° = 8°，是从边界往上留出的余量，
//         待机 kIdlePitchDeg 正好取这个值，不越界也不压死。
// 姿态分工（2026-12-09 老板确认，已真机定型）：
//   待机 = 「正常形态」= 物理最低位附近（逻辑 8°，零点 380 下即 raw 406）。
//   摸头 = 「微仰面朝人」= 从这里往上抬（HeadPet 的 +6~15° 增量）。
// 这两者是两个不同物理高度，此前把待机压到最下端才有「微微仰」是把两者搞反了。
// 收的是协议通告值而不是加一层软钳：越界指令必须整帧拒收（PROTOCOL §1），软钳会让
// 后端按目标等到位永远等不到、判成 unconfirmed。
// 按零点 380 折算：上限 (855-380)/3.2 ≈ 148°，实际受协议 68° 约束；下限 (380-380)/3.2 = 0°。
constexpr float kPitchHi = 68.0f;   // 协议上限；零点 380 下 68° = raw 598，远在 855 夹紧之内
constexpr float kMargin = 5.0f;  // executable range is inset by this on each side

constexpr uint64_t kApplyIntervalUs = 20000;     // 50 Hz execution cap
constexpr uint64_t kHeartbeatTimeoutUs = 3500000;  // 3.5 s
constexpr uint64_t kPowerRefreshUs = 1000000;
constexpr uint64_t kFbIntervalUs = 50000;
// 反馈连续失败到这次数就清零 streak 重新按 50ms 探测：1Hz 降频档不是终态。
constexpr uint32_t kFbProbeStreak = 120;
// 低频保活重发（1s 一次）。上力期间不能省：写总线走 SCSCL Level=0 不等应答，一次丢失的
// 写会让头停在旧位姿，没有任何其它机制能把它拉回目标。2026-12-08 起静止即卸力，卸力
// 期间不写总线（保活随之暂停），上力后照旧。1 次/秒相对原先空闲期 ~25 次/秒的写风暴可以忽略。
constexpr uint64_t kKeepAliveUs = 1000000;
constexpr uint64_t kStallIntervalUs = 250000;
constexpr uint64_t kStallRestoreUs = 5000000;  // restore full travel after 5 s clear
constexpr uint64_t kStallCooldownUs = 3000000; // 收窄后 3s 内不再重复收窄
constexpr float kMinBandDeg = 4.0f;           // 收窄后至少保留 4° 可用行程，禁止上下限交叉
// Backlight levels (AXP2101 DLDO1 voltage; set_brightness 0..100 maps to 2.5V..3.3V).
// 100 = 3.3V = the M5GFX/CoreS3 ceiling (reg 28). Daylight always runs at the ceiling:
// the old 60 sat at 2.9V, which reads visibly dim on this panel. No idle dimming.
constexpr int kBacklightNormal = 100;
constexpr int kBacklightNight  = 15;   // deep-night window keeps its documented 15%
// 软件关机延迟：shutdown 回执要赶在 PMIC 断电前出链路，400ms 够一次串口/TCP 往返。
constexpr uint64_t kShutdownDelayUs = 400000;

// N07 spring motion (PROTOCOL §硬性 0.1/0.2): targets flow through a
// critically-damped 2nd-order spring (per-source speed class -> stiffness,
// vmax keeps the speed grade) and each SCS write carries a time-to-target so
// the servo glides between 50 Hz steps instead of snapping at full speed.
constexpr float kSlewCmdDps = 240.0f;    // manual cmd: responsive but gliding
constexpr float kSlewBootDps = 60.0f;    // power-on centering: gentle
constexpr uint16_t kGlideMs = 25;        // SCS time-to-target per 20 ms tick

// W9 行为仲裁（PROTOCOL §W9，2026-12-06 P4）：速度分级 + IdleMotion 参数。
constexpr float kSlewLookDps = 40.0f;      // 视觉跟踪/look 原语：慢速丝滑
[[maybe_unused]] constexpr float kSlewGlanceDps = 120.0f;   // 快瞥：2026-12-08 起不再使用
constexpr float kSlewReturnDps = 25.0f;    // 回正/晃后扶正/待机微望：缓速
constexpr float kSlewPetDps = 60.0f;       // 上电归中、示教回放/跳舞/手势输出
constexpr float kSlewRubDps = 110.0f;      // 摸头蹭手（契约速度分级：rub 110°/s）
constexpr float kSlewRubTapDps = 130.0f;   // 刚摸上第一记：更痛快，只在 Press 首拍用
constexpr float kSlewWobbleDps = 90.0f;    // 晃后摇摆
constexpr uint64_t kManualQuietUs = 800000;    // 手动 cmd 后自动段让位窗口
constexpr uint64_t kIdleQuietUs = 4000000;     // 距最近用户互动超 4s 才允许排程（W9a）
constexpr uint64_t kIdleLookMinUs = 15000000;  // 待机张望（默认关）：开启后 15s 起
constexpr uint64_t kIdleLookVarUs = 15000000;  // +0~15s 随机 → 15~30s 触发
constexpr uint64_t kPetWiggleMinUs = 1200000;  // 蹭手段间隔 1.2~1.8s（老板：要更黏人）
constexpr uint64_t kPetWiggleVarUs = 600000;
constexpr uint64_t kPetRestoreDelayUs = 2500000;  // Release 后 2.5s 甜蜜余韵再回位
constexpr uint64_t kPetAfterglowUs = 2500000;     // 表情余韵与回位同窗
// 待机俯仰真源（2026-12-09）：老板定的「正常形态」= 逻辑 8°。
// 上电归中、晃后扶正、待机张望三处都从这里取，不再各写一个 45.0f。
constexpr float kIdlePitchDeg = 8.0f;
// 摸头反应幅度（2026-12-09 老板：头部触碰反应不够大）。
// 基准取抚摸前实测角度，叠加下面三档增量；档位分布对齐官方 head_pet.h 的三种味道。
constexpr float kPetLiftMin   = 18.0f;   // 持续大抬：pitch +18~25°（受 63° 硬顶截断）
constexpr float kPetLiftMax   = 25.0f;
constexpr float kPetTiltAmp   = 32.0f;   // 撒娇甩头：yaw ±32°（pitch 基本不动）
constexpr float kPetSwayAmp   = 12.0f;   // 大抬附带左右摆 ±12°
// 首触脉冲（Press/Swipe 沿立刻执行，不再等 400ms）。
constexpr float kPetImpulseLiftMin = 12.0f;
constexpr float kPetImpulseLiftMax = 18.0f;
constexpr float kPetImpulseYawAmp  = 12.0f;
constexpr uint64_t kPetBobStepUs   = 240000;   // 连晃两下的第二拍间隔
constexpr float kPetHeadroom  = 2.0f;    // 抬升时离俯仰上限保留的余量
// 静止卸力（2026-12-08）：目标与输出都稳定这么久就断力矩。官方原厂是 200ms。
constexpr uint64_t kRelaxAfterUs = 400000;

uint64_t now_us()
{
    return (uint64_t)esp_timer_get_time();
}

float clampf(float v, float lo, float hi)
{
    return v < lo ? lo : (v > hi ? hi : v);
}


std::string dump(cJSON* j)
{
    if (!j) {
        return "{}";
    }
    char* s = cJSON_PrintUnformatted(j);
    std::string out = s ? s : "{}";
    cJSON_free(s);
    cJSON_Delete(j);
    return out;
}

std::string error_json(const char* code, const cJSON* id, const char* axis)
{
    cJSON* o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "type", "error");
    cJSON_AddStringToObject(o, "code", code);
    if (axis) {
        cJSON_AddStringToObject(o, "axis", axis);
    }
    if (id) {
        cJSON_AddItemToObject(o, "id", cJSON_Duplicate(id, 1));
    }
    return dump(o);
}

// Pure frame builder for {"type":"event",...}: takes no lock, so it is safe
// to call while mtx_ is held; the result can be broadcast after unlocking.
std::string event_json(const std::string& name, const std::string& field, const std::string& value)
{
    cJSON* o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "type", "event");
    cJSON_AddStringToObject(o, "name", name.c_str());
    if (!field.empty()) {
        cJSON_AddStringToObject(o, field.c_str(), value.c_str());
    }
    cJSON_AddNumberToObject(o, "t", (double)now_us() / 1e6);
    return dump(o);
}

// T3 volume persistence. NVS is shared with the Wi-Fi transport, which also
// initialises it lazily; nvs_flash_init is idempotent and internally locked,
// so an early read here cannot race the transport's own init.
constexpr char kNvsNs[] = "stackchan";
constexpr char kNvsVolumeKey[] = "volume";
constexpr int kVolumeDefault = 80;
constexpr int kVolumeMin = 0;
constexpr int kVolumeMax = 100;

bool nvs_ready()
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        if (nvs_flash_erase() == ESP_OK) {
            err = nvs_flash_init();
        }
    }
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "nvs_flash_init failed: %s", esp_err_to_name(err));
        return false;
    }
    return true;
}

// Missing/corrupt key keeps the default; out-of-range values are clamped so a
// stale NVS entry can never escape the 0..100 contract.
int nvs_load_volume()
{
    if (!nvs_ready()) {
        return kVolumeDefault;
    }
    nvs_handle_t h;
    if (nvs_open(kNvsNs, NVS_READONLY, &h) != ESP_OK) {
        return kVolumeDefault;
    }
    int32_t v = kVolumeDefault;
    const esp_err_t err = nvs_get_i32(h, kNvsVolumeKey, &v);
    nvs_close(h);
    if (err != ESP_OK) {
        return kVolumeDefault;
    }
    return v < kVolumeMin ? kVolumeMin : (v > kVolumeMax ? kVolumeMax : (int)v);
}

void nvs_save_volume(int v)
{
    if (!nvs_ready()) {
        return;
    }
    nvs_handle_t h;
    if (nvs_open(kNvsNs, NVS_READWRITE, &h) != ESP_OK) {
        ESP_LOGW(TAG, "volume nvs_open failed");
        return;
    }
    esp_err_t err = nvs_set_i32(h, kNvsVolumeKey, (int32_t)v);
    if (err == ESP_OK) {
        err = nvs_commit(h);
    }
    nvs_close(h);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "volume save failed: %s", esp_err_to_name(err));
    }
}

// Validates one axis value. Returns nullptr if OK, else an error code.
const char* validate_value(const cJSON* item, double& out)
{
    if (!item || item->type != cJSON_Number) {
        return "E_INVALID_TYPE";
    }
    double v = item->valuedouble;
    if (!std::isfinite(v)) {
        return "E_NOT_FINITE";
    }
    out = v;
    return nullptr;
}

// Canonical RGB preset is the integer 1..5 (0 = off). The web client still
// sends its string ids, so accept those too while both sides converge on the
// numeric contract documented in tests/PROTOCOL.md.
int rgb_preset_from_json(const cJSON* item)
{
    if (!item) {
        return -1;
    }
    if (item->type == cJSON_Number) {
        const int p = (int)item->valuedouble;
        return p < 0 ? 0 : (p > 5 ? 5 : p);
    }
    if (!cJSON_IsString(item) || !item->valuestring) {
        return -1;
    }
    const char* s = item->valuestring;
    if (std::strcmp(s, "ice-blue") == 0) return 1;
    if (std::strcmp(s, "warm-amber") == 0) return 2;
    if (std::strcmp(s, "soft-mint") == 0) return 3;
    if (std::strcmp(s, "sunset-blush") == 0) return 4;
    if (std::strcmp(s, "moonlight-white") == 0) return 5;
    if (std::strcmp(s, "off") == 0 || std::strcmp(s, "none") == 0) return 0;
    return -1;
}
}  // namespace

ControlEngine& ControlEngine::instance()
{
    static ControlEngine engine;
    return engine;
}

void ControlEngine::init(ServoBus* servos, AXP2101* pmu)
{
    std::lock_guard<std::mutex> lk(mtx_);
    servos_ = servos;
    pmu_ = pmu;
    rt_yaw_lo_ = kYawLo + kMargin;
    rt_yaw_hi_ = kYawHi - kMargin;
    rt_pitch_lo_ = kPitchLo + kMargin;
    rt_pitch_hi_ = kPitchHi - kMargin;
    last_rx_us_ = now_us();
    last_user_us_ = last_rx_us_;   // W9b: 用户活动计时与链路心跳分离
    motion_.init(servos);
    vision_.set_travel(rt_yaw_lo_, rt_yaw_hi_, rt_pitch_lo_, rt_pitch_hi_);
    volume_ = nvs_load_volume();   // T3: 音量持久化（NVS stackchan/volume）

    // W7: seed from the actual pose, then glide to (0°, kIdlePitchDeg) at a gentle rate.
    // Never snap on power-on: with assembly offset a full-speed jump to the
    // mid-point could drive straight into the mechanical stop.
    // 2026-12-09 顺手把落点从写死的 45 改成待机真源：原来上电必先抬到 45°，
    // 再等 idle 段把它拽回 8°，开机那一下白抬 37°，观感就是「一上电先仰头再垂下来」。
    float y = 0.0f, p = kIdlePitchDeg;
    if (servos_ && servos_->read_deg(y, p)) {
        yaw_ = y;
        pitch_ = p;
    }
    tyaw_ = yaw_;
    tpitch_ = pitch_;
    smooth_yaw_ = yaw_;
    smooth_pitch_ = pitch_;
    spr_yaw_.teleport(yaw_);    // N07: 弹簧从真实姿态零速起振，上电不冲
    spr_pitch_.teleport(pitch_);
    breath_y_ = yaw_;
    breath_p_ = pitch_;
    rt_pose_yaw_.store(yaw_, std::memory_order_relaxed);
    rt_pose_pitch_.store(pitch_, std::memory_order_relaxed);
    slew_dps_ = kSlewBootDps;
    pend_yaw_ = 0.0f;
    pend_pitch_ = kIdlePitchDeg;
    have_pending_ = true;
}

std::string ControlEngine::hello_json(const std::string& role)
{
    cJSON* o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "type", "hello");
    cJSON_AddStringToObject(o, "fw", FIRMWARE_VERSION);
    cJSON_AddStringToObject(o, "role", role.c_str());
    cJSON* lim = cJSON_AddObjectToObject(o, "limits");
    cJSON* y = cJSON_AddArrayToObject(lim, "yaw");
    cJSON_AddItemToArray(y, cJSON_CreateNumber(kYawLo));
    cJSON_AddItemToArray(y, cJSON_CreateNumber(kYawHi));
    cJSON* p = cJSON_AddArrayToObject(lim, "pitch");
    cJSON_AddItemToArray(p, cJSON_CreateNumber(kPitchLo));
    cJSON_AddItemToArray(p, cJSON_CreateNumber(kPitchHi));
    cJSON_AddNumberToObject(lim, "safe_margin", kMargin);
    cJSON_AddNumberToObject(o, "cmd_max_hz", 50);
    cJSON_AddNumberToObject(o, "heartbeat_timeout", 3.5);
    cJSON* caps = cJSON_AddArrayToObject(o, "caps");
    cJSON_AddItemToArray(caps, cJSON_CreateString("rgb"));
    cJSON_AddItemToArray(caps, cJSON_CreateString("emotion"));
    cJSON_AddItemToArray(caps, cJSON_CreateString("night"));
    cJSON_AddItemToArray(caps, cJSON_CreateString("motion"));
    cJSON_AddItemToArray(caps, cJSON_CreateString("face"));
    cJSON_AddItemToArray(caps, cJSON_CreateString("face_pose"));
    if (camera_link_available()) {
        cJSON_AddItemToArray(caps, cJSON_CreateString("camera"));
    }
    // N65: motion 帧 name 全集回显（注册表生成物单一真源，PROTOCOL §P4）。
    cJSON* mn = cJSON_AddArrayToObject(o, "motion_names");
    for (int i = 0; i < action_registry::kMotionNameCount; ++i) {
        cJSON_AddItemToArray(mn, cJSON_CreateString(action_registry::kMotionNames[i]));
    }
    return dump(o);
}

std::string ControlEngine::state_json()
{
    const double t = (double)now_us() / 1e6;
    cJSON* o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "type", "state");
    cJSON_AddNumberToObject(o, "t", t);
    cJSON_AddNumberToObject(o, "yaw", yaw_);
    cJSON_AddNumberToObject(o, "pitch", pitch_);
    // W9b: target 上报基准目标（breath_*），不含呼吸正弦瞬时扰动——
    // 手动保持期间 target 读数必须稳定，呼吸只作用于伺服输出层。
    cJSON_AddNumberToObject(o, "target_yaw", breath_y_);
    cJSON_AddNumberToObject(o, "target_pitch", breath_p_);
    cJSON_AddNumberToObject(o, "smooth_yaw", smooth_yaw_);
    cJSON_AddNumberToObject(o, "smooth_pitch", smooth_pitch_);
    cJSON_AddNumberToObject(o, "battery", battery_ < 0 ? 0 : battery_);
    cJSON_AddBoolToObject(o, "charging", charging_);
    cJSON_AddStringToObject(o, "mode", mode_safe_ ? "safe" : "online");
    if (controller_.empty()) {
        cJSON_AddNullToObject(o, "controller");
    } else {
        cJSON_AddStringToObject(o, "controller", controller_.c_str());
    }
    cJSON_AddStringToObject(o, "fw", FIRMWARE_VERSION);
    cJSON_AddStringToObject(o, "emotion", emotion_.c_str());
    cJSON_AddBoolToObject(o, "pose_active", face_pose_active_);
    cJSON_AddStringToObject(o, "motion", motion_mode().c_str());
    cJSON_AddNumberToObject(o, "rgb_preset", rgb_preset_);
    cJSON_AddStringToObject(o, "rgb_mode",
                            !rgb_user_override_ ? "follow" : (rgb_preset_ == 0 ? "off" : "manual"));
    cJSON_AddBoolToObject(o, "night", night_);
    cJSON_AddBoolToObject(o, "muted", muted_);
    cJSON_AddBoolToObject(o, "idle_motion", idle_motion_);
    cJSON_AddBoolToObject(o, "relaxed", torque_relaxed_);
    cJSON_AddNumberToObject(o, "relax_cnt", relax_cnt_);
    cJSON_AddNumberToObject(o, "volume", volume_);
    cJSON_AddNumberToObject(o, "tick_hz", tick_hz_);
    cJSON_AddNumberToObject(o, "tick_ms", tick_max_us_ / 1000.0);
    cJSON_AddNumberToObject(o, "fb_ok", fb_ok_cnt_);
    cJSON_AddNumberToObject(o, "fb_fail", fb_fail_cnt_);
    cJSON_AddNumberToObject(o, "fb_streak", fb_fail_streak_);
    cJSON_AddNumberToObject(o, "wr_att", wr_att_);
    cJSON_AddNumberToObject(o, "wr_skip", wr_skip_);
    cJSON_AddNumberToObject(o, "wr_keep", wr_keep_);
    // USB-serial TX health: tx_drop growing while tx_ok stalls means the host
    // stopped draining the link. The control loop no longer stalls with it.
    cJSON_AddNumberToObject(o, "tx_ok", transport_serial_tx_ok());
    cJSON_AddNumberToObject(o, "tx_drop", transport_serial_tx_drop());
    cJSON_AddNumberToObject(o, "servo_scan", servo_scan_);
    // 2026-12-07 真机排障：设备 ESP_LOG 经 USB 串口被后端当作噪声丢弃，state 帧是
    // 唯一只读观测口——把触摸链路（初始化/读失败/原始强度）、背光档位与零点暴露出来。
    cJSON_AddBoolToObject(o, "touch_ok", touch_ok_.load(std::memory_order_relaxed));
    cJSON_AddNumberToObject(o, "touch_cnt", touch_cnt_.load(std::memory_order_relaxed));
    cJSON_AddNumberToObject(o, "touch_rd_fail", touch_rd_fail_.load(std::memory_order_relaxed));
    {
        const uint32_t packed = touch_raw_packed_.load(std::memory_order_relaxed);
        cJSON* raw = cJSON_AddArrayToObject(o, "touch_raw");
        cJSON_AddItemToArray(raw, cJSON_CreateNumber((double)(packed & 0xFF)));
        cJSON_AddItemToArray(raw, cJSON_CreateNumber((double)((packed >> 8) & 0xFF)));
        cJSON_AddItemToArray(raw, cJSON_CreateNumber((double)((packed >> 16) & 0xFF)));
    }
    cJSON_AddNumberToObject(o, "backlight", backlight_pct_);
    if (servos_) {
        cJSON_AddNumberToObject(o, "zero_yaw", servos_->yaw_zero());
        cJSON_AddNumberToObject(o, "zero_pitch", servos_->pitch_zero());
    }
    // 运行时行程（堵转保护会收窄）：行程被压窄时 state 里能直接看出来。
    cJSON_AddBoolToObject(o, "shrunk", rt_shrunk_);
    cJSON_AddNumberToObject(o, "yaw_lo", rt_yaw_lo_);
    cJSON_AddNumberToObject(o, "yaw_hi", rt_yaw_hi_);
    cJSON_AddNumberToObject(o, "pitch_lo", rt_pitch_lo_);
    cJSON_AddNumberToObject(o, "pitch_hi", rt_pitch_hi_);
    return dump(o);
}

std::string ControlEngine::attach(const std::string& cid, std::function<void(const std::string&)> send)
{
    std::string role;
    std::string hello;
    {
        std::unique_lock<std::mutex> lk(mtx_);
        const bool first = controller_.empty();
        role = first ? "controller" : "observer";
        if (first) {
            controller_ = cid;
            mode_safe_ = false;
        }
        links_[cid] = Link{send};
        last_rx_us_ = now_us();
        hello = hello_json(role);
    }
    if (send) {
        send(hello);
    }
    ESP_LOGI(TAG, "attach %s as %s", cid.c_str(), role.c_str());
    return role;
}

void ControlEngine::detach(const std::string& cid)
{
    std::lock_guard<std::mutex> lk(mtx_);
    links_.erase(cid);
    if (controller_ == cid) {
        controller_.clear();
        if (!links_.empty()) {
            controller_ = links_.begin()->first;
            mode_safe_ = false;
        }
    }
    ESP_LOGI(TAG, "detach %s", cid.c_str());
}

void ControlEngine::on_line(const std::string& cid, const std::string& line)
{
    std::function<void(const std::string&)> send;
    std::string out;
    // Frames queued while mtx_ is held; broadcast only after the lock is
    // released (broadcast_json re-takes mtx_, which is not recursive).
    std::string deferred_ev;
    {
        std::lock_guard<std::mutex> lk(mtx_);
        auto it = links_.find(cid);
        if (it == links_.end()) {
            return;
        }
        send = it->second.send;

        cJSON* root = cJSON_ParseWithLength(line.c_str(), line.size());
        if (!root || !cJSON_IsObject(root)) {
            if (root) cJSON_Delete(root);
            out = error_json("E_BAD_JSON", nullptr, nullptr);
        } else {
            cJSON* titem = cJSON_GetObjectItem(root, "type");
            const char* type = (titem && cJSON_IsString(titem)) ? titem->valuestring : nullptr;
            // FW-8(c)：错误帧一律带回请求 id，前端才能按 id 配对。此前只有
            // cmd / volume / face_target / zero_cal 四个分支带，其余分支全丢。
            cJSON* req_id = cJSON_GetObjectItem(root, "id");

            if (!type) {
                out = error_json("E_UNKNOWN_TYPE", req_id, nullptr);
            } else if (std::strcmp(type, "shutdown") == 0) {
                // 软件关机：这里只排程，不断电。原因有二——
                // 1) 回执要由 on_line 返回后统一 send，当场断电就发不出去；
                // 2) 断电会给舵机卸力，必须等回执先出链路，否则前端只看到「卡死」。
                if (!controller_.empty() && cid != controller_) {
                    out = error_json("E_NOT_CONTROLLER", req_id, nullptr);
                } else {
                    shutdown_at_us_ = now_us() + kShutdownDelayUs;
                    cJSON* ack = cJSON_CreateObject();
                    cJSON_AddStringToObject(ack, "type", "shutdown_ack");
                    cJSON_AddBoolToObject(ack, "ok", true);
                    if (req_id) {
                        cJSON_AddItemToObject(ack, "id", cJSON_Duplicate(req_id, true));
                    }
                    char* txt = cJSON_PrintUnformatted(ack);
                    if (txt) {
                        out = txt;
                        cJSON_free(txt);
                    }
                    cJSON_Delete(ack);
                    ESP_LOGW(TAG, "shutdown scheduled in %llu ms",
                             (unsigned long long)(kShutdownDelayUs / 1000));
                }
            } else if (std::strcmp(type, "cmd") == 0) {
                cJSON* id = cJSON_GetObjectItem(root, "id");
                if (!controller_.empty() && cid != controller_) {
                    out = error_json("E_NOT_CONTROLLER", id, nullptr);
                } else {
                    double yaw = 0, pitch = 0;
                    const char* code = validate_value(cJSON_GetObjectItem(root, "yaw"), yaw);
                    const char* axis = "yaw";
                    if (!code) {
                        code = validate_value(cJSON_GetObjectItem(root, "pitch"), pitch);
                        axis = "pitch";
                    }
                    if (!code && (yaw < kYawLo || yaw > kYawHi)) {
                        code = "E_OUT_OF_RANGE";
                        axis = "yaw";
                    }
                    if (!code && (pitch < kPitchLo || pitch > kPitchHi)) {
                        code = "E_OUT_OF_RANGE";
                        axis = "pitch";
                    }
                    if (code) {
                        out = error_json(code, id, axis);
                    } else if (motion_.teaching()) {
                        // PROTOCOL P4 hard rule 3: no cmd takeover during teach.
                        out = error_json("E_BAD_STATE", id, nullptr);
                    } else {
                        const uint64_t now = now_us();
                        // Human priority: leave face-follow / auto replay.
                        vision_.enable(false, now);
                        motion_.command("stop", now);
                        auto_active_ = false;
                        slew_dps_ = kSlewCmdDps;
                        pend_yaw_ = (float)yaw;
                        pend_pitch_ = (float)pitch;
                        have_pending_ = true;
                        last_rx_us_ = now;
                        last_user_us_ = now;   // W9b: 用户活动计时
                        // W9b: 手动定位 = 保持态（IdleMotion 永久让位，指哪停哪）；
                        // 显式 center:true 回正 = 交还待机生命感。
                        const cJSON* ctr = cJSON_GetObjectItem(root, "center");
                        manual_hold_ = !(ctr && cJSON_IsTrue(ctr));
                        last_cmd_us_ = now;   // W9: 自动段 800ms 让位窗
                        // W9: 人类介入立即取消待机张望与晃后动作（手势播放已被 stop 收掉）
                        next_idle_look_us_ = UINT64_MAX;
                        shake_wobble_until_us_ = 0;
                        shake_recover_pending_ = false;
                        if (mode_safe_) {
                            mode_safe_ = false;
                        }
                        if (emotion_ == "sleepy") {
                            emotion_ = "neutral";
                            if (!rgb_user_override_) {
                                rgb_preset_ = night_ ? 5 : 1;
                                if (rgb_hook_) rgb_hook_(rgb_preset_);
                            }
                        }
                        // No per-frame `queued` ack on the device link: a
                        // 50 Hz stream would otherwise occupy most of the
                        // 115200-baud serial bandwidth. The local backend
                        // issues the `queued` ack to the browser; the device
                        // only reports errors, keeping dev->pc traffic to the
                        // 20 Hz state stream.
                    }
                }
            } else if (std::strcmp(type, "ping") == 0) {
                last_rx_us_ = now_us();
                if (mode_safe_) {
                    mode_safe_ = false;
                }
                cJSON* titem2 = cJSON_GetObjectItem(root, "t");
                cJSON* resp = cJSON_CreateObject();
                cJSON_AddStringToObject(resp, "type", "pong");
                cJSON_AddItemToObject(resp, "t", titem2 ? cJSON_Duplicate(titem2, 1) : cJSON_CreateNull());
                cJSON_AddNumberToObject(resp, "rx_t", (double)now_us() / 1e6);
                out = dump(resp);
            } else if (std::strcmp(type, "state_req") == 0) {
                out = state_json();
            } else if (std::strcmp(type, "rgb") == 0 || std::strcmp(type, "led") == 0) {
                last_rx_us_ = now_us();
                last_user_us_ = last_rx_us_;
                const cJSON* mj = cJSON_GetObjectItem(root, "mode");
                if (mj && cJSON_IsString(mj) && std::strcmp(mj->valuestring, "follow") == 0) {
                    rgb_user_override_ = false;
                    rgb_preset_ = night_ ? 5 : rgb_preset_for_emotion(emotion_.c_str());
                    if (rgb_hook_) rgb_hook_(rgb_preset_);
                } else {
                    const int p = rgb_preset_from_json(cJSON_GetObjectItem(root, "preset"));
                    if (p >= 0) {
                        rgb_preset_ = p;
                        rgb_user_override_ = true;   // 含 0：用户锁定关闭，见 PROTOCOL 灯效三态
                        if (rgb_hook_) rgb_hook_(p);
                    }
                }
                out = state_json();
            } else if (std::strcmp(type, "emotion") == 0) {
                last_rx_us_ = now_us();
                last_user_us_ = last_rx_us_;
                cJSON* nj = cJSON_GetObjectItem(root, "name");
                if (nj && cJSON_IsString(nj)) {
                    emotion_ = nj->valuestring;
                    emotion_transient_ = (emotion_ != "sleepy");
                    face_pose_active_ = false;   // P3: emotion 事件清除姿态覆盖（PROTOCOL face_pose）
                    uint64_t hold_us = 4500000ULL;
                    const cJSON* hj = cJSON_GetObjectItem(root, "hold_ms");
                    if (hj && cJSON_IsNumber(hj)) {
                        double ms = hj->valuedouble;
                        if (ms == 0.0) {
                            hold_us = UINT64_MAX;   // W8: 手动锁定持久保持
                        } else {
                            if (ms < 200.0) ms = 200.0;
                            if (ms > 30000.0) ms = 30000.0;
                            hold_us = (uint64_t)(ms * 1000.0);
                        }
                    }
                    emotion_until_us_ = hold_us == UINT64_MAX ? UINT64_MAX : now_us() + hold_us;
                    if (!rgb_user_override_) {
                        rgb_preset_ = night_ ? 5 : rgb_preset_for_emotion(emotion_.c_str());
                        if (rgb_hook_) rgb_hook_(rgb_preset_);
                    }
                }
                out = state_json();
            } else if (std::strcmp(type, "face_pose") == 0) {
                // P3 (PROTOCOL): 屏幕姿态参数覆盖；emotion/touch/imu 事件清除。
                last_rx_us_ = now_us();
                last_user_us_ = last_rx_us_;
                const cJSON* pj = cJSON_GetObjectItem(root, "params");
                if (!pj || cJSON_IsNull(pj)) {
                    face_pose_active_ = false;
                    out = state_json();
                } else if (cJSON_IsArray(pj) && cJSON_GetArraySize(pj) == 7) {
                    static const float kLo[7] = {6, 1, 8, -8, 0, -10, -10};
                    static const float kHi[7] = {20, 20, 40, 8, 14, 10, 10};
                    bool ok = true;
                    float v[7];
                    for (int i = 0; i < 7; ++i) {
                        const cJSON* it = cJSON_GetArrayItem(pj, i);
                        if (!it || !cJSON_IsNumber(it)) {
                            ok = false;
                            break;
                        }
                        const double d = it->valuedouble;
                        v[i] = (float)(d < kLo[i] ? kLo[i] : (d > kHi[i] ? kHi[i] : d));
                    }
                    if (ok) {
                        for (int i = 0; i < 7; ++i) face_pose_[i] = v[i];
                        face_pose_active_ = true;
                        out = state_json();
                    } else {
                        out = error_json("E_INVALID_TYPE", req_id, nullptr);
                    }
                } else {
                    out = error_json("E_INVALID_TYPE", req_id, nullptr);
                }
            } else if (std::strcmp(type, "face") == 0) {
                if (!controller_.empty() && cid != controller_) {
                    out = error_json("E_NOT_CONTROLLER", req_id, nullptr);
                } else {
                    cJSON* on = cJSON_GetObjectItem(root, "on");
                    if (cJSON_IsBool(on)) {
                        const uint64_t now = now_us();
                        vision_.set_travel(rt_yaw_lo_, rt_yaw_hi_, rt_pitch_lo_, rt_pitch_hi_);
                        vision_.enable(cJSON_IsTrue(on), now);
                        last_user_us_ = now;   // W9b: 开关跟踪 = 用户互动
                        if (!cJSON_IsTrue(on)) {
                            auto_active_ = false;   // hand control back; breathing resumes
                        }
                        out = state_json();
                    } else {
                        out = error_json("E_INVALID_TYPE", req_id, nullptr);
                    }
                }
            } else if (std::strcmp(type, "volume") == 0) {
                // T3 (PROTOCOL): absolute 0..100 volume, persisted to NVS
                // stackchan/volume. Never rides the `config` frame (P-13).
                cJSON* id = cJSON_GetObjectItem(root, "id");
                if (!controller_.empty() && cid != controller_) {
                    out = error_json("E_NOT_CONTROLLER", id, nullptr);
                } else {
                    cJSON* vj = cJSON_GetObjectItem(root, "value");
                    double v = 0.0;
                    const char* code = validate_value(vj, v);
                    if (code) {
                        out = error_json(code, id, nullptr);
                    } else if (v < kVolumeMin || v > kVolumeMax) {
                        out = error_json("E_OUT_OF_RANGE", id, nullptr);
                    } else {
                        const int nv = (int)std::lround(v);   // 非整数按就近取整（契约）
                        if (nv != volume_) {
                            volume_ = nv;
                            volume_dirty_ = true;      // NVS 防抖：变化后 500ms 空闲才 commit（防写放大）
                            volume_dirty_us_ = now_us();
                        }
                        last_rx_us_ = now_us();
                        last_user_us_ = last_rx_us_;
                        out = state_json();
                    }
                }
            } else if (std::strcmp(type, "face_target") == 0) {
                // T3 (PROTOCOL): absolute target pose. Arriving here exits the
                // onboard face-follow path (VisionPid switches to target mode);
                // the 500 ms keep-alive is enforced inside VisionPid::tick.
                cJSON* id = cJSON_GetObjectItem(root, "id");
                if (!controller_.empty() && cid != controller_) {
                    out = error_json("E_NOT_CONTROLLER", id, nullptr);
                } else {
                    double yaw = 0, pitch = 0;
                    const char* code = validate_value(cJSON_GetObjectItem(root, "yaw"), yaw);
                    const char* axis = "yaw";
                    if (!code) {
                        code = validate_value(cJSON_GetObjectItem(root, "pitch"), pitch);
                        axis = "pitch";
                    }
                    if (!code && (yaw < kYawLo || yaw > kYawHi)) {
                        code = "E_OUT_OF_RANGE";
                        axis = "yaw";
                    }
                    if (!code && (pitch < kPitchLo || pitch > kPitchHi)) {
                        code = "E_OUT_OF_RANGE";
                        axis = "pitch";
                    }
                    if (code) {
                        out = error_json(code, id, axis);
                    } else if (motion_.teaching()) {
                        // PROTOCOL P4 hard rule 3: no takeover during teach.
                        out = error_json("E_BAD_STATE", id, nullptr);
                    } else {
                        const uint64_t now = now_us();
                        vision_.set_travel(rt_yaw_lo_, rt_yaw_hi_, rt_pitch_lo_, rt_pitch_hi_);
                        vision_.set_target((float)yaw, (float)pitch, now);
                        slew_dps_ = kSlewCmdDps;
                        last_rx_us_ = now;
                        last_user_us_ = now;   // W9b: 视觉目标互斥手动保持
                        manual_hold_ = false;  // 跟踪接管后回归待机生命感
                        if (mode_safe_) {
                            mode_safe_ = false;
                        }
                        out = state_json();
                    }
                }
            } else if (std::strcmp(type, "zero_cal") == 0) {
                // W7 (PROTOCOL): assembly zero calibration. The current physical
                // pose becomes logical (yaw 0°, pitch 45°) - "this is straight
                // ahead and level". mode:"factory" restores 460/620 instead.
                cJSON* id = cJSON_GetObjectItem(root, "id");
                if (!controller_.empty() && cid != controller_) {
                    out = error_json("E_NOT_CONTROLLER", id, nullptr);
                } else {
                    cJSON* mj = cJSON_GetObjectItem(root, "mode");
                    const bool factory = cJSON_IsString(mj) && mj->valuestring &&
                                         std::strcmp(mj->valuestring, "factory") == 0;
                    bool ok = false;
                    if (servos_) {
                        if (factory) {
                            servos_->factory_zero();
                            ok = true;
                        } else {
                            int yr = 0, pr = 0;
                            if (servos_->read_raw(yr, pr)) {
                                // raw now means yaw 0°; raw - 45deg-ticks means pitch 45°.
                                ok = servos_->calibrate_zero(yr, pr - ServoBus::deg_to_raw(0, 45.0f));
                            }
                        }
                    }
                    if (!ok) {
                        out = error_json("E_NOT_READY", id, nullptr);
                    } else {
                        // Re-anchor the logical pose under the new zeros.
                        float y2 = 0.0f, p2 = kIdlePitchDeg;
                        if (servos_->read_deg(y2, p2)) {
                            yaw_ = y2;
                            pitch_ = p2;
                        }
                        tyaw_ = yaw_;
                        tpitch_ = pitch_;
                        smooth_yaw_ = yaw_;
                        smooth_pitch_ = pitch_;
                        spr_yaw_.teleport(yaw_);    // N07: 重锚后弹簧对齐新零点
                        spr_pitch_.teleport(pitch_);
                        breath_y_ = yaw_;
                        breath_p_ = pitch_;
                        pend_yaw_ = yaw_;
                        pend_pitch_ = pitch_;
                        have_pending_ = false;
                        last_rx_us_ = now_us();
                        last_user_us_ = last_rx_us_;
                        cJSON* ack = cJSON_CreateObject();
                        cJSON_AddStringToObject(ack, "type", "zero_cal_ack");
                        if (id) cJSON_AddItemToObject(ack, "id", cJSON_Duplicate(id, 1));   // FW-8(c)
                        cJSON_AddStringToObject(ack, "state", factory ? "factory" : "saved");
                        cJSON_AddNumberToObject(ack, "yaw_zero", servos_->yaw_zero());
                        cJSON_AddNumberToObject(ack, "pitch_zero", servos_->pitch_zero());
                        out = dump(ack);
                    }
                }
            } else if (std::strcmp(type, "motion") == 0) {
                if (!controller_.empty() && cid != controller_) {
                    out = error_json("E_NOT_CONTROLLER", req_id, nullptr);
                } else {
                    cJSON* cc = cJSON_GetObjectItem(root, "cmd");
                    if (cJSON_IsString(cc)) {
                        const auto r = motion_.command(cc->valuestring, now_us());
                        if (r == MotionEngine::kOk) {
                            last_user_us_ = now_us();   // W9b: AI/手势动作 = 用户互动
                            manual_hold_ = false;       // 主动交互接管手动保持
                            // Defer: broadcast after mtx_ is released, else
                            // broadcast_json re-enters the non-recursive lock
                            // and the whole device freezes.
                            deferred_ev = event_json("motion", "mode", motion_mode());
                            out = state_json();
                        } else if (r == MotionEngine::kUnchanged) {
                            out = state_json();
                        } else if (r == MotionEngine::kBadState) {
                            out = error_json("E_BAD_STATE", req_id, nullptr);
                        } else {
                            out = error_json("E_UNKNOWN_TYPE", req_id, nullptr);
                        }
                    } else {
                        out = error_json("E_INVALID_TYPE", req_id, nullptr);
                    }
                }
            } else if (std::strcmp(type, "camera") == 0) {
                // One-shot still for the AI's need_vision path. The frame goes
                // out asynchronously as {"type":"frame"} on the TCP uplink;
                // this reply only acknowledges that the request was accepted.
                cJSON* cc = cJSON_GetObjectItem(root, "cmd");
                if (!cJSON_IsString(cc) || std::strcmp(cc->valuestring, "snap") != 0) {
                    out = error_json("E_INVALID_TYPE", req_id, nullptr);
                } else if (!camera_link_available()) {
                    out = error_json("E_NOT_READY", req_id, nullptr);
                } else if (!camera_link_request_snap()) {
                    out = error_json("E_NOT_READY", req_id, nullptr);
                } else {
                    cJSON* ack = cJSON_CreateObject();
                    cJSON_AddStringToObject(ack, "type", "camera_ack");
                    if (req_id) cJSON_AddItemToObject(ack, "id", cJSON_Duplicate(req_id, 1));
                    cJSON_AddStringToObject(ack, "state", "snap");
                    cJSON_AddBoolToObject(ack, "uplink", has_tcp_link());
                    out = dump(ack);
                }
            } else if (std::strcmp(type, "wifi_cfg") == 0) {
                // T1 (PROTOCOL): provision STA credentials over any link; no
                // controller check (provisioning happens before a controller
                // exists). Lengths are byte counts: strlen == UTF-8 bytes.
                // ssid 1..32, password 0 (open) or 8..64. The password goes
                // only to NVS - never into logs, state frames or echoes.
                last_rx_us_ = now_us();
                last_user_us_ = last_rx_us_;
                cJSON* sj = cJSON_GetObjectItem(root, "ssid");
                cJSON* pj = cJSON_GetObjectItem(root, "password");
                if (!cJSON_IsString(sj) || !sj->valuestring || (pj && !cJSON_IsString(pj))) {
                    out = error_json("E_INVALID_TYPE", req_id, nullptr);
                } else {
                    const char* ssid = sj->valuestring;
                    const char* pass = (pj && pj->valuestring) ? pj->valuestring : "";
                    const size_t slen = std::strlen(ssid);
                    const size_t plen = std::strlen(pass);
                    if (slen < 1 || slen > 32) {
                        out = error_json("E_OUT_OF_RANGE", req_id, "ssid");
                    } else if (plen != 0 && (plen < 8 || plen > 64)) {
                        out = error_json("E_OUT_OF_RANGE", req_id, "password");
                    } else if (transport_tcp_wifi_busy()) {
                        // A reconfiguration is already pending or switching.
                        out = error_json("E_BUSY", req_id, nullptr);
                    } else {
                        transport_tcp_wifi_configure(ssid, pass);
                        cJSON* ack = cJSON_CreateObject();
                        cJSON_AddStringToObject(ack, "type", "wifi_cfg_ack");
                        if (req_id) cJSON_AddItemToObject(ack, "id", cJSON_Duplicate(req_id, 1));   // FW-8(c)
                        cJSON_AddStringToObject(ack, "state", "saved");
                        out = dump(ack);
                    }
                }
            } else if (std::strcmp(type, "config") == 0) {
                last_rx_us_ = now_us();
                last_user_us_ = last_rx_us_;
                cJSON* nj = cJSON_GetObjectItem(root, "night");
                if (cJSON_IsBool(nj)) {
                    const bool n = cJSON_IsTrue(nj);
                    if (n != night_) {
                        night_ = n;
                        if (pmu_) {
                            backlight_pct_ = n ? kBacklightNight : kBacklightNormal;
                            pmu_->set_brightness(backlight_pct_);
                        }
                        if (n) {
                            // Deep night: quiet moonlight unless the user locked a pick.
                            if (!rgb_user_override_) {
                                rgb_preset_ = 5;
                                if (rgb_hook_) rgb_hook_(5);
                            }
                        } else if (!rgb_user_override_) {
                            rgb_preset_ = rgb_preset_for_emotion(emotion_.c_str());
                            if (rgb_hook_) rgb_hook_(rgb_preset_);
                        }
                        // FW-1：持锁期间不得直接发帧（TCP send 会阻塞控制环）。复用 on_line
                        // 既有的 deferred_ev 范式，锁释放后由 broadcast_json 统一发出。
                        deferred_ev = n ? "{\"type\":\"event\",\"name\":\"power\",\"state\":\"night_on\"}"
                                        : "{\"type\":\"event\",\"name\":\"power\",\"state\":\"night_off\"}";
                    }
                }
                cJSON* mj = cJSON_GetObjectItem(root, "mute");
                if (cJSON_IsBool(mj)) {
                    muted_ = cJSON_IsTrue(mj);
                }
                cJSON* ij = cJSON_GetObjectItem(root, "idle_motion");
                if (cJSON_IsBool(ij)) {
                    idle_motion_ = cJSON_IsTrue(ij);
                    if (!idle_motion_) {
                        next_idle_look_us_ = UINT64_MAX;
                    }
                }
                cJSON* rj = cJSON_GetObjectItem(root, "torque_relax");
                if (cJSON_IsBool(rj)) {
                    relax_enabled_ = cJSON_IsTrue(rj);
                }
                out = state_json();
            } else {
                out = error_json("E_UNKNOWN_TYPE", req_id, nullptr);
            }
            cJSON_Delete(root);
        }
    }
    if (send && !out.empty()) {
        send(out);
    }
    if (!deferred_ev.empty()) {
        broadcast_json(deferred_ev);
    }
}

void ControlEngine::refresh_power()
{
    if (!pmu_) {
        return;
    }
    bool ext = false, chg = false, dis = false;
    if (pmu_->read_power(ext, chg, dis)) {
        charging_ = chg;
    }
    int level = -1;
    if (pmu_->read_battery(level)) {
        battery_ = level;
    }
}

void ControlEngine::do_shutdown()
{
    // 断电前的最后收尾：先松舵机（断电瞬间不会被自重拽着顶着限位），
    // 再灭背光——让「确实关了」和「画面卡住」一眼能分清。
    if (servos_) {
        servos_->enable_torque(false);
    }
    if (pmu_) {
        pmu_->set_brightness(0);
    }
    vTaskDelay(pdMS_TO_TICKS(120));
    if (pmu_) {
        pmu_->power_off();
    }
    // 还能往下跑说明 PMIC 没真的切断（例如 VBUS 并存把它拉回来了）。
    ESP_LOGE(TAG, "shutdown: PMIC did not cut power, still running");
}

void ControlEngine::tick()
{
    // FW-1：电池事件必须在锁外发（TCP send 会阻塞控制环），所以用 unique_lock 临时放锁。
    std::unique_lock<std::mutex> lk(mtx_);
    uint64_t now = now_us();

    // 软件关机：回执早已出链路，这里才真断。
    if (shutdown_at_us_ && now >= shutdown_at_us_) {
        shutdown_at_us_ = 0;
        do_shutdown();
    }
    // 卸力后重新上力：先按实际位置对齐，避免手掰过之后舵机猛跳回旧目标。
    auto reassert_torque = [this]() {
        if (!servos_ || !torque_relaxed_) {
            return;
        }
        float ay = smooth_yaw_, ap = smooth_pitch_;
        if (servos_->read_deg(ay, ap)) {
            smooth_yaw_ = ay;
            smooth_pitch_ = ap;
            spr_yaw_.teleport(ay);
            spr_pitch_.teleport(ap);
        }
        servos_->enable_torque(true);
        torque_relaxed_ = false;
        last_wr_raw_yaw_ = -1;   // 强制下一拍写一次
        last_wr_raw_pitch_ = -1;
    };

    // Diagnostic: realised control-loop rate (exposed as state.tick_hz).
    tick_cnt_++;
    if (now - last_hz_us_ >= 1000000) {
        tick_hz_ = tick_cnt_;
        tick_max_us_ = tick_max_win_us_;
        tick_max_win_us_ = 0;
        tick_cnt_ = 0;
        last_hz_us_ = now;
    }

    // One-shot bus diagnostic at ~3 s uptime: log which servo IDs answer.
    // Runs after the log reroute to USB-Serial-JTAG, so it is visible on COM3.
    // Phase 2 re-scans at ~6 s after re-asserting the servo power rail, in
    // case the rail enable raced the expander at boot.
    if (bus_scan_state_ == 0 && servos_ && now >= 3000000) {
        bus_scan_state_ = 1;
        int ids[16] = {0};
        const int n = servos_->scan_responders(ids, 16);
        if (n == 0) {
            ESP_LOGW(TAG, "servo bus scan: NO responders; re-asserting power rail and re-scanning");
            if (servo_power_hook_) {
                servo_power_hook_();
            }
        } else {
            servo_scan_ = n;
            ESP_LOGW(TAG, "servo bus scan: %d responder(s): id %d %d %d %d", n,
                     ids[0], n > 1 ? ids[1] : -1, n > 2 ? ids[2] : -1, n > 3 ? ids[3] : -1);
        }
    } else if (bus_scan_state_ == 1 && servos_ && now >= 6000000) {
        bus_scan_state_ = 2;
        int ids[16] = {0};
        const int n = servos_->scan_responders(ids, 16);
        if (n > 0) {
            servo_scan_ = n;
            ESP_LOGW(TAG, "servo bus rescan: %d responder(s): id %d %d %d %d", n,
                     ids[0], n > 1 ? ids[1] : -1, n > 2 ? ids[2] : -1, n > 3 ? ids[3] : -1);
        } else {
            // Last resort: maybe a servo's baud was reprogrammed (e.g. by a
            // different firmware). Sweep common rates and adopt the one that
            // answers so the unit recovers without a PC.
            int baud = 0;
            const int m = servos_->sweep_baud_responders(ids, 16, &baud);
            servo_scan_ = m;
            if (m > 0) {
                ESP_LOGW(TAG, "servo bus FOUND at %d baud: %d responder(s) id %d %d - bus switched",
                         baud, m, ids[0], m > 1 ? ids[1] : -1);
            } else {
                ESP_LOGW(TAG, "servo bus dead at all bauds (wiring/power/servos) - manual inspection needed");
            }
        }
    }

    if (now - last_power_us_ >= kPowerRefreshUs) {
        last_power_us_ = now;
        refresh_power();
    }

    // T3: 音量 NVS 防抖落盘——停止变化 500ms 才 commit。
    if (volume_dirty_ && now - volume_dirty_us_ >= 500000) {
        volume_dirty_ = false;
        nvs_save_volume(volume_);
    }

    // Feedback poll interval adapts to bus liveness: 50 ms while healthy,
    // 1 s after a long dead stretch — a dead bus must not drag the whole
    // control loop down to its read-timeout pace (tick_hz collapses).
    const uint64_t fb_interval = (fb_fail_streak_ > 100) ? 1000000 : kFbIntervalUs;
    if (servos_ && now - last_fb_us_ >= fb_interval) {
        last_fb_us_ = now;
        float y = 0, p = 0;
        if (servos_->read_deg(y, p)) {
            yaw_ = y;
            pitch_ = p;
            fb_fail_streak_ = 0;
            fb_ok_cnt_++;
        } else {
            fb_fail_cnt_++;
            // 1Hz 降频档不是终态：连续失败到 kFbProbeStreak 就清零重来，按 50ms 重新探测。
            // 否则一次失活会把自己永久锁死在 1Hz 失败态，读回永远起不来。
            fb_fail_streak_ = (fb_fail_streak_ >= kFbProbeStreak) ? 0 : fb_fail_streak_ + 1;
        }
    }
    rt_pose_yaw_.store(yaw_, std::memory_order_relaxed);
    rt_pose_pitch_.store(pitch_, std::memory_order_relaxed);

    // P4: motion/vision targets are regenerated each tick (100 Hz) and enter
    // through the SAME submit point below (soft limits + stall shrink intact).
    // TEACH sampling returns false (no drive), so breathing/power stay in charge.
    // W9: 摸头期间视觉跟踪让位（face 开关保持，松手自动恢复）。
    {
        float ay = auto_yaw_, ap = auto_pitch_;
        bool drive = false;
        bool vision_drive = false;
        if (!mode_safe_ && !petting_) {
            if (motion_.target(now, ay, ap)) {
                drive = true;
                // face_target 让位给回放，但目标保持活跃：回放结束/stop 后生效。
                vision_.keep_target(now);
            } else if (vision_.enabled() && vision_.tick(now, yaw_, pitch_, ay, ap)) {
                drive = true;
                vision_drive = true;
            }
        }
        if (drive) {
            auto_active_ = true;
            auto_yaw_ = ay;
            auto_pitch_ = ap;
            // FW-2：驱动源必须显式定速度档，否则沿用上一段动作的残值（idle 40 / cmd 240 /
            // wobble 90 都会漏过来），手势回放与视觉跟踪会被上一段速度带偏。
            slew_dps_ = vision_drive ? kSlewLookDps
                                     : (motion_.mode() == MotionEngine::Mode::GESTURE ? kSlewCmdDps
                                                                                      : kSlewPetDps);
            pend_yaw_ = ay;
            pend_pitch_ = ap;
            have_pending_ = true;
        } else {
            auto_active_ = false;
        }
    }

    // ---- W9 自动行为段（PROTOCOL §W9）：全部经同一 pend submit 点，手动 cmd 后
    // 800ms 内静默。优先级：触摸蹭手 ＞ 晃后动作 ＞ 待机张望（motion/vision 驱动
    // 期间本段整体让位）。----
    const bool manual_quiet = now - last_cmd_us_ > kManualQuietUs;
    const bool auto_free = !mode_safe_ && !auto_active_ && manual_quiet;

    // HeadPet：抚摸中大幅蹭手（2026-12-09 老板：比原厂更强烈、立刻有感）。
    // Press 沿先出一记 12~18° 快速小抬 + ±12° 迎手轻晃（130°/s），手心立刻有反应；
    // 随后在「大抬 +18~25°」「撒娇甩头 ±32°」「开心连晃两下」间 1.2~1.8s 切换。
    // 摸头绕过 safe/manual/auto 门禁：除示教外任何状态都必有身体反应。
    if (petting_ && !motion_.teaching() && now >= pet_next_wiggle_us_) {
        const float r = (float)(esp_random() % 1000) / 1000.0f;
        const float j1 = (float)(esp_random() % 1000) / 1000.0f;   // 0..1
        const float j2 = (float)(esp_random() % 1000) / 1000.0f;
        const float j3 = (float)(esp_random() % 1000) / 1000.0f;
        const float side = (j3 < 0.5f) ? -1.0f : 1.0f;
        float wy = pet_prev_yaw_, wp = pet_prev_pitch_;
        const bool first_tap = pet_impulse_pending_;   // 首拍用 130°/s，后续按契约 rub 110°/s
        if (pet_impulse_pending_) {   // 0ms 第一反应：快速小抬 + 迎手轻晃
            pet_impulse_pending_ = false;
            wp += kPetImpulseLiftMin + (kPetImpulseLiftMax - kPetImpulseLiftMin) * j1;
            wy += kPetImpulseYawAmp * side;
            pet_next_wiggle_us_ = now + kPetWiggleMinUs + (esp_random() % kPetWiggleVarUs);
        } else if (r < 0.45f) {        // A 大抬：抬头蹭掌心 + 左右摆
            wp += kPetLiftMin + (kPetLiftMax - kPetLiftMin) * j1;
            wy += kPetSwayAmp * (0.6f + 0.4f * j2) * side;
            pet_next_wiggle_us_ = now + kPetWiggleMinUs + (esp_random() % kPetWiggleVarUs);
        } else if (r < 0.75f) {        // B 撒娇甩头：偏航大幅，俯仰几乎不动
            wp += 4.0f * j1;
            wy += kPetTiltAmp * (0.7f + 0.3f * j2) * side;
            pet_next_wiggle_us_ = now + kPetWiggleMinUs + (esp_random() % kPetWiggleVarUs);
        } else {                       // C 开心连晃两下：第一拍 + 240ms 后反向第二拍
            wp += kPetLiftMin + (kPetLiftMax - kPetLiftMin) * j1;
            wy += kPetSwayAmp * side;
            pet_bob_phase_ = 2;
            pet_bob_next_us_ = now + kPetBobStepUs;
            pet_next_wiggle_us_ = now + kPetWiggleMinUs + (esp_random() % kPetWiggleVarUs);
        }
        // 夹到当前运行时俯仰上限之内（上限含堵转收窄与协议值，这里只留 2° 余量）；
        // 下限保护：堵转把 hi 压得比基线还低时不许把目标反推到 lo 以下。
        const float pHi = rt_pitch_hi_ - kPetHeadroom;
        const float pLo = rt_pitch_lo_ + 1.0f;
        if (wp > pHi) wp = pHi;
        if (wp < pLo) wp = pLo;
        slew_dps_ = first_tap ? kSlewRubTapDps : kSlewRubDps;
        pend_yaw_ = wy;
        pend_pitch_ = wp;
        have_pending_ = true;
    }
    // C 档第二拍：240ms 后反向小摆，保持小抬，130°/s 的痛快节奏。
    if (petting_ && pet_bob_phase_ > 0 && now >= pet_bob_next_us_) {
        const float side = (pet_bob_phase_ & 1u) ? -1.0f : 1.0f;
        pet_bob_phase_--;
        float wp = pet_prev_pitch_ + kPetImpulseLiftMin;
        const float pHi = rt_pitch_hi_ - kPetHeadroom;
        const float pLo = rt_pitch_lo_ + 1.0f;
        if (wp > pHi) wp = pHi;
        if (wp < pLo) wp = pLo;
        slew_dps_ = kSlewRubDps;
        pend_yaw_ = pet_prev_yaw_ + kPetSwayAmp * 0.8f * side;
        pend_pitch_ = wp;
        have_pending_ = true;
        if (pet_bob_phase_ > 0) pet_bob_next_us_ = now + kPetBobStepUs;
    }
    // HeadPet 恢复：Release 2.5s 后平滑回抚摸前位姿（温柔慢速）。
    // 不再受 auto_free 门禁：只有真正有动作在跑或示教时才让位，避免回位被永久饿死。
    if (pet_restore_us_ != UINT64_MAX && !petting_ && now >= pet_restore_us_) {
        if (!auto_active_ && !motion_.teaching()) {
            pet_restore_us_ = UINT64_MAX;
            // 松手回位：回抚摸前实测角度，但若摸头前头被摆得比待机还低，
            // 则回到待机俯仰（kIdlePitchDeg）——老板要的是「摸完恢复成正常形态」。
            const float back = pet_prev_pitch_ < kIdlePitchDeg ? kIdlePitchDeg : pet_prev_pitch_;
            slew_dps_ = kSlewRubDps;
            pend_yaw_ = pet_prev_yaw_;
            pend_pitch_ = back;
            pet_prev_pitch_ = back;
            have_pending_ = true;
        }
        // 自动动作占用/示教未结束时不再把 pet_restore_us_ 直接清成 UINT64_MAX：
        // 那样这次回位就被永久丢弃、不重试，摸头松手后头会一直停在蹭手抬高的位置。
        // 保留截止时间，等下一个 tick 条件满足再回位。
    }
    // 摸头表情两段：先 love（爱心眼），持续 1.5s 后转 shy（害羞腮红），灯效随表情走。
    if (petting_ && emotion_ == "love" && now - pet_love_us_ > 1500000ULL) {
        emotion_ = "shy";
        emotion_transient_ = false;
        if (!rgb_user_override_) {
            rgb_preset_ = night_ ? 5 : rgb_preset_for_emotion("shy");
            if (rgb_hook_) rgb_hook_(rgb_preset_);
        }
    }
    // 松手余韵：2.5s 内保持 shy/love（连同暖色灯效），到点才温柔归位；
    // 期间若已收到新的情绪指令（emotion_ 不再是 love/shy），只清标志不抢老板的表情。
    if (!petting_ && pet_afterglow_active_ && now >= pet_afterglow_until_us_) {
        pet_afterglow_active_ = false;
        if (emotion_ == "love" || emotion_ == "shy") {
            emotion_ = pet_prev_transient_ ? "neutral" : pet_prev_emotion_;
            emotion_transient_ = pet_prev_transient_;
            if (!rgb_user_override_) {
                rgb_preset_ = night_ ? 5 : rgb_preset_for_emotion(emotion_.c_str());
                if (rgb_hook_) rgb_hook_(rgb_preset_);
            }
        }
    }

    // IMU 晃后：1.5s 衰减正弦摇摆；停稳（摇摆窗结束）后缓速扶正回正。
    if (now < shake_wobble_until_us_) {
        if (auto_free && !petting_) {
            const float left = (float)(shake_wobble_until_us_ - now) / 1500000.0f;
            const float ph = (float)now / 1e6f;
            slew_dps_ = kSlewWobbleDps;
            pend_yaw_ = 18.0f * left * std::sin(ph * 9.0f);
            pend_pitch_ = kIdlePitchDeg + 6.0f * left * std::sin(ph * 7.0f);
            have_pending_ = true;
        }
    } else if (shake_recover_pending_) {
        shake_recover_pending_ = false;
        if (auto_free && !petting_) {
            slew_dps_ = kSlewReturnDps;
            pend_yaw_ = 0.0f;
            pend_pitch_ = kIdlePitchDeg;
            have_pending_ = true;
        }
    }

    // IdleMotion 待机张望（老板 2026-12-08：闲时不要动，摆在桌上一直转很吵）：默认关闭，
    // config 帧 idle_motion=true 才开。开启后也是安静版：15~30s 一次、只做 ±8~18° 的小幅
    // 微望、25°/s；原来的 ±30~70° 环视和 120°/s 快瞥不再使用。
    const bool idle_blocked = mode_safe_ || auto_active_ || petting_ ||
                              night_ || manual_hold_ || !idle_motion_ ||
                              now < shake_wobble_until_us_ ||
                              now - last_user_us_ <= kIdleQuietUs;
    if (idle_blocked) {
        next_idle_look_us_ = UINT64_MAX;
    } else if (next_idle_look_us_ == UINT64_MAX) {
        next_idle_look_us_ = now + kIdleLookMinUs + (esp_random() % kIdleLookVarUs);
    }
    if (next_idle_look_us_ != UINT64_MAX && now >= next_idle_look_us_ && auto_free) {
        last_idle_look_us_ = now;
        const float r = (float)(esp_random() % 1000) / 1000.0f;
        const float j1 = (float)(esp_random() % 1000) / 1000.0f;   // 0..1
        const float j2 = (float)(esp_random() % 1000) / 1000.0f;
        const float amp = low_batt_ ? 0.6f : 1.0f;                 // N08 蔫态幅度×0.6（SDD-01 §M2）
        float wy = 0.0f;
        float wp = kIdlePitchDeg;
        const float spd = kSlewReturnDps;                          // 待机统一 25°/s
        if (r < 0.85f) {          // 微望：锚定正前方 ±8~18°、上下 ±3°，不基于当前位（防漂移）
            wy = (8.0f + 10.0f * j1) * (j2 < 0.5f ? -1.0f : 1.0f) * amp;
            wp = kIdlePitchDeg + 6.0f * (j2 - 0.5f) * amp;
        }                         // 其余 15%：回正前方（0/45）
        slew_dps_ = low_batt_ ? spd * 0.5f : spd;   // N08 蔫态速度×0.5（SDD-01 §M2）
        pend_yaw_ = wy;
        pend_pitch_ = wp;
        have_pending_ = true;
        next_idle_look_us_ = now + kIdleLookMinUs + (esp_random() % kIdleLookVarUs);
    }

    // N07 spring submit: every 20 ms the springs ease toward the latest target
    // (critically damped, per-source speed class via vmax), and the SCS time
    // parameter interpolates between steps. Stall protection teleports (snap).
    if (now - last_apply_us_ >= kApplyIntervalUs) {
        last_apply_us_ = now;
        if (have_pending_) {
            float loY = rt_yaw_lo_, hiY = rt_yaw_hi_, loP = rt_pitch_lo_, hiP = rt_pitch_hi_;
            if (low_batt_) {
                // <15% battery: restrict large servo travel.
                if (loY < -40.0f) loY = -40.0f;
                if (hiY > 40.0f) hiY = 40.0f;
                if (loP < 25.0f) loP = 25.0f;
                if (hiP > 68.0f) hiP = 68.0f;
            }
            tyaw_ = clampf(pend_yaw_, loY, hiY);
            tpitch_ = clampf(pend_pitch_, loP, hiP);
            breath_y_ = tyaw_;
            breath_p_ = tpitch_;
            last_target_us_ = now;
            have_pending_ = false;
        }
        if (motion_.teaching()) {
            torque_relaxed_ = true;   // 示教期间固件本来就卸力，别和它抢
        }
        if (servos_ && !motion_.teaching()) {
            // N07 弹簧内核：临界阻尼（起步柔/落点缓冲、无过冲）；vmax 封顶保留
            // 速度分级。N08 蔫态速度×0.5、夜间禁快档（≤90°/s）（SDD-01 §M2）。
            float eff_dps = low_batt_ ? slew_dps_ * 0.5f : slew_dps_;
            if (night_ && eff_dps > kSlewWobbleDps) {
                eff_dps = kSlewWobbleDps;
            }
            spr_yaw_.configure(eff_dps);
            spr_pitch_.configure(eff_dps);
            const float dt = static_cast<float>(kApplyIntervalUs) / 1e6f;
            smooth_yaw_ = spr_yaw_.update(dt, tyaw_);
            smooth_pitch_ = spr_pitch_.update(dt, tpitch_);
            // Sparse writes: the SCS bus is half-duplex and shared with the
            // feedback reads; a 50 Hz constant write storm starves the reads.
            // 只认整格 raw：舵机物理分辨率 0.3125°/格。原来是 0.05° 浮点判据，把同一格
            // 拆成 ~6 次「同目标 + 新 Time」重发，每次都重启舵机内部的到位规划。
            // 静止卸力（老板 2026-12-08）：目标与输出都稳定 kRelaxAfterUs 之后断力矩，线圈
            // 不再啸叫、头也能手掰；新目标一到立刻上力，并先按实际位置对齐再走。卸力期间
            // 不写总线，保活重发随之暂停（上力后照旧 1s 一次）。
            if (torque_relaxed_ && (!relax_enabled_ || now - last_target_us_ < kRelaxAfterUs)) {
                reassert_torque();
            }
            const int raw_yaw = ServoBus::deg_to_raw(servos_->yaw_zero(), smooth_yaw_);
            const int raw_pitch = ServoBus::deg_to_raw(servos_->pitch_zero(), smooth_pitch_);
            // ★ 2026-12-09 真机根治：这里必须用「整格 raw」判变化，不能用平滑输出判。
            // 弹簧是渐近收敛的，smooth_pitch_ 尾段每拍只走 0.01~0.02°，永远到不了目标格；
            // 若拿 0.05° 浮点差当判据，一旦它比半个格还小，raw 就永远停在目标前一格，
            // 而写入条件同时变成「没有移动也没有 keep」→ 一发都不再写，
            // 舵机就永远差一格、报堵转、把行程闩死。真机表现：pitch 目标 10° 却死停 54.4°。
            // 现在条件就是 raw 变了或到了 1s 保活，差一格也会被补上。
            const bool moved = raw_yaw != last_wr_raw_yaw_ || raw_pitch != last_wr_raw_pitch_;
            const bool keep = !torque_relaxed_ && now - last_wr_us_ >= kKeepAliveUs;
            wr_att_++;
            if (moved) {
                last_move_us_ = now;
            }
            if (torque_relaxed_) {
                wr_skip_++;
            } else if (moved || keep) {
                if (keep && !moved) {
                    wr_keep_++;
                }
                last_wr_raw_yaw_ = raw_yaw;
                last_wr_raw_pitch_ = raw_pitch;
                last_wr_yaw_ = smooth_yaw_;
                last_wr_pitch_ = smooth_pitch_;
                last_wr_us_ = now;
                const uint16_t spd_raw = ServoBus::speed_from_dps(eff_dps);
                servos_->set_targets_deg(smooth_yaw_, smooth_pitch_, kGlideMs, spd_raw);
            } else {
                wr_skip_++;
            }
            // 静止卸力（config.torque_relax=true 才启用，出厂 false）：目标稳到 kRelaxAfterUs
            // 就断两轴力矩。俯仰轴一断力头部会被自重拽下来，2026-12-09 因此把缺省关掉了。
            // 这里再按蹲底保护补一条：已经停在物理最下端附近还卸力，头会被重力一点点往下
            // 推、贴住机械底线蹭，所以触底时不卸。阈值只判「是不是在最下端」这种稳定的
            // 非正常态，不参与正常运行，不改任何未定案的行程参数。
            const bool at_bottom = servos_ &&
                smooth_pitch_ <= ServoBus::raw_to_deg(servos_->pitch_zero(), ServoBus::kPitchRawSafeLo) + 1.0f;
            if (relax_enabled_ && !torque_relaxed_ && !mode_safe_ && !moved && !at_bottom &&
                now - last_move_us_ >= kRelaxAfterUs && now - last_target_us_ >= kRelaxAfterUs) {
                servos_->enable_torque(false);
                torque_relaxed_ = true;
                relax_cnt_++;
            }
        }
    }

    if (!links_.empty() && !mode_safe_ && now - last_rx_us_ > kHeartbeatTimeoutUs) {
        mode_safe_ = true;
        // 2026-12-09 真机：进 safe 时若正被堵转收窄卡住（pitch_lo 已被抬到 54°），
        // 目标被写成「当前位」，收窄限位就永远把它钉在那儿，5s 后的行程复原也救不回来
        // ——因为复原只改限位，目标还停在 54°。safe 的本意是「保持现状」，
        // 所以这里必须连限位一起放开，否则一次误判会让头永久僵在半空。
        rt_yaw_lo_ = kYawLo + kMargin;
        rt_yaw_hi_ = kYawHi - kMargin;
        rt_pitch_lo_ = kPitchLo + kMargin;
        rt_pitch_hi_ = kPitchHi - kMargin;
        rt_shrunk_ = false;
        tyaw_ = yaw_;
        tpitch_ = pitch_;
        breath_y_ = yaw_;
        breath_p_ = pitch_;
        have_pending_ = false;
        reassert_torque();   // safe 语义是保持姿态：卸着力就不算保持
        ESP_LOGW(TAG, "heartbeat timeout -> safe (hold yaw=%.1f pitch=%.1f)", yaw_, pitch_);
    }

    // A stall latch is temporary: after a clear window restore full travel so a
    // single false positive does not permanently shrink the usable range.
    if (rt_shrunk_ && now - last_stall_hit_us_ > kStallRestoreUs) {
        rt_yaw_lo_ = kYawLo + kMargin;
        rt_yaw_hi_ = kYawHi - kMargin;
        rt_pitch_lo_ = kPitchLo + kMargin;
        rt_pitch_hi_ = kPitchHi - kMargin;
        rt_shrunk_ = false;
        ESP_LOGI(TAG, "stall limits restored");
    }

    // 头部微呼吸已移除（2026-12-07，老板实测「舵机太响、跟原厂不一样」）：
    // 官方的 breath 只驱动表情屏、不驱动舵机；我们的头部微呼吸（yaw ±1.2°/pitch ±0.8°，
    // 空闲 4s 后启动）让头永远静不下来，叠加 0.05° 写判据后空闲期仍有 ~25 次/秒写总线。
    // 生命感改由 4~8s 的待机张望 + 表情屏动画承担，头在两次张望之间真正静止。

    // Low battery guard (<15%): restrict large servo travel + notify once.
    // W9: 低电期间表情 sad 持续（蔫态可见），电量恢复后回 neutral。
    if (battery_ >= 0) {
        const bool low = battery_ < 15;
        if (low && !low_batt_) {
            low_batt_ = true;
            static const char kEv[] = "{\"type\":\"event\",\"name\":\"power\",\"state\":\"battery_low\"}";
            // FW-1：持锁期间禁止任何链路 I/O。锁内快照发送端，放锁后再发，再重新加锁。
            std::vector<std::function<void(const std::string&)>> sinks;
            sinks.reserve(links_.size());
            for (auto& kv : links_) {
                sinks.push_back(kv.second.send);
            }
            lk.unlock();
            for (auto& s : sinks) {
                if (s) s(kEv);
            }
            lk.lock();
        } else if (!low && low_batt_) {
            low_batt_ = false;
        }
        if (low_batt_ && !emotion_transient_ && emotion_ != "sad" && emotion_ != "sleepy") {
            emotion_ = "sad";
            if (!rgb_user_override_) {
                rgb_preset_ = night_ ? 5 : 4;
                if (rgb_hook_) rgb_hook_(rgb_preset_);
            }
        } else if (!low_batt_ && !emotion_transient_ && emotion_ == "sad") {
            emotion_ = "neutral";
            if (!rgb_user_override_) {
                rgb_preset_ = night_ ? 5 : 1;
                if (rgb_hook_) rgb_hook_(rgb_preset_);
            }
        }
    }

    // Emotion life-cycle: a transient expression fades back to neutral after a
    // hold that depends on the trigger (tap 1.4 s, stroke 2.2 s, shake 3.0 s,
    // emotion frame 4.5 s by default or its hold_ms). RGB follows unless the
    // user picked a preset by hand. No idle drift to sleepy: the pet never
    // falls asleep on its own (2026-12-07 老板裁决：不要睡眠功能).
    if (emotion_transient_ && now > emotion_until_us_) {
        emotion_ = "neutral";
        emotion_transient_ = false;
        if (!rgb_user_override_) {
            rgb_preset_ = night_ ? 5 : 1;
            if (rgb_hook_) rgb_hook_(rgb_preset_);
        }
    }

    // P3: 摸头状态兜底——Release 事件丢失时 12s 自动解除（腮红/爱心不会常挂）；
    // 走 Release 同款余韵语义：先留 2.5s 表情余韵，再回位，不瞬间冷漠切回 neutral。
    if (petting_ && now - petting_since_us_ > 12000000ULL) {
        petting_ = false;
        pet_impulse_pending_ = false;
        pet_bob_phase_ = 0;
        pet_afterglow_active_ = true;
        pet_afterglow_until_us_ = now + kPetAfterglowUs;
        pet_restore_us_ = now + kPetRestoreDelayUs;
    }

    if (servos_ && fb_fail_streak_ <= 100 && now - last_stall_us_ >= kStallIntervalUs) {
        last_stall_us_ = now;
        const int zeros[2] = {servos_->yaw_zero(), servos_->pitch_zero()};
        const float targets[2] = {tyaw_, tpitch_};
        for (int i = 0; i < 2; ++i) {
            int pos = 0, cur = 0, load = 0;
            if (!servos_->read_feedback(i + 1, pos, cur, load)) {
                stall_cnt_[i] = 0;
                continue;
            }
            if (now - last_stall_hit_us_ < kStallCooldownUs) {
                // 冷却窗内不再收窄：连续指令会反复触发同一处堵转，把行程压成一条缝，
                // 表现就是「角度没用上、头永远停在同一个角度」（2026-12-07 真机定位）。
                stall_cnt_[i] = 0;
                last_pos_[i] = pos;
                continue;
            }
            const int tgt_raw = ServoBus::deg_to_raw(zeros[i], targets[i]);
            const int delta = tgt_raw - pos;
            const int prev = last_pos_[i];
            if (prev >= 0) {
                const int moved = pos > prev ? pos - prev : prev - pos;
                const int a_cur = cur < 0 ? -cur : cur;
                const int a_load = load < 0 ? -load : load;
                if (delta > 8 || delta < -8) {
                    // 2026-12-09 真机：单轴压着机械边界换向时，负载和顶死一模一样
                    // （反馈位置不动、load 报 -700 左右），被当成堵转把行程闩死在
                    // 54~63°，此后待机 8° 永远发不出去。换向（delta 与上一步反向）一律
                    // 不算堵转：顶死只会持续往同一个方向推，不会自己往回走。
                    const int prev_delta = last_delta_[i];
                    const bool reversing = prev_delta != 0 && ((delta > 0) != (prev_delta > 0));
                    if (moved <= 1 && !reversing && (a_cur > 350 || a_load > 650)) {
                        stall_cnt_[i]++;
                    } else if (moved > 1 || reversing) {
                        stall_cnt_[i] = 0;
                    }
                }
                last_delta_[i] = delta;
            }
            last_pos_[i] = pos;
            if (stall_cnt_[i] >= 3) {
                const float curdeg = ServoBus::raw_to_deg(zeros[i], pos);
                // Narrow the limit on the side we were pushing toward, chosen
                // by the direction of travel (delta), not the sign of the
                // angle. Using the angle sign would let a negative-angle yaw
                // keep driving further into the obstacle.
                if (i == 0) {
                    tyaw_ = curdeg;
                    breath_y_ = curdeg;   // 基准目标同步：呼吸不得把头推回障碍方向
                    if (delta > 0) {
                        rt_yaw_hi_ = curdeg < rt_yaw_hi_ ? curdeg : rt_yaw_hi_;
                    } else {
                        rt_yaw_lo_ = curdeg > rt_yaw_lo_ ? curdeg : rt_yaw_lo_;
                    }
                    if (rt_yaw_hi_ < rt_yaw_lo_ + kMinBandDeg) {
                        rt_yaw_hi_ = rt_yaw_lo_ + kMinBandDeg;   // 上下限交叉会让 clampf 把指令钉死在一侧
                    }
                } else {
                    tpitch_ = curdeg;
                    breath_p_ = curdeg;    // 基准目标同步
                    if (delta > 0) {
                        rt_pitch_hi_ = curdeg < rt_pitch_hi_ ? curdeg : rt_pitch_hi_;
                    } else {
                        rt_pitch_lo_ = curdeg > rt_pitch_lo_ ? curdeg : rt_pitch_lo_;
                    }
                    if (rt_pitch_hi_ < rt_pitch_lo_ + kMinBandDeg) {
                        rt_pitch_hi_ = rt_pitch_lo_ + kMinBandDeg;   // 同上：禁止俯仰行程交叉
                    }
                }
                have_pending_ = false;
                stall_cnt_[i] = 0;
                rt_shrunk_ = true;
                last_stall_hit_us_ = now;
                ESP_LOGW(TAG, "stall on servo %d at raw=%d, hold", i + 1, pos);
                // Emergency stop bypasses the spring glide (PROTOCOL §硬性 0.1).
                smooth_yaw_ = tyaw_;
                smooth_pitch_ = tpitch_;
                spr_yaw_.teleport(tyaw_);
                spr_pitch_.teleport(tpitch_);
                servos_->set_targets_deg(tyaw_, tpitch_, 0);
                last_wr_yaw_ = tyaw_;
                last_wr_pitch_ = tpitch_;
                // 急停已直写（time_ms=0），同步整格基准，免得下一拍误判「变了」再写一次。
                last_wr_raw_yaw_ = ServoBus::deg_to_raw(servos_->yaw_zero(), tyaw_);
                last_wr_raw_pitch_ = ServoBus::deg_to_raw(servos_->pitch_zero(), tpitch_);
                last_wr_us_ = now;
            }
        }
    }

    // Diagnostic: worst-case tick body duration within the 1 s window.
    const uint32_t body_us = (uint32_t)(now_us() - now);
    if (body_us > tick_max_win_us_) {
        tick_max_win_us_ = body_us;
    }
}

void ControlEngine::push_states()
{
    std::string msg;
    std::vector<std::function<void(const std::string&)>> sinks;
    {
        std::lock_guard<std::mutex> lk(mtx_);
        if (links_.empty()) {
            return;
        }
        msg = state_json();
        for (auto& kv : links_) {
            sinks.push_back(kv.second.send);
        }
    }
    for (auto& s : sinks) {
        if (s) {
            s(msg);
        }
    }
}

int ControlEngine::battery()
{
    std::lock_guard<std::mutex> lk(mtx_);
    return battery_;
}
bool ControlEngine::charging()
{
    std::lock_guard<std::mutex> lk(mtx_);
    return charging_;
}
bool ControlEngine::has_controller()
{
    std::lock_guard<std::mutex> lk(mtx_);
    return !controller_.empty();
}
bool ControlEngine::has_tcp_link()
{
    std::lock_guard<std::mutex> lk(mtx_);
    return links_.find("tcp") != links_.end();
}
std::string ControlEngine::controller()
{
    std::lock_guard<std::mutex> lk(mtx_);
    return controller_;
}
float ControlEngine::yaw()
{
    std::lock_guard<std::mutex> lk(mtx_);
    return yaw_;
}
float ControlEngine::pitch()
{
    std::lock_guard<std::mutex> lk(mtx_);
    return pitch_;
}

std::string ControlEngine::emotion()
{
    std::lock_guard<std::mutex> lk(mtx_);
    return emotion_;
}

bool ControlEngine::petting()
{
    std::lock_guard<std::mutex> lk(mtx_);
    return petting_;
}

bool ControlEngine::face_pose_active()
{
    std::lock_guard<std::mutex> lk(mtx_);
    return face_pose_active_;
}

void ControlEngine::face_pose(float out[7])
{
    std::lock_guard<std::mutex> lk(mtx_);
    for (int i = 0; i < 7; ++i) {
        out[i] = face_pose_[i];
    }
}

float ControlEngine::gaze_x()
{
    std::lock_guard<std::mutex> lk(mtx_);
    // 真机校准点：若屏幕眼神与头部转向相反，翻转此处符号。
    const float g = smooth_yaw_ / 60.0f;
    return g < -1.0f ? -1.0f : (g > 1.0f ? 1.0f : g);
}

float ControlEngine::gaze_y()
{
    std::lock_guard<std::mutex> lk(mtx_);
    // pitch 45 为平视，越大越抬头 -> 屏幕上眼神上移为负。
    // 注：45 在这里是**平视基准**，不是待机姿态，跟 kIdlePitchDeg 是两回事，别合并。
    constexpr float kLevelPitchDeg = 45.0f;
    const float g = (kLevelPitchDeg - smooth_pitch_) / 42.0f;
    return g < -1.0f ? -1.0f : (g > 1.0f ? 1.0f : g);
}

void ControlEngine::broadcast_frame(const std::string& msg)
{
    // TCP-only uplink: pick the "tcp" sink under the lock, invoke it after
    // release so the camera task never holds mtx_ across a socket write.
    std::function<void(const std::string&)> send;
    {
        std::lock_guard<std::mutex> lk(mtx_);
        auto it = links_.find("tcp");
        if (it == links_.end()) {
            return;
        }
        send = it->second.send;
    }
    if (send) {
        send(msg);
    }
}

void ControlEngine::broadcast_json(const std::string& msg)
{
    std::vector<std::function<void(const std::string&)>> sinks;
    {
        std::lock_guard<std::mutex> lk(mtx_);
        for (auto& kv : links_) {
            sinks.push_back(kv.second.send);
        }
    }
    for (auto& s : sinks) {
        if (s) s(msg);
    }
}

std::string ControlEngine::motion_mode() const
{
    switch (motion_.mode()) {
    case MotionEngine::Mode::TEACH: return "teach";
    case MotionEngine::Mode::PLAY:  return "play";
    case MotionEngine::Mode::DANCE: return "dance";
    case MotionEngine::Mode::GESTURE: return "gesture";
    case MotionEngine::Mode::IDLE:  break;
    }
    if (vision_.enabled()) {
        return "face";
    }
    // W9: IdleMotion 触发后 ~1.2s 观测窗内上报 look（PROTOCOL state.motion）。
    if (last_idle_look_us_ != 0 && now_us() - last_idle_look_us_ < 1200000ULL) {
        return "look";
    }
    return "idle";
}

void ControlEngine::emit_wifi_event(const std::string& state, const std::string& ip)
{
    // T1 (PROTOCOL name=wifi): firmware-initiated Wi-Fi lifecycle events, so
    // broadcast to every attached link. Called from transport tasks;
    // broadcast_json takes mtx_ internally, so no lock is held here.
    cJSON* o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "type", "event");
    cJSON_AddStringToObject(o, "name", "wifi");
    cJSON_AddStringToObject(o, "state", state.c_str());
    if (!ip.empty()) {
        cJSON_AddStringToObject(o, "ip", ip.c_str());
    }
    cJSON_AddNumberToObject(o, "t", (double)now_us() / 1e6);
    broadcast_json(dump(o));
}

void ControlEngine::emit_event(const std::string& name, const std::string& field, const std::string& value)
{
    // Sensor/Wi-Fi path: no lock held here; broadcast_json takes mtx_ itself.
    broadcast_json(event_json(name, field, value));
}

void ControlEngine::on_touch(const std::string& gesture)
{
    touch_cnt_.fetch_add(1, std::memory_order_relaxed);
    std::string emo = "neutral";
    bool pet = true;
    if (gesture == "Press" || gesture == "SwipeForward" || gesture == "SwipeBackward") {
        emo = "love";                    // 摸头第一反应：爱心眼（1.5s 后 tick 转 shy）
    } else {
        pet = false;                 // Release 等：结束摸头状态
    }
    {
        std::lock_guard<std::mutex> lk(mtx_);
        const uint64_t now = now_us();
        const bool edge = pet && !petting_;   // W9 HeadPet 转换沿：记录抚摸前基线
        petting_ = pet;
        if (pet) {
            petting_since_us_ = now;
        }
        if (edge) {
            // 余韵期内再次摸头：沿用更早的抚摸前表情，别把 love/shy 记成"原来的表情"。
            if (!pet_afterglow_active_ && emotion_ != "love" && emotion_ != "shy") {
                pet_prev_emotion_ = emotion_;
                pet_prev_transient_ = emotion_transient_;   // FW-3：记住抚摸前表情是否在计时
            }
            pet_prev_yaw_ = tyaw_;
            pet_prev_pitch_ = tpitch_;
            pet_love_us_ = now;
            pet_next_wiggle_us_ = now;            // 零延迟：Press 沿当拍就出手感动作
            pet_impulse_pending_ = true;
            pet_bob_phase_ = 0;
            pet_afterglow_active_ = false;
            pet_restore_us_ = UINT64_MAX;
            next_idle_look_us_ = UINT64_MAX;      // 摸头立即 pause 待机张望
        }
        if (!pet) {
            // 松手：不立刻切回 neutral，保留 shy/love 2.5s 甜蜜余韵（灯效一起留），
            // 到点由 tick 的余韵块温柔归位；头 2.5s 后回抚摸前位姿。
            pet_impulse_pending_ = false;
            pet_bob_phase_ = 0;
            pet_afterglow_active_ = true;
            pet_afterglow_until_us_ = now + kPetAfterglowUs;
            face_pose_active_ = false;
            pet_restore_us_ = now + kPetRestoreDelayUs;
            last_rx_us_ = now;
            last_user_us_ = now;
            manual_hold_ = false;   // W9b: 触摸互动接管手动保持
            emo = emotion_;         // 余韵保持当前表情与灯色
            if (!rgb_user_override_) {
                // FW-3：夜间灯效不被摸头顶掉（与电池分支同口径）。
                rgb_preset_ = night_ ? 5 : rgb_preset_for_emotion(emo.c_str());
                if (rgb_hook_) rgb_hook_(rgb_preset_);
            }
        } else {
            face_pose_active_ = false;   // P3: touch 事件清除姿态覆盖
            // 持续抚摸期间 Swipe 事件不把 shy 打回 love。
            if (edge || (emotion_ != "love" && emotion_ != "shy")) {
                emotion_ = emo;
            }
            emotion_transient_ = false;   // W9: 抚摸期间表情不超时（Release 恢复）
            last_rx_us_ = now;
            last_user_us_ = now;
            manual_hold_ = false;   // W9b: 触摸互动接管手动保持
            if (!rgb_user_override_) {
                // FW-3：夜间灯效不被摸头顶掉（与电池分支同口径）。
                rgb_preset_ = night_ ? 5 : rgb_preset_for_emotion(emotion_.c_str());
                if (rgb_hook_) rgb_hook_(rgb_preset_);
            }
        }
    }
    emit_event("touch", "gesture", gesture);
}

void ControlEngine::on_imu_shake()
{
    {
        std::lock_guard<std::mutex> lk(mtx_);
        face_pose_active_ = false;   // P3: imu 事件清除姿态覆盖
        emotion_ = "dizzy";
        emotion_transient_ = true;
        emotion_until_us_ = now_us() + 3000000ULL;   // 摇晃 3.0s
        last_rx_us_ = now_us();
        last_user_us_ = last_rx_us_;
        manual_hold_ = false;   // W9b: 摇晃互动接管手动保持
        // W9: 头部随晃摇摆 1.5s（连续摇晃不断推迟），停稳后缓速扶正回正
        shake_wobble_until_us_ = now_us() + 1500000ULL;
        shake_recover_pending_ = true;
        next_idle_look_us_ = UINT64_MAX;
        if (!rgb_user_override_) {
            rgb_preset_ = rgb_preset_for_emotion("dizzy");
            if (rgb_hook_) rgb_hook_(rgb_preset_);
        }
    }
    emit_event("imu", "event", "shake");
}

void ControlEngine::on_imu_pickup()
{
    {
        std::lock_guard<std::mutex> lk(mtx_);
        const uint64_t now = now_us();
        if (now < shake_wobble_until_us_ || petting_) {
            // 摇晃窗口/摸头期间不叠加拿起反应（摇晃优先，PROTOCOL §W9）
        } else {
            face_pose_active_ = false;
            emotion_ = "surprised";
            emotion_transient_ = true;
            emotion_until_us_ = now + 3000000ULL;    // 拿起 3s
            if (!rgb_user_override_) {
                rgb_preset_ = rgb_preset_for_emotion("surprised");
                if (rgb_hook_) rgb_hook_(rgb_preset_);
            }
            // 仰头看人：pitch 抬 15°、yaw 偏 20°（手动 cmd 静默窗内也提交——事件优先级高于张望）
            if (!mode_safe_ && now - last_cmd_us_ > kManualQuietUs) {
                slew_dps_ = kSlewLookDps;
                pend_yaw_ = tyaw_ >= 0.0f ? 20.0f : -20.0f;
                pend_pitch_ = tpitch_ + 15.0f;
                have_pending_ = true;
            }
        }
        last_rx_us_ = now;
        last_user_us_ = now;
        manual_hold_ = false;   // W9b: 拿起互动接管手动保持
    }
    emit_event("imu", "event", "pickup");
}

void ControlEngine::set_touch_sensor_ok(bool ok)
{
    touch_ok_.store(ok, std::memory_order_relaxed);
}

void ControlEngine::report_touch_raw(const uint8_t intensity[3], bool read_ok)
{
    if (!read_ok) {
        touch_rd_fail_.fetch_add(1, std::memory_order_relaxed);
        return;
    }
    const uint32_t packed = (uint32_t)intensity[0] | ((uint32_t)intensity[1] << 8) |
                            ((uint32_t)intensity[2] << 16);
    touch_raw_packed_.store(packed, std::memory_order_relaxed);
}

void ControlEngine::set_rgb_hook(std::function<void(int)> hook)
{
    std::lock_guard<std::mutex> lk(mtx_);
    rgb_hook_ = std::move(hook);
}

void ControlEngine::vision_pose(float& yaw, float& pitch) const
{
    yaw = rt_pose_yaw_.load(std::memory_order_relaxed);
    pitch = rt_pose_pitch_.load(std::memory_order_relaxed);
}

float ControlEngine::vision_pitch_mid() const
{
    // FW-8(a)：视觉环路的俯仰零偏基准与 VisionPid 的中位同源（相机侧原来写死 45°）。
    return vision_.pitch_mid();
}

void ControlEngine::provide_vision_error(float yaw_err, float pitch_err)
{
    vision_.provide_error(yaw_err, pitch_err);
}

static void control_task(void*)
{
    for (;;) {
        ControlEngine::instance().tick();
        vTaskDelay(pdMS_TO_TICKS(10));
    }
}

static void state_task(void*)
{
    for (;;) {
        ControlEngine::instance().push_states();
        vTaskDelay(pdMS_TO_TICKS(50));
    }
}

void ControlEngine::start_tasks()
{
    xTaskCreatePinnedToCore(control_task, "ctrl", 4096, nullptr, 6, nullptr, 0);
    xTaskCreatePinnedToCore(state_task, "state", 4096, nullptr, 4, nullptr, 0);
}
