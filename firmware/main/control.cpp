#include "control.h"

#include <cmath>
#include <cstring>
#include <vector>

#include "axp2101.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "cJSON.h"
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
                    } else {
                        const uint64_t now = now_us();
                        pend_yaw_ = (float)yaw;
                        pend_pitch_ = (float)pitch;
                        have_pending_ = true;
                        last_rx_us_ = now;
                        if (mode_safe_) {
                            mode_safe_ = false;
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

    if (servos_ && now - last_fb_us_ >= kFbIntervalUs) {
        last_fb_us_ = now;
        float y = 0, p = 0;
        if (servos_->read_deg(y, p)) {
            yaw_ = y;
            pitch_ = p;
        }
    }

    if (have_pending_ && now - last_apply_us_ >= kApplyIntervalUs) {
        tyaw_ = clampf(pend_yaw_, rt_yaw_lo_, rt_yaw_hi_);
        tpitch_ = clampf(pend_pitch_, rt_pitch_lo_, rt_pitch_hi_);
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
    if (servos_ && !mode_safe_ && now - last_breath_us_ >= kBreathIntervalUs) {
        last_breath_us_ = now;
        if (now - last_rx_us_ > kBreathIdleUs) {
            const float ph = (float)now / 1e6f;
            tyaw_ = clampf(breath_y_ + 1.2f * std::sin(ph * 1.57f), rt_yaw_lo_, rt_yaw_hi_);
            tpitch_ = clampf(breath_p_ + 0.8f * std::sin(ph * 1.57f + 1.0f), rt_pitch_lo_, rt_pitch_hi_);
            servos_->set_targets_deg(tyaw_, tpitch_);
        }
    }

    // Power save: dim the backlight, then release torque, on long idle.
    if (!torque_released_ && now - last_rx_us_ > kSleepAfterUs) {
        if (servos_) {
            servos_->enable_torque(false);
        }
        torque_released_ = true;
        static const char kEv[] = "{\"type\":\"event\",\"name\":\"power\",\"state\":\"sleep\"}";
        for (auto& kv : links_) {
            if (kv.second.send) kv.second.send(kEv);
        }
    } else if (!dimmed_ && now - last_rx_us_ > kDimAfterUs) {
        if (pmu_) {
            pmu_->set_brightness(12);
        }
        dimmed_ = true;
        static const char kEv[] = "{\"type\":\"event\",\"name\":\"power\",\"state\":\"dim\"}";
        for (auto& kv : links_) {
            if (kv.second.send) kv.second.send(kEv);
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
        pmu_->set_brightness(60);
    }
    if (torque_released_ && servos_) {
        servos_->enable_torque(true);
    }
    dimmed_ = false;
    torque_released_ = false;
    static const char kEv[] = "{\"type\":\"event\",\"name\":\"power\",\"state\":\"wake\"}";
    for (auto& kv : links_) {
        if (kv.second.send) kv.second.send(kEv);
    }
}

void ControlEngine::on_touch(const std::string& gesture)
{
    std::string emo = "neutral";
    if (gesture == "Press") {
        emo = "happy";
    } else if (gesture == "SwipeForward") {
        emo = "surprised";
    } else if (gesture == "SwipeBackward") {
        emo = "sad";
    }
    {
        std::lock_guard<std::mutex> lk(mtx_);
        emotion_ = emo;
        last_rx_us_ = now_us();
        wake_from_power_save();
    }
    emit_event("touch", "gesture", gesture);
}

void ControlEngine::on_imu_shake()
{
    {
        std::lock_guard<std::mutex> lk(mtx_);
        emotion_ = "dizzy";
        last_rx_us_ = now_us();
        wake_from_power_save();
    }
    emit_event("imu", "event", "shake");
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
