#include "control.h"

#include "camera_link.h"
#include "transport.h"

#include <cmath>
#include <cstring>
#include <vector>

#include "axp2101.h"
#include "esp_log.h"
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
constexpr float kPitchHi = 87.0f;
constexpr float kMargin = 5.0f;  // executable range is inset by this on each side

constexpr uint64_t kApplyIntervalUs = 20000;     // 50 Hz execution cap
constexpr uint64_t kHeartbeatTimeoutUs = 3500000;  // 3.5 s
constexpr uint64_t kPowerRefreshUs = 1000000;
constexpr uint64_t kFbIntervalUs = 50000;
constexpr uint64_t kStallIntervalUs = 250000;
constexpr uint64_t kStallRestoreUs = 5000000;  // restore full travel after 5 s clear
constexpr uint64_t kBreathIntervalUs = 50000;  // breathing updates at 20 Hz
constexpr uint64_t kBreathIdleUs = 4000000;    // idle 4 s before breathing starts
constexpr uint64_t kDimAfterUs = 60000000;     // idle 60 s -> dim backlight
constexpr uint64_t kSleepAfterUs = 120000000;  // idle 120 s -> release torque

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
    breath_y_ = 0.0f;
    breath_p_ = 45.0f;
    last_rx_us_ = now_us();
    motion_.init(servos);
    vision_.set_travel(rt_yaw_lo_, rt_yaw_hi_, rt_pitch_lo_, rt_pitch_hi_);
    volume_ = nvs_load_volume();   // T3: 音量持久化（NVS stackchan/volume）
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
    if (camera_link_available()) {
        cJSON_AddItemToArray(caps, cJSON_CreateString("camera"));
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
    cJSON_AddNumberToObject(o, "target_yaw", tyaw_);
    cJSON_AddNumberToObject(o, "target_pitch", tpitch_);
    cJSON_AddNumberToObject(o, "battery", battery_ < 0 ? 0 : battery_);
    cJSON_AddStringToObject(o, "mode", mode_safe_ ? "safe" : "online");
    if (controller_.empty()) {
        cJSON_AddNullToObject(o, "controller");
    } else {
        cJSON_AddStringToObject(o, "controller", controller_.c_str());
    }
    cJSON_AddStringToObject(o, "fw", FIRMWARE_VERSION);
    cJSON_AddStringToObject(o, "emotion", emotion_.c_str());
    cJSON_AddStringToObject(o, "motion", motion_mode().c_str());
    cJSON_AddNumberToObject(o, "rgb_preset", rgb_preset_);
    cJSON_AddBoolToObject(o, "night", night_);
    cJSON_AddBoolToObject(o, "muted", muted_);
    cJSON_AddNumberToObject(o, "volume", volume_);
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

            if (!type) {
                out = error_json("E_UNKNOWN_TYPE", nullptr, nullptr);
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
                        pend_yaw_ = (float)yaw;
                        pend_pitch_ = (float)pitch;
                        have_pending_ = true;
                        last_rx_us_ = now;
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
                        wake_from_power_save();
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
                wake_from_power_save();
                const int p = rgb_preset_from_json(cJSON_GetObjectItem(root, "preset"));
                if (p >= 0) {
                    rgb_preset_ = p;
                    rgb_user_override_ = (p != 0);
                    if (rgb_hook_) rgb_hook_(p);
                }
                out = state_json();
            } else if (std::strcmp(type, "emotion") == 0) {
                last_rx_us_ = now_us();
                wake_from_power_save();
                cJSON* nj = cJSON_GetObjectItem(root, "name");
                if (nj && cJSON_IsString(nj)) {
                    emotion_ = nj->valuestring;
                    emotion_transient_ = (emotion_ != "sleepy");
                    uint64_t hold_us = 4500000ULL;
                    const cJSON* hj = cJSON_GetObjectItem(root, "hold_ms");
                    if (hj && cJSON_IsNumber(hj)) {
                        double ms = hj->valuedouble;
                        if (ms < 200.0) ms = 200.0;
                        if (ms > 30000.0) ms = 30000.0;
                        hold_us = (uint64_t)(ms * 1000.0);
                    }
                    emotion_until_us_ = now_us() + hold_us;
                    rgb_user_override_ = false;
                    rgb_preset_ = night_ ? 5 : rgb_preset_for_emotion(emotion_.c_str());
                    if (rgb_hook_) rgb_hook_(rgb_preset_);
                }
                out = state_json();
            } else if (std::strcmp(type, "face") == 0) {
                if (!controller_.empty() && cid != controller_) {
                    out = error_json("E_NOT_CONTROLLER", nullptr, nullptr);
                } else {
                    cJSON* on = cJSON_GetObjectItem(root, "on");
                    if (cJSON_IsBool(on)) {
                        const uint64_t now = now_us();
                        vision_.set_travel(rt_yaw_lo_, rt_yaw_hi_, rt_pitch_lo_, rt_pitch_hi_);
                        vision_.enable(cJSON_IsTrue(on), now);
                        if (!cJSON_IsTrue(on)) {
                            auto_active_ = false;   // hand control back; breathing resumes
                        }
                        out = state_json();
                    } else {
                        out = error_json("E_INVALID_TYPE", nullptr, nullptr);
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
                        wake_from_power_save();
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
                        last_rx_us_ = now;
                        if (mode_safe_) {
                            mode_safe_ = false;
                        }
                        wake_from_power_save();
                        out = state_json();
                    }
                }
            } else if (std::strcmp(type, "motion") == 0) {
                if (!controller_.empty() && cid != controller_) {
                    out = error_json("E_NOT_CONTROLLER", nullptr, nullptr);
                } else {
                    cJSON* cc = cJSON_GetObjectItem(root, "cmd");
                    if (cJSON_IsString(cc)) {
                        const auto r = motion_.command(cc->valuestring, now_us());
                        if (r == MotionEngine::kOk) {
                            emit_event("motion", "mode", motion_mode().c_str());
                            out = state_json();
                        } else if (r == MotionEngine::kUnchanged) {
                            out = state_json();
                        } else if (r == MotionEngine::kBadState) {
                            out = error_json("E_BAD_STATE", nullptr, nullptr);
                        } else {
                            out = error_json("E_UNKNOWN_TYPE", nullptr, nullptr);
                        }
                    } else {
                        out = error_json("E_INVALID_TYPE", nullptr, nullptr);
                    }
                }
            } else if (std::strcmp(type, "wifi_cfg") == 0) {
                // T1 (PROTOCOL): provision STA credentials over any link; no
                // controller check (provisioning happens before a controller
                // exists). Lengths are byte counts: strlen == UTF-8 bytes.
                // ssid 1..32, password 0 (open) or 8..64. The password goes
                // only to NVS - never into logs, state frames or echoes.
                last_rx_us_ = now_us();
                cJSON* sj = cJSON_GetObjectItem(root, "ssid");
                cJSON* pj = cJSON_GetObjectItem(root, "password");
                if (!cJSON_IsString(sj) || !sj->valuestring || (pj && !cJSON_IsString(pj))) {
                    out = error_json("E_INVALID_TYPE", nullptr, nullptr);
                } else {
                    const char* ssid = sj->valuestring;
                    const char* pass = (pj && pj->valuestring) ? pj->valuestring : "";
                    const size_t slen = std::strlen(ssid);
                    const size_t plen = std::strlen(pass);
                    if (slen < 1 || slen > 32) {
                        out = error_json("E_OUT_OF_RANGE", nullptr, "ssid");
                    } else if (plen != 0 && (plen < 8 || plen > 64)) {
                        out = error_json("E_OUT_OF_RANGE", nullptr, "password");
                    } else if (transport_tcp_wifi_busy()) {
                        // A reconfiguration is already pending or switching.
                        out = error_json("E_BUSY", nullptr, nullptr);
                    } else {
                        transport_tcp_wifi_configure(ssid, pass);
                        cJSON* ack = cJSON_CreateObject();
                        cJSON_AddStringToObject(ack, "type", "wifi_cfg_ack");
                        cJSON_AddStringToObject(ack, "state", "saved");
                        out = dump(ack);
                    }
                }
            } else if (std::strcmp(type, "config") == 0) {
                last_rx_us_ = now_us();
                cJSON* nj = cJSON_GetObjectItem(root, "night");
                if (cJSON_IsBool(nj)) {
                    const bool n = cJSON_IsTrue(nj);
                    if (n != night_) {
                        night_ = n;
                        if (!dimmed_ && !torque_released_ && pmu_) {
                            pmu_->set_brightness(n ? 15 : 60);
                        }
                        if (n) {
                            // Deep night: quiet moonlight, ignore a stale pick.
                            rgb_user_override_ = false;
                            rgb_preset_ = 5;
                            if (rgb_hook_) rgb_hook_(5);
                        } else if (!rgb_user_override_) {
                            rgb_preset_ = rgb_preset_for_emotion(emotion_.c_str());
                            if (rgb_hook_) rgb_hook_(rgb_preset_);
                        }
                        const char* ev = n ? "{\"type\":\"event\",\"name\":\"power\",\"state\":\"night_on\"}"
                                           : "{\"type\":\"event\",\"name\":\"power\",\"state\":\"night_off\"}";
                        for (auto& kv : links_) {
                            if (kv.second.send) kv.second.send(ev);
                        }
                    }
                }
                cJSON* mj = cJSON_GetObjectItem(root, "mute");
                if (cJSON_IsBool(mj)) {
                    muted_ = cJSON_IsTrue(mj);
                }
                out = state_json();
            } else {
                out = error_json("E_UNKNOWN_TYPE", nullptr, nullptr);
            }
            cJSON_Delete(root);
        }
    }
    if (send && !out.empty()) {
        send(out);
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

void ControlEngine::tick()
{
    std::lock_guard<std::mutex> lk(mtx_);
    uint64_t now = now_us();

    if (now - last_power_us_ >= kPowerRefreshUs) {
        last_power_us_ = now;
        refresh_power();
    }

    // T3: 音量 NVS 防抖落盘——停止变化 500ms 才 commit。
    if (volume_dirty_ && now - volume_dirty_us_ >= 500000) {
        volume_dirty_ = false;
        nvs_save_volume(volume_);
    }

    if (servos_ && now - last_fb_us_ >= kFbIntervalUs) {
        last_fb_us_ = now;
        float y = 0, p = 0;
        if (servos_->read_deg(y, p)) {
            yaw_ = y;
            pitch_ = p;
        }
    }
    rt_pose_yaw_.store(yaw_, std::memory_order_relaxed);
    rt_pose_pitch_.store(pitch_, std::memory_order_relaxed);

    // P4: motion/vision targets are regenerated each tick (100 Hz) and enter
    // through the SAME submit point below (soft limits + stall shrink intact).
    // TEACH sampling returns false (no drive), so breathing/power stay in charge.
    {
        float ay = auto_yaw_, ap = auto_pitch_;
        bool drive = false;
        if (!mode_safe_) {
            if (motion_.target(now, ay, ap)) {
                drive = true;
                // face_target 让位给回放，但目标保持活跃：回放结束/stop 后生效。
                vision_.keep_target(now);
            } else if (vision_.enabled() && vision_.tick(now, yaw_, pitch_, ay, ap)) {
                drive = true;
            }
        }
        if (drive) {
            auto_active_ = true;
            auto_yaw_ = ay;
            auto_pitch_ = ap;
            pend_yaw_ = ay;
            pend_pitch_ = ap;
            have_pending_ = true;
        } else {
            auto_active_ = false;
        }
    }

    if (have_pending_ && now - last_apply_us_ >= kApplyIntervalUs) {
        float loY = rt_yaw_lo_, hiY = rt_yaw_hi_, loP = rt_pitch_lo_, hiP = rt_pitch_hi_;
        if (low_batt_) {
            // <15% battery: restrict large servo travel.
            if (loY < -40.0f) loY = -40.0f;
            if (hiY > 40.0f) hiY = 40.0f;
            if (loP < 25.0f) loP = 25.0f;
            if (hiP > 65.0f) hiP = 65.0f;
        }
        tyaw_ = clampf(pend_yaw_, loY, hiY);
        tpitch_ = clampf(pend_pitch_, loP, hiP);
        if (servos_) {
            servos_->set_targets_deg(tyaw_, tpitch_);
        }
        breath_y_ = tyaw_;
        breath_p_ = tpitch_;
        last_apply_us_ = now;
        have_pending_ = false;
    }

    if (!links_.empty() && !mode_safe_ && now - last_rx_us_ > kHeartbeatTimeoutUs) {
        mode_safe_ = true;
        tyaw_ = yaw_;
        tpitch_ = pitch_;
        have_pending_ = false;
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

    // Idle breathing micro-motion: gentle sinusoidal sway around the last
    // commanded pose, only when nothing is being driven.
    if (servos_ && !mode_safe_ && !torque_released_ && !auto_active_ &&
        now - last_breath_us_ >= kBreathIntervalUs) {
        last_breath_us_ = now;
        if (now - last_rx_us_ > kBreathIdleUs) {
            const float amp = low_batt_ ? 0.5f : 1.0f;
            const float ph = (float)now / 1e6f;
            tyaw_ = clampf(breath_y_ + amp * 1.2f * std::sin(ph * 1.57f), rt_yaw_lo_, rt_yaw_hi_);
            tpitch_ = clampf(breath_p_ + amp * 0.8f * std::sin(ph * 1.57f + 1.0f), rt_pitch_lo_, rt_pitch_hi_);
            servos_->set_targets_deg(tyaw_, tpitch_);
        }
    }

    // Power save: dim the backlight, then release torque, on long idle.
    if (!auto_active_ && !torque_released_ && now - last_rx_us_ > kSleepAfterUs) {
        if (servos_) {
            servos_->enable_torque(false);
        }
        torque_released_ = true;
        if (rgb_hook_) {
            rgb_preset_ = 0;  // sleep: LEDs off
            rgb_hook_(0);
        }
        static const char kEv[] = "{\"type\":\"event\",\"name\":\"power\",\"state\":\"sleep\"}";
        for (auto& kv : links_) {
            if (kv.second.send) kv.second.send(kEv);
        }
    } else if (!auto_active_ && !dimmed_ && now - last_rx_us_ > kDimAfterUs) {
        if (pmu_) {
            pmu_->set_brightness(12);
        }
        dimmed_ = true;
        static const char kEv[] = "{\"type\":\"event\",\"name\":\"power\",\"state\":\"dim\"}";
        for (auto& kv : links_) {
            if (kv.second.send) kv.second.send(kEv);
        }
    }

    // Low battery guard (<15%): restrict large servo travel + notify once.
    if (battery_ >= 0) {
        const bool low = battery_ < 15;
        if (low && !low_batt_) {
            low_batt_ = true;
            static const char kEv[] = "{\"type\":\"event\",\"name\":\"power\",\"state\":\"battery_low\"}";
            for (auto& kv : links_) {
                if (kv.second.send) kv.second.send(kEv);
            }
        } else if (!low && low_batt_) {
            low_batt_ = false;
        }
    }

    // Emotion life-cycle: a transient expression fades back to neutral after a
    // hold that depends on the trigger (tap 1.4 s, stroke 2.2 s, shake 3.0 s,
    // emotion frame 4.5 s by default or its hold_ms); a long idle drifts to sleepy. RGB
    // follows unless the user picked a preset by hand. Sleepy is sticky until
    // the next touch, shake or motion command wakes the pet.
    if (emotion_transient_ && now > emotion_until_us_) {
        emotion_ = "neutral";
        emotion_transient_ = false;
        if (!rgb_user_override_) {
            rgb_preset_ = night_ ? 5 : 1;
            if (rgb_hook_) rgb_hook_(rgb_preset_);
        }
    } else if (!emotion_transient_ && !night_ && emotion_ == "neutral" &&
               now - last_rx_us_ > 30000000ULL) {
        emotion_ = "sleepy";
        if (!rgb_user_override_) {
            rgb_preset_ = 5;
            if (rgb_hook_) rgb_hook_(5);
        }
    }

    if (servos_ && now - last_stall_us_ >= kStallIntervalUs) {
        last_stall_us_ = now;
        const int zeros[2] = {460, 620};
        const float targets[2] = {tyaw_, tpitch_};
        for (int i = 0; i < 2; ++i) {
            int pos = 0, cur = 0, load = 0;
            if (!servos_->read_feedback(i + 1, pos, cur, load)) {
                stall_cnt_[i] = 0;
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
                    if (moved <= 1 && (a_cur > 350 || a_load > 650)) {
                        stall_cnt_[i]++;
                    } else if (moved > 1) {
                        stall_cnt_[i] = 0;
                    }
                }
            }
            last_pos_[i] = pos;
            if (stall_cnt_[i] >= 2) {
                const float curdeg = ServoBus::raw_to_deg(zeros[i], pos);
                // Narrow the limit on the side we were pushing toward, chosen
                // by the direction of travel (delta), not the sign of the
                // angle. Using the angle sign would let a negative-angle yaw
                // keep driving further into the obstacle.
                if (i == 0) {
                    tyaw_ = curdeg;
                    if (delta > 0) {
                        rt_yaw_hi_ = curdeg < rt_yaw_hi_ ? curdeg : rt_yaw_hi_;
                    } else {
                        rt_yaw_lo_ = curdeg > rt_yaw_lo_ ? curdeg : rt_yaw_lo_;
                    }
                } else {
                    tpitch_ = curdeg;
                    if (delta > 0) {
                        rt_pitch_hi_ = curdeg < rt_pitch_hi_ ? curdeg : rt_pitch_hi_;
                    } else {
                        rt_pitch_lo_ = curdeg > rt_pitch_lo_ ? curdeg : rt_pitch_lo_;
                    }
                }
                have_pending_ = false;
                stall_cnt_[i] = 0;
                rt_shrunk_ = true;
                last_stall_hit_us_ = now;
                ESP_LOGW(TAG, "stall on servo %d at raw=%d, hold", i + 1, pos);
                servos_->set_targets_deg(tyaw_, tpitch_);
            }
        }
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
    case MotionEngine::Mode::IDLE:  break;
    }
    return vision_.enabled() ? "face" : "idle";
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
    cJSON* o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "type", "event");
    cJSON_AddStringToObject(o, "name", name.c_str());
    if (!field.empty()) {
        cJSON_AddStringToObject(o, field.c_str(), value.c_str());
    }
    cJSON_AddNumberToObject(o, "t", (double)now_us() / 1e6);
    broadcast_json(dump(o));
}

