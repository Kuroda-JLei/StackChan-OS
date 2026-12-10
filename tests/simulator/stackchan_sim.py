"""
虚拟 StackChan 硬件模拟器。

用途：在真机（ESP32-S3 + 舵机 + 串口）到位前，用纯软件复现设备的对外行为：
  - WebSocket 服务（网页端连的就是它）
  - 串口线协议（行式 JSON，TCP 模拟 COM 口）
  - Yaw/Pitch 物理角度反馈（带最大角速度、安全限位）
  - 电量上报
  - 指令时间戳回读（用于端到端延迟实测）
  - 心跳超时进入安全态
  - 控制权互斥

协议见同目录 PROTOCOL.md。任何字段变更必须先改协议文档再改这里。
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import json
import math
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FW_VERSION = "sim-0.1.0"

# 机械安全行程，按固件实测值定：yaw ±128°（Feetech SCSCL 位置模式，zero=460，raw 0..1000，绝对位置反馈），
# pitch 3..65°（执行上限再内缩 5° = 60°）。改这里之前先改 tests/PROTOCOL.md。
YAW_LIMIT = (-128.0, 128.0)
PITCH_LIMIT = (3.0, 68.0)
# 固件在机械行程内再内缩的余量，防止顶到齿
SAFE_MARGIN_DEG = 5.0

SERVO_MAX_SPEED = 240.0      # deg/s，舵机最大角速度
CMD_MAX_HZ = 50.0            # 固件接受指令的执行频率上限
HEARTBEAT_TIMEOUT = 3.5      # s，超过即判离线并进安全态
STATE_PUSH_HZ = 20.0         # 状态上报频率
PHYSICS_TICK_HZ = 100.0      # 物理仿真步长

# ---------- P2 传感器 / 灯效 / 情绪（对齐 PROTOCOL.md P2 契约）----------
EMOTIONS = ("neutral", "happy", "surprised", "sad", "sleepy", "dizzy", "thinking", "speaking")
# 表情 -> 灯效 preset，与固件 rgb_preset_for_emotion 保持一致
EMOTION_RGB = {"happy": 2, "surprised": 3, "sad": 4, "sleepy": 5, "neutral": 1, "dizzy": 1,
               "thinking": 1, "speaking": 1}
# 设备统一用 0..5 整数 preset；Web 的字符串 id 仅作兼容别名
RGB_BY_ID = {
    "off": 0, "none": 0,
    "ice-blue": 1, "warm-amber": 2, "soft-mint": 3,
    "sunset-blush": 4, "moonlight-white": 5,
}
RGB_MAX = 5
EMOTION_TRANSIENT_S = 4.5    # emotion 指令缺省：表情触发后回落 neutral 的时间
SHAKE_HOLD_S = 3.0
HOLD_MS_MIN = 200
HOLD_MS_MAX = 30000
# W9（PROTOCOL 2026-12-06）：触摸手势统一 happy 且抚摸期间不超时（Release 恢复前值）
TOUCH_GESTURES = ("Press", "SwipeForward", "SwipeBackward", "Release")
# W9 社交原语（固件 MotionEngine GESTURE 模式）：播完自回 idle，与固件同口径。
# N65 单一真源：手势名集与播完时长都从动作注册表派生；读不到注册表回退内嵌副本（降级不崩）。
# 时长口径对齐 firmware/main/motion.cpp：
#   手势 = sum(steps.ms) + settle_ms（:230 gesture_span_ms_ + settle_ms 后 enter(IDLE)）
#   dance = sum(steps.ms)（:305 dance_done = kDanceLen x kDanceStepUs，不加 settle）
# 内嵌降级副本必须与注册表逐键一致（tests/test_p4_sim.py 有对账用例，改注册表时同步这里）。
_FALLBACK_GESTURE_LIFE_MS = {
    "greet": 1500, "nod": 960, "shake_head": 1360, "tilt": 1620, "think": 1760,
    "curious_tilt": 1700, "stretch": 2620, "sing": 2140, "snooze": 2820, "scan": 3200,
}
_FALLBACK_DANCE_LIFE_MS = 1820
# 录播收场：固件按录制轨迹首末帧时差 + kPlayTailUs(200ms)（motion.cpp:194）；
# 模拟器没有真轨迹，按示教 20Hz 采样（PROTOCOL P4）把帧数折算成跨度。
TEACH_SAMPLE_HZ = 20.0
PLAY_TAIL_S = 0.2
# 驱动态：固件 motion_.target() 返回 true，播完自回 IDLE（motion.cpp:194/203/230）
MOTION_DRIVE_MODES = ("play", "dance", "gesture")
# 运动引擎模式：motion_mode() 优先于 face/target/idle（control.cpp:1441-1450）
MOTION_ENGINE_MODES = ("teach", "play", "dance", "gesture")


def _load_motion_life() -> tuple[tuple[str, ...], dict[str, int]]:
    # 返回 (相对手势名集, {动作名: 播完时长 ms})。
    try:
        path = Path(__file__).resolve().parents[2] / "protocol" / "actions.v1.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        names: list[str] = []
        life: dict[str, int] = {}
        for a in data["actions"]:
            if a.get("type") != "gesture" or not a.get("firmware"):
                continue
            steps = a.get("steps") or []
            span = sum(int(s[2]) for s in steps) if steps else int(a.get("duration_ms", 0))
            if a.get("space") == "relative":      # GESTURE 原语（同固件 kGestures 口径）
                names.append(a["name"])
                life[a["name"]] = span + int(a.get("settle_ms", 0))
            else:                                  # absolute = DANCE 专属分支
                life[a["name"]] = span
        if names and all(n in life for n in names):
            return tuple(names), life
    except Exception:  # noqa: BLE001 - 注册表缺失不拖崩模拟器
        pass
    fallback = dict(_FALLBACK_GESTURE_LIFE_MS)
    fallback["dance"] = _FALLBACK_DANCE_LIFE_MS
    return tuple(_FALLBACK_GESTURE_LIFE_MS), fallback


GESTURE_CMDS, MOTION_LIFE_MS = _load_motion_life()

# ---------- T3 音量 / 绝对目标角（对齐 PROTOCOL.md T3）----------
VOLUME_DEFAULT = 80
VOLUME_MIN, VOLUME_MAX = 0, 100
FACE_TARGET_TIMEOUT_S = 0.5   # 连续无新 face_target 即交还控制权（回 idle 保持位姿）


def _hold_s_from_ms(hold_ms: Any) -> float | None:
    """emotion 帧可选 hold_ms -> 秒；缺失/非法返回 None（走缺省 4.5s），越界按端点夹紧。

    W8（PROTOCOL 2026-12-06）：hold_ms 0 = 手动锁定持久保持，返回 inf。
    """
    if hold_ms is None or isinstance(hold_ms, bool) or not isinstance(hold_ms, (int, float)):
        return None
    if not math.isfinite(hold_ms):
        return None
    if hold_ms == 0:
        return math.inf
    ms = min(HOLD_MS_MAX, max(HOLD_MS_MIN, float(hold_ms)))
    return ms / 1000.0
# 2026-12-07 老板裁决「不要睡眠功能」：自动空闲转 sleepy、60s 降背光、120s 卸力全部删除，
# 固件侧已无这些路径（control.cpp:1194「the pet never falls asleep on its own」）。
# 模拟器必须与固件一致，否则测试会给不存在的行为发绿牌。
BATTERY_LOW_PCT = 15         # 低电量阈值
LOW_BATT_BOUNDS = {"yaw": (-40.0, 40.0), "pitch": (25.0, 68.0)}

ERR_INVALID_TYPE = "E_INVALID_TYPE"
ERR_NOT_FINITE = "E_NOT_FINITE"
ERR_OUT_OF_RANGE = "E_OUT_OF_RANGE"
ERR_NOT_CONTROLLER = "E_NOT_CONTROLLER"
ERR_QUEUE_FULL = "E_QUEUE_FULL"


def _servo_bounds(limit: tuple[float, float]) -> tuple[float, float]:
    lo, hi = limit
    return lo + SAFE_MARGIN_DEG, hi - SAFE_MARGIN_DEG


def _locked(fn):
    """设备状态会被物理线程和网络线程同时访问，统一加锁。"""
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)

    return wrapper


class ManualClock:
    """单测用的可推进时钟，让限速逻辑在仿真时间里成立。"""

    def __init__(self, start: float = 1000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


@dataclass
class Stats:
    """用于断言的可观测指标。"""
    commands_received: int = 0
    commands_applied: int = 0
    commands_rejected: int = 0
    rejects_by_code: dict[str, int] = field(default_factory=dict)
    applied_ts: list[float] = field(default_factory=list)
    safe_entries: int = 0
    heartbeat_timeouts: int = 0

    def reject(self, code: str) -> None:
        self.commands_rejected += 1
        self.rejects_by_code[code] = self.rejects_by_code.get(code, 0) + 1


@dataclass
class DeviceState:
    yaw: float = 0.0
    pitch: float = 0.0
    target_yaw: float = 0.0
    target_pitch: float = 0.0
    battery: int = 87
    charging: bool = False       # N55: 充电态（PMIC 上报，供 AI 身体快照）
    mode: str = "online"          # online | safe
    controller: str | None = None
    last_client_seen: float = 0.0
    uptime_s: float = 0.0
    emotion: str = "neutral"
    pose_active: bool = False   # P3: face_pose 屏幕姿态覆盖是否生效
    rgb_preset: int = 1           # 0 关，1..5 五种灯色
    night: bool = False
    muted: bool = False
    volume: int = VOLUME_DEFAULT   # T3: 0..100 绝对值，独立于 muted
    motion: str = "idle"          # P4: idle | teach | play | dance | face


class StackChanDevice:
    """设备行为本体。不依赖网络，单测可以直接调用。"""

    def __init__(self, *, clock=time.monotonic) -> None:
        self._clock = clock
        self.state = DeviceState()
        self.stats = Stats()
        self._pending: dict[str, float] | None = None
        self._last_apply = 0.0
        self._t0 = clock()
        self._clients: set[str] = set()
        self._boot_done = True
        self._lock = threading.RLock()
        # P2 运行态
        self._face_on = False
        self._target_until: float | None = None   # T3: face_target 保活截止（None = 无目标）
        self._teach_frames = 0
        self._events: list[dict] = []      # 待广播的上行事件帧
        self._emotion_transient = False
        self._emotion_until = 0.0
        self._rgb_user_override = False    # 用户手选灯效后，表情不再自动覆盖
        self._face_pose: list[float] = [12.0, 13.0, 26.0, 0.0, 0.0, 0.0, 0.0]  # P3 姿态覆盖参数
        self._petting = False              # W9: 摸头状态机
        self._pet_prev_emotion = "neutral"
        self._last_user = clock()          # W9b: 用户真实互动时间（ping/hello 不算），驱动待机张望排程
        self._manual_hold = False          # W9b: cmd 定位后保持，仅显式回正/主动交互解除
        self._motion_until: float | None = None   # 运动引擎自回 idle 的截止时刻（None = 不自回）
        self._low_batt = False

    # ---------- 指令入口 ----------

    @_locked
    def submit(self, client_id: str, yaw: Any, pitch: Any, cmd_id: Any = None,
               center: Any = None) -> tuple[bool, dict]:
        """校验 + 限速登记。返回 (accepted, response)。被限速丢弃的算拒收但不算错误。"""
        self.stats.commands_received += 1
        if not self._boot_done:
            return False, {"type": "error", "code": "E_NOT_READY", "id": cmd_id}

        if self.state.controller is not None and client_id != self.state.controller:
            self.stats.reject(ERR_NOT_CONTROLLER)
            return False, {"type": "error", "code": ERR_NOT_CONTROLLER, "id": cmd_id}

        for name, value in (("yaw", yaw), ("pitch", pitch)):
            ok, code = self._validate_axis(name, value)
            if not ok:
                self.stats.reject(code)
                return False, {"type": "error", "code": code, "axis": name, "id": cmd_id}

        yaw_f, pitch_f = float(yaw), float(pitch)
        if not self._in_range("yaw", yaw_f):
            self.stats.reject(ERR_OUT_OF_RANGE)
            return False, {"type": "error", "code": ERR_OUT_OF_RANGE, "axis": "yaw", "id": cmd_id}
        if not self._in_range("pitch", pitch_f):
            self.stats.reject(ERR_OUT_OF_RANGE)
            return False, {"type": "error", "code": ERR_OUT_OF_RANGE, "axis": "pitch", "id": cmd_id}

        if self.state.motion == "teach":
            # PROTOCOL P4 硬规 3：示教录制期 cmd 不接管，须先 teach_stop/stop。
            self.stats.reject("E_BAD_STATE")
            return False, {"type": "error", "code": "E_BAD_STATE", "id": cmd_id}

        now = self._clock()
        self._touch_activity(now)
        # W9b: 手动定位 = 保持态（指哪停哪）；显式 center:true 回正交还待机
        self._manual_hold = not (center is True)
        # 人类优先：合法 cmd 立即退出跟头与自动回放（与固件 control.cpp 一致）。
        if self.state.motion in ("play", "dance", "face", "gesture"):
            self._face_on = False
            self._target_until = None
            self._motion_until = None
            self.state.motion = "idle"
        # 运动指令唤醒 sleepy：回 neutral，灯效回落到默认（用户手选灯效时不动）
        if self.state.emotion == "sleepy":
            self.state.emotion = "neutral"
            if not self._rgb_user_override:
                self.state.rgb_preset = 5 if self.state.night else 1
        # 最新值覆盖，不排队：队列深度恒为 1，避免积压造成延迟漂移
        self._pending = {"yaw": yaw_f, "pitch": pitch_f, "t": now, "id": cmd_id}
        return True, {"type": "queued", "id": cmd_id, "depth": 1}

    def _validate_axis(self, name: str, value: Any) -> tuple[bool, str]:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False, ERR_INVALID_TYPE
        if isinstance(value, float) and not math.isfinite(value):
            return False, ERR_NOT_FINITE
        return True, ""

    def _in_range(self, axis: str, value: float) -> bool:
        """只按机械行程判定合法性；安全余量在执行时再夹紧。"""
        lo, hi = YAW_LIMIT if axis == "yaw" else PITCH_LIMIT
        return lo <= value <= hi

    @_locked
    def apply_pending(self, now: float) -> None:
        """按 CMD_MAX_HZ 执行最新一帧。"""
        if self._pending is None:
            return
        if now - self._last_apply < 1.0 / CMD_MAX_HZ:
            return
        cmd = self._pending
        self._pending = None
        ylo, yhi = self._active_bounds("yaw")
        plo, phi = self._active_bounds("pitch")
        self.state.target_yaw = min(max(cmd["yaw"], ylo), yhi)
        self.state.target_pitch = min(max(cmd["pitch"], plo), phi)
        self._last_apply = now
        self.stats.commands_applied += 1
        self.stats.applied_ts.append(now)
        if self.state.mode == "safe":
            self.state.mode = "online"

    # ---------- 物理步进 ----------

    @_locked
    def step(self, dt: float) -> None:
        advance = getattr(self._clock, "advance", None)
        if advance is not None:
            advance(dt)
        now = self._clock()
        self.apply_pending(now)
        max_delta = SERVO_MAX_SPEED * dt
        self.state.yaw = self._move(self.state.yaw, self.state.target_yaw, max_delta)
        self.state.pitch = self._move(self.state.pitch, self.state.target_pitch, max_delta)
        self.state.uptime_s = now - self._t0
        self._tick_lifecycle(now)

    @staticmethod
    def _move(current: float, target: float, max_delta: float) -> float:
        diff = target - current
        if abs(diff) <= max_delta:
            return target
        return current + math.copysign(max_delta, diff)

    def _active_bounds(self, axis: str) -> tuple[float, float]:
        """低电量时收窄执行行程；否则按机械行程内缩安全余量。"""
        if self._low_batt:
            return LOW_BATT_BOUNDS[axis]
        return _servo_bounds(YAW_LIMIT if axis == "yaw" else PITCH_LIMIT)

    # ---------- P2 灯效 / 情绪 / 事件 ----------

    def _touch_activity(self, now: float) -> None:
        """刷新用户互动时间（W9b：链路心跳不进来）。省电/卸力已删，无需唤醒。"""
        self._last_user = now

    def _emit_event(self, name: str, **payload: Any) -> None:
        evt = {"type": "event", "name": name, "t": round(self._clock(), 6)}
        evt.update(payload)
        self._events.append(evt)

    @_locked
    def drain_events(self) -> list[dict]:
        """取走待广播的上行事件帧（20Hz 推送循环调用）。"""
        evts, self._events = self._events, []
        return evts

    def _set_emotion(self, name: str, hold_s: float | None = None) -> bool:
        if name not in EMOTIONS:
            return False
        self.state.emotion = name
        self.state.pose_active = False   # P3: emotion/touch/imu 事件清除姿态覆盖（均经此入口）
        self._emotion_transient = name != "sleepy"
        if not self._emotion_transient:
            self._emotion_until = 0.0
        else:
            self._emotion_until = self._clock() + (EMOTION_TRANSIENT_S if hold_s is None else hold_s)
        if not self._rgb_user_override:
            self.state.rgb_preset = 5 if self.state.night else EMOTION_RGB[name]
        return True

    @_locked
    def set_emotion(self, name: str, hold_ms: Any = None) -> bool:
        """外部（测试/调试）触发一次表情，行为同 emotion 指令；hold_ms 可选（200..30000）。"""
        self._touch_activity(self._clock())
        return self._set_emotion(name, _hold_s_from_ms(hold_ms))

    @_locked
    def set_face_pose(self, params: Any) -> str | None:
        """P3 face_pose 帧：7 参数组设置姿态覆盖，None 清除；非法返回错误码。"""
        self._touch_activity(self._clock())
        if params is None:
            self.state.pose_active = False
            return None
        if (not isinstance(params, (list, tuple)) or len(params) != 7
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                       for v in params)):
            return "E_INVALID_TYPE"
        lo = (6, 1, 8, -8, 0, -10, -10)
        hi = (20, 20, 40, 8, 14, 10, 10)
        self._face_pose = [float(min(h, max(l, v))) for v, l, h in zip(params, lo, hi)]
        self.state.pose_active = True
        return None

    @_locked
    def set_face(self, on: Any) -> bool | None:
        """P4 人脸跟头开关（契约：on 布尔，其余拒绝）。"""
        if not isinstance(on, bool):
            return None
        self._last_user = self._clock()    # W9b: 开关跟踪 = 用户互动
        self._face_on = on
        self._target_until = None        # T3 互斥：face{on} 到达即退出目标角模式
        if self.state.motion in MOTION_ENGINE_MODES:
            return True                  # 运动引擎优先：模式不动（固件 motion_mode）
        self.state.motion = "face" if on else "idle"
        return True

    @_locked
    def set_volume(self, value: Any) -> str | None:
        """T3 音量绝对值 0..100，非整数就近取整；返回 None 或错误码。"""
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return "E_INVALID_TYPE"
        f = float(value)
        if not math.isfinite(f):
            return "E_NOT_FINITE"
        if f < VOLUME_MIN or f > VOLUME_MAX:
            return "E_OUT_OF_RANGE"
        self.state.volume = int(math.floor(f + 0.5))   # 与固件 std::lround 一致：0.5 向上取整
        self._touch_activity(self._clock())
        return None

    @_locked
    def set_face_target(self, yaw: Any, pitch: Any) -> str | None:
        """T3 绝对目标角：行程内整帧受理，500ms 无新帧交还控制权。

        返回 None 表示已受理；否则为错误码（整帧拒收，不得部分执行）。
        """
        for value in (yaw, pitch):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return "E_INVALID_TYPE"
            if not math.isfinite(float(value)):
                return "E_NOT_FINITE"
        yf, pf = float(yaw), float(pitch)
        if not self._in_range("yaw", yf):
            return "E_OUT_OF_RANGE"
        if not self._in_range("pitch", pf):
            return "E_OUT_OF_RANGE"
        if self.state.motion == "teach":
            # PROTOCOL P4 硬规 3：示教录制期不得接管。
            return "E_BAD_STATE"
        now = self._clock()
        self._touch_activity(now)
        self._manual_hold = False   # W9b: 视觉目标接管手动保持
        if self.state.mode == "safe":
            self.state.mode = "online"    # 与固件一致：目标帧解除 safe（心跳仍受 3.5s 约束）
        # 目标模式与 face{on} 互斥：先退出设备端跟头；motion 与固件一致报 face
        # （两者共用同一 VisionPid），PLAY/DANCE 期间只登记目标、动作仍优先。
        self._face_on = False
        self._target_until = now + FACE_TARGET_TIMEOUT_S
        ylo, yhi = self._active_bounds("yaw")
        plo, phi = self._active_bounds("pitch")
        self.state.target_yaw = min(max(yf, ylo), yhi)
        self.state.target_pitch = min(max(pf, plo), phi)
        if self.state.motion not in MOTION_ENGINE_MODES:
            self.state.motion = "face"
        return None

    def motion_command(self, cmd: Any) -> str:
        """P4 运动指令。返回 ok(模式变化) / unchanged(clear) / bad_state / unknown。"""
        r = self._motion_command_impl(cmd)
        if r == "ok":
            # W9b: AI/手势动作 = 用户互动，接管手动保持
            self._last_user = self._clock()
            self._manual_hold = False
        return r

    def _motion_command_impl(self, cmd: Any) -> str:
        if not isinstance(cmd, str):
            return "unknown"
        if cmd == "teach_start":
            if self.state.motion == "teach":
                return "bad_state"
            self.state.motion = "teach"
            self._motion_until = None
            self._teach_frames = 0
            return "ok"
        if cmd == "teach_stop":
            if self.state.motion != "teach":
                return "bad_state"
            self.state.motion = "idle"
            self._motion_until = None
            self._teach_frames = 12          # 模拟：录制完成必有轨迹
            return "ok"
        if cmd == "play":
            if self.state.motion != "idle" or self._teach_frames == 0:
                return "bad_state"
            self.state.motion = "play"
            # 固件 PLAY：轨迹播完 + kPlayTailUs(200ms) 后自回 IDLE（motion.cpp:194）
            span_s = max(self._teach_frames - 1, 1) / TEACH_SAMPLE_HZ
            self._motion_until = self._clock() + span_s + PLAY_TAIL_S
            return "ok"
        if cmd == "dance":
            if self.state.motion != "idle":
                return "bad_state"
            self.state.motion = "dance"
            # 固件 DANCE：kDanceLen x kDanceStepUs 播完自回 IDLE（motion.cpp:203/305），不加 settle
            self._motion_until = self._clock() + MOTION_LIFE_MS.get("dance", _FALLBACK_DANCE_LIFE_MS) / 1000.0
            return "ok"
        if cmd in GESTURE_CMDS:
            # W9 社交原语：一帧动作名即播，播完自回 idle（固件 motion.cpp:230）
            if self.state.motion != "idle":
                return "bad_state"
            self.state.motion = "gesture"
            self._motion_until = self._clock() + MOTION_LIFE_MS[cmd] / 1000.0
            return "ok"
        if cmd == "clear":
            if self.state.motion != "idle":
                return "bad_state"
            self._teach_frames = 0
            return "unchanged"
        if cmd == "stop":
            if self.state.motion == "idle":
                return "bad_state"
            self._face_on = False
            self._target_until = None
            self._motion_until = None
            self.state.motion = "idle"
            return "ok"
        return "unknown"

    def set_rgb(self, preset: Any, mode: Any = None) -> bool:
        """切灯效：接受 0..5 整数或 Web 字符串 id；mode:"follow" 回跟随情绪。

        灯效三态（PROTOCOL 2026-12-06）：手动 preset 即锁定（含 0=off），
        之后表情/触摸/摇晃/夜间都不再改动，直到显式 follow。
        """
        if isinstance(mode, str) and mode.strip().lower() == "follow":
            self._touch_activity(self._clock())
            self._rgb_user_override = False
            self.state.rgb_preset = 5 if self.state.night else EMOTION_RGB.get(self.state.emotion, 1)
            return True
        p = self._resolve_rgb(preset)
        if p is None:
            return False
        self._touch_activity(self._clock())
        self.state.rgb_preset = p
        self._rgb_user_override = True
        return True

    @staticmethod
    def _resolve_rgb(preset: Any) -> int | None:
        if isinstance(preset, bool):
            return None
        if isinstance(preset, int):
            return min(max(preset, 0), RGB_MAX)
        if isinstance(preset, float) and preset.is_integer():
            return min(max(int(preset), 0), RGB_MAX)
        if isinstance(preset, str):
            return RGB_BY_ID.get(preset.strip().lower())
        return None

    @_locked
    def set_config(self, night: Any = None, mute: Any = None) -> None:
        """深度夜间 / 静音配置，变更夜间态时上发 power 事件。"""
        self._touch_activity(self._clock())
        if isinstance(night, bool) and night != self.state.night:
            self.state.night = night
            if night:
                if not self._rgb_user_override:
                    self.state.rgb_preset = 5
            elif not self._rgb_user_override:
                self.state.rgb_preset = EMOTION_RGB.get(self.state.emotion, 1)
            self._emit_event("power", state="night_on" if night else "night_off")
        if isinstance(mute, bool):
            self.state.muted = mute

    @_locked
    def set_battery(self, pct: int) -> None:
        """注入电量；跌破 15% 只上发一次 battery_low。"""
        self.state.battery = int(pct)
        low = 0 <= self.state.battery < BATTERY_LOW_PCT
        if low and not self._low_batt:
            self._low_batt = True
            self._emit_event("power", state="battery_low")
        elif not low and self._low_batt:
            self._low_batt = False
        self._sync_low_batt_emotion()

    def _sync_low_batt_emotion(self) -> None:
        """W9：低电期间表情 sad 持续（蔫态），恢复后回 neutral；手动锁定/sleepy 不抢。"""
        if self._low_batt and not self._emotion_transient \
                and self.state.emotion not in ("sad", "sleepy"):
            self.state.emotion = "sad"
            if not self._rgb_user_override:
                self.state.rgb_preset = 5 if self.state.night else EMOTION_RGB["sad"]
        elif not self._low_batt and not self._emotion_transient and self.state.emotion == "sad":
            self.state.emotion = "neutral"
            if not self._rgb_user_override:
                self.state.rgb_preset = 5 if self.state.night else 1

    @_locked
    def simulate_touch(self, gesture: str = "Press") -> dict | None:
        """注入一次 Si12T 摸头手势，返回刚生成的 event 帧。

        W9：Press/Swipe* → 记录抚摸前表情 + happy 常驻（不超时）；
        Release → 恢复抚摸前表情（原生命周期语义）。
        """
        if gesture not in TOUCH_GESTURES:
            return None
        self._touch_activity(self._clock())
        self._manual_hold = False   # W9b: 触摸互动接管手动保持
        if gesture == "Release":
            self._petting = False
            self.state.emotion = self._pet_prev_emotion
            self._emotion_transient = False
            if not self._rgb_user_override:
                self.state.rgb_preset = 5 if self.state.night else EMOTION_RGB.get(self.state.emotion, 1)
        else:
            if not self._petting:
                self._pet_prev_emotion = self.state.emotion
            self._petting = True
            self.state.emotion = "happy"
            self._emotion_transient = False     # 抚摸期间不超时
            self.state.pose_active = False      # P3: touch 事件清除姿态覆盖
            if not self._rgb_user_override:
                self.state.rgb_preset = 5 if self.state.night else EMOTION_RGB["happy"]
        self._emit_event("touch", gesture=gesture)
        return self._events[-1]

    @_locked
    def simulate_shake(self) -> dict:
        """注入一次 BMI270 摇晃，返回刚生成的 event 帧。"""
        self._touch_activity(self._clock())
        self._manual_hold = False   # W9b: 摇晃互动接管手动保持
        self._set_emotion("dizzy", SHAKE_HOLD_S)
        self._emit_event("imu", event="shake")
        return self._events[-1]

    def _resting_mode(self, now: float) -> str:
        # 运动引擎收场后该报什么：跟头开关或目标角仍活跃 -> face，否则 idle（固件 motion_mode 优先级）。
        if self._face_on:
            return "face"
        if self._target_until is not None and now <= self._target_until:
            return "face"
        return "idle"

    def _tick_lifecycle(self, now: float) -> None:
        # 运动引擎驱动期间目标角保活不计时（固件 control.cpp:965 vision_.keep_target）
        if self.state.motion in MOTION_DRIVE_MODES and self._target_until is not None:
            self._target_until = now + FACE_TARGET_TIMEOUT_S
        # 播完自回 idle（固件 motion.cpp:194/203/230）：交还控制权，跟头/目标角仍活跃则回落 face。
        if (self._motion_until is not None and now >= self._motion_until
                and self.state.motion in MOTION_DRIVE_MODES):
            self._motion_until = None
            self.state.motion = self._resting_mode(now)
        # T3 目标角保活：超过 500ms 无新 face_target 交还控制权，位姿原地保持。
        if (self._target_until is not None and self.state.motion == "face"
                and now > self._target_until):
            self._target_until = None
            self._face_on = False
            self.state.target_yaw = self.state.yaw
            self.state.target_pitch = self.state.pitch
            self.state.motion = "idle"
        # 低电量：跌穿阈值只报一次，回升自动解除
        low = 0 <= self.state.battery < BATTERY_LOW_PCT
        if low and not self._low_batt:
            self._low_batt = True
            self._emit_event("power", state="battery_low")
        elif not low and self._low_batt:
            self._low_batt = False
        self._sync_low_batt_emotion()
        # 表情生命周期：瞬态按分级时长回落 neutral（轻触 1.4s / 抚摸 2.2s / 摇晃 3.0s /
        # emotion 指令缺省 4.5s 或 hold_ms）。空闲不再自动转 sleepy（2026-12-07 老板裁决）。
        if self._emotion_transient and now > self._emotion_until:
            self.state.emotion = "neutral"
            self._emotion_transient = False
            if not self._rgb_user_override:
                self.state.rgb_preset = 5 if self.state.night else 1

    # ---------- 心跳与连接 ----------

    @_locked
    def attach(self, client_id: str) -> str:
        """返回该连接的角色：controller 或 observer。"""
        self._clients.add(client_id)
        now = self._clock()
        self.state.last_client_seen = now
        if self.state.controller is None:
            self.state.controller = client_id
            self.state.mode = "online"
            return "controller"
        return "observer"

    @_locked
    def detach(self, client_id: str) -> None:
        self._clients.discard(client_id)
        if self.state.controller == client_id:
            self.state.controller = next(iter(self._clients), None)

    @_locked
    def heartbeat(self, now: float) -> None:
        self.state.last_client_seen = now
        if self.state.mode == "safe":
            self.state.mode = "online"

    @_locked
    def check_heartbeat(self, now: float) -> bool:
        """超时则进安全态：目标锁到当前角度（保持），不主动回中，避免突然甩头。"""
        if not self._clients:
            return False
        if now - self.state.last_client_seen <= HEARTBEAT_TIMEOUT:
            return False
        if self.state.mode == "safe":
            return False
        self.state.mode = "safe"
        self.state.target_yaw = self.state.yaw
        self.state.target_pitch = self.state.pitch
        self.stats.safe_entries += 1
        self.stats.heartbeat_timeouts += 1
        return True

    @_locked
    def snapshot(self, now: float) -> dict:
        return {
            "type": "state",
            "t": round(now, 6),
            "yaw": round(self.state.yaw, 3),
            "pitch": round(self.state.pitch, 3),
            "target_yaw": round(self.state.target_yaw, 3),
            "target_pitch": round(self.state.target_pitch, 3),
            "battery": self.state.battery,
            "charging": self.state.charging,
            "mode": self.state.mode,
            "controller": self.state.controller,
            "emotion": self.state.emotion,
            "pose_active": self.state.pose_active,
            "motion": self.state.motion,
            "rgb_preset": self.state.rgb_preset,
            "rgb_mode": ("follow" if not self._rgb_user_override
                         else ("off" if self.state.rgb_preset == 0 else "manual")),
            "night": self.state.night,
            "muted": self.state.muted,
            "volume": self.state.volume,
            "fw": FW_VERSION,
        }

    def hello(self, role: str) -> dict:
        return {
            "type": "hello",
            "fw": FW_VERSION,
            "role": role,
            "limits": {
                "yaw": list(YAW_LIMIT),
                "pitch": list(PITCH_LIMIT),
                "safe_margin": SAFE_MARGIN_DEG,
            },
            "cmd_max_hz": CMD_MAX_HZ,
            "heartbeat_timeout": HEARTBEAT_TIMEOUT,
            "caps": ["rgb", "emotion", "night", "motion", "face", "volume", "face_target", "face_pose"],
        }


class SimServer:
    """把设备包装成 WS 服务 + 串口线协议。"""

    def __init__(self, device: StackChanDevice | None = None) -> None:
        self.device = device or StackChanDevice()
        self._seq = 0
        self._ws_clients: dict[str, Any] = {}
        self._serial_writers: dict[str, Any] = {}
        self._tasks: list[asyncio.Task] = []
        self._shutdown = asyncio.Event()

    async def start(self, ws_port: int = 0, serial_port: int = 0):
        import websockets

        self._ws_server = await websockets.serve(self._handle_ws, "127.0.0.1", ws_port)
        self.ws_port = self._ws_server.sockets[0].getsockname()[1]
        self._serial_server = await asyncio.start_server(self._handle_serial, "127.0.0.1", serial_port)
        self.serial_port = self._serial_server.sockets[0].getsockname()[1]
        self._stop_physics = threading.Event()
        self._physics = threading.Thread(target=self._physics_thread, daemon=True)
        self._physics.start()
        self._tasks.append(asyncio.create_task(self._push_loop()))
        return self

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        self._stop_physics.set()
        self._physics.join(timeout=2)
        self._ws_server.close()
        await self._ws_server.wait_closed()
        self._serial_server.close()
        await self._serial_server.wait_closed()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def _physics_thread(self) -> None:
        """物理步进放独立线程：网络洪泛时也不能被事件循环饿死。"""
        last = time.monotonic()
        while not self._stop_physics.wait(1.0 / PHYSICS_TICK_HZ):
            now = time.monotonic()
            dt = min(now - last, 0.05)
            last = now
            self.device.step(dt)
            self.device.check_heartbeat(now)

    async def _push_loop(self) -> None:
        while True:
            await asyncio.sleep(1.0 / STATE_PUSH_HZ)
            # 设备主动上行事件（触摸/摇晃/省电/夜间），广播给所有链路，observer 也收
            for evt in self.device.drain_events():
                line = (json.dumps(evt) + "\n").encode()
                for ws in list(self._ws_clients.values()):
                    try:
                        await ws.send(json.dumps(evt))
                    except Exception:
                        pass
                for w in list(self._serial_writers.values()):
                    try:
                        w.write(line)
                        await w.drain()
                    except Exception:
                        pass
            if not self._ws_clients and not self._serial_writers:
                continue
            msg = json.dumps(self.device.snapshot(time.monotonic()))
            for ws in list(self._ws_clients.values()):
                try:
                    await ws.send(msg)
                except Exception:
                    pass
            line = (msg + '\n').encode()
            for writer in list(self._serial_writers.values()):
                try:
                    writer.write(line)
                    await writer.drain()
                except (ConnectionError, OSError):
                    writer.close()

    async def _handle_ws(self, websocket) -> None:
        self._seq += 1
        cid = f"c{self._seq}"
        self._ws_clients[cid] = websocket
        role = self.device.attach(cid)
        try:
            await websocket.send(json.dumps(self.device.hello(role)))
            async for raw in websocket:
                await websocket.send(json.dumps(self._on_message(cid, raw)))
        except Exception:
            pass
        finally:
            self._ws_clients.pop(cid, None)
            self.device.detach(cid)

    async def _handle_serial(self, reader, writer) -> None:
        cid = f"serial{self._seq}"
        self._seq += 1
        role = self.device.attach(cid)
        self._serial_writers[cid] = writer
        try:
            # PROTOCOL「hello=连接后首帧」：真固件串口链路会主动推，模拟器必须一致，
            # 否则后台拿不到 device_hello.caps，P3 语音的 emotion 门控永远为空。
            writer.write((json.dumps(self.device.hello(role)) + "\n").encode())
            await writer.drain()
            while True:
                line = await reader.readline()
                if not line:
                    break
                writer.write((json.dumps(self._on_message(cid, line)) + "\n").encode())
                await writer.drain()
        except Exception:
            pass
        finally:
            self._serial_writers.pop(cid, None)
            self.device.detach(cid)
            writer.close()

    def _on_message(self, cid: str, raw: bytes | str) -> dict:
        now = time.monotonic()
        try:
            msg = json.loads(raw)
        except Exception:
            return {"type": "error", "code": "E_BAD_JSON"}
        if not isinstance(msg, dict):
            return {"type": "error", "code": "E_BAD_JSON"}
        kind = msg.get("type")
        if kind == "cmd":
            self.device.heartbeat(now)
            ok, resp = self.device.submit(cid, msg.get("yaw"), msg.get("pitch"), msg.get("id"),
                                          center=msg.get("center"))
            if ok:
                resp["rx_t"] = now
            resp["t"] = now
            return resp
        if kind == "ping":
            self.device.heartbeat(now)
            return {"type": "pong", "t": msg.get("t"), "rx_t": now}
        if kind == "state_req":
            return self.device.snapshot(now)
        if kind in ("rgb", "led"):
            # 兼容两种消息名与整数/字符串 preset，与固件一致
            self.device.heartbeat(now)
            self.device.set_rgb(msg.get("preset"), mode=msg.get("mode"))
            return self.device.snapshot(now)
        if kind == "emotion":
            self.device.heartbeat(now)
            name = msg.get("name")
            if isinstance(name, str):
                self.device.set_emotion(name, msg.get("hold_ms"))
            return self.device.snapshot(now)
        if kind == "face_pose":
            self.device.heartbeat(now)
            code = self.device.set_face_pose(msg.get("params"))
            if code:
                return {"type": "error", "code": code}
            return self.device.snapshot(now)
        if kind == "face":
            r = self.device.set_face(msg.get("on"))
            if r is None:
                return {"type": "error", "code": "E_INVALID_TYPE"}
            return self.device.snapshot(now)
        if kind == "volume":
            code = self.device.set_volume(msg.get("value"))
            if code:
                return {"type": "error", "code": code}
            return self.device.snapshot(now)
        if kind == "face_target":
            code = self.device.set_face_target(msg.get("yaw"), msg.get("pitch"))
            if code:
                return {"type": "error", "code": code}
            return self.device.snapshot(now)
        if kind == "motion":
            r = self.device.motion_command(msg.get("cmd"))
            if r == "bad_state":
                return {"type": "error", "code": "E_BAD_STATE"}
            if r == "unknown":
                return {"type": "error", "code": "E_UNKNOWN_TYPE"}
            if r == "ok":
                self.device._emit_event("motion", mode=self.device.state.motion)
            return self.device.snapshot(now)
        if kind == "config":
            self.device.heartbeat(now)
            self.device.set_config(msg.get("night"), msg.get("mute"))
            return self.device.snapshot(now)
        if kind == "sim_inject":
            # 仅测试用控制口：注入设备侧事件，驱动端到端用户旅程（摸头/摇晃/电量）。
            # 与浏览器各自独立：注入端只是 observer，不会抢 controller。
            self.device.heartbeat(now)
            action = msg.get("action")
            if action == "touch":
                gesture = str(msg.get("gesture", "Press"))
                evt = self.device.simulate_touch(gesture)
                if evt is None:
                    return {"type": "error", "code": "E_BAD_GESTURE", "got": gesture}
                return evt
            if action == "shake":
                return self.device.simulate_shake()
            if action == "battery":
                self.device.set_battery(int(msg.get("pct", 100)))
                return self.device.snapshot(now)
            return {"type": "error", "code": "E_UNKNOWN_ACTION", "got": str(action)}
        return {"type": "error", "code": "E_UNKNOWN_TYPE", "got": str(kind)}


#!/usr/bin/env python
async def _main() -> None:
    ap = argparse.ArgumentParser(description="StackChan 虚拟硬件模拟器")
    ap.add_argument("--ws-port", type=int, default=8765)
    ap.add_argument("--serial-port", type=int, default=8766)
    ap.add_argument("--duration", type=float, default=0, help="0 表示一直运行")
    args = ap.parse_args()
    server = await SimServer().start(args.ws_port, args.serial_port)
    print(f"ws://127.0.0.1:{server.ws_port}  serial tcp://127.0.0.1:{server.serial_port}", flush=True)
    try:
        if args.duration:
            await asyncio.sleep(args.duration)
        else:
            await asyncio.Event().wait()
    finally:
        await server.stop()


if __name__ == "__main__":
    asyncio.run(_main())