void ControlEngine::wake_from_power_save()
{
    // Caller holds mtx_.
    if (!dimmed_ && !torque_released_) {
        return;
    }
    if (dimmed_ && pmu_) {
        pmu_->set_brightness(night_ ? 15 : 60);
    }
    if (torque_released_ && servos_) {
        servos_->enable_torque(true);
    }
    dimmed_ = false;
    torque_released_ = false;
    if (emotion_ == "sleepy") {
        emotion_ = "neutral";
        emotion_transient_ = false;
    }
    if (rgb_hook_) {
        rgb_preset_ = rgb_user_override_ ? rgb_preset_ : rgb_preset_for_emotion(emotion_.c_str());
        if (night_ && !rgb_user_override_) rgb_preset_ = 5;
        rgb_hook_(rgb_preset_);
    }
    static const char kEv[] = "{\"type\":\"event\",\"name\":\"power\",\"state\":\"wake\"}";
    for (auto& kv : links_) {
        if (kv.second.send) kv.second.send(kEv);
    }
}

void ControlEngine::on_touch(const std::string& gesture)
{
    std::string emo = "neutral";
    uint64_t hold_us = 4500000ULL;   // Release 等无情绪手势沿用缺省
    if (gesture == "Press") {
        emo = "happy";
        hold_us = 1400000ULL;        // 轻触 1.4s
    } else if (gesture == "SwipeForward") {
        emo = "surprised";
        hold_us = 2200000ULL;        // 抚摸 2.2s
    } else if (gesture == "SwipeBackward") {
        emo = "sad";
        hold_us = 2200000ULL;        // 抚摸 2.2s
    }
    {
        std::lock_guard<std::mutex> lk(mtx_);
        emotion_ = emo;
        emotion_transient_ = true;
        emotion_until_us_ = now_us() + hold_us;
        last_rx_us_ = now_us();
        rgb_user_override_ = false;
        rgb_preset_ = rgb_preset_for_emotion(emo.c_str());
        if (rgb_hook_) rgb_hook_(rgb_preset_);
        wake_from_power_save();
    }
    emit_event("touch", "gesture", gesture);
}

void ControlEngine::on_imu_shake()
{
    {
        std::lock_guard<std::mutex> lk(mtx_);
        emotion_ = "dizzy";
        emotion_transient_ = true;
        emotion_until_us_ = now_us() + 3000000ULL;   // 摇晃 3.0s
        last_rx_us_ = now_us();
        rgb_user_override_ = false;
        rgb_preset_ = rgb_preset_for_emotion("dizzy");
        if (rgb_hook_) rgb_hook_(rgb_preset_);
        wake_from_power_save();
    }
    emit_event("imu", "event", "shake");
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
