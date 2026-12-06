# -*- coding: utf-8 -*-
"""intent_scheduler — N73 意图序列调度器（纯逻辑；时钟与效应器全部注入）。

契约：tests/PROTOCOL.md「动作注册表与意图协议（N65/N66/N71）」是唯一真源，
SDD-04 §5 N73 补齐执行调度。本模块只做序列编排，不新增帧类型；intent 是
后端内部结构，绝不上线。

下发通道（写死，全部复用既有帧）::

    gesture -> send_motion(name)            motion 帧 cmd name 枚举
    look    -> send_cmd(yaw, pitch, dps)    cmd 帧：绝对方向角；到位后保持注视不回中
    nudge   -> send_cmd(yaw, pitch, dps)    cmd 帧：相对偏移由后端折算成绝对目标，
                                            固件软限位钳制（cmd 帧只有 yaw/pitch/center）
    speak   -> send_speak(text)             与步开始同 tick（容差 ±200ms）

单步时间模型（写死；duration/settle 只读 protocol/actions.v1.json）::

    t0                          t0+duration_ms        t0+max(2*duration_ms, 2000)
    |---- 动作执行 / 移动 ------|---- 到位兜底 / 宽限 --|
    发 speak + 指令             到点查 state：误差 <=2° 即推进
                                未到位：继续等，到硬超时记该步失败后强制推进
    上一步结束 + settle_ms = 下一步开始（落位间隔，免得两段动作连成一坨）

推进策略 = 定时推进为主 + 到位确认兜底：推进只由时钟到点触发，state 只用来
确认「已到位」；state 通道不可用时按时间推进——禁止把完成确认当唯一推进条件
（读数噪音会卡死整条序列）。

状态机::

    idle --start--> running --全部步成功--> done
                          |-- 用户合法 cmd --> aborted(user_cmd)
                          |-- 连续 2 步失败 --> aborted(consecutive_failures)

aborted 一律不排队、不恢复（人类优先）；连续失败中止时额外回 neutral
(0°, 45°, 25°/s，return 档)，不重试。抢占中止**不**回 neutral：用户指令本身
就是新的目标，再回正会跟用户抢方向盘。

边界（写死，超限整体拒绝而不是截断）：最大步数 6；总时长 <=30s（Σ duration+
settle）；单步超时 max(2*duration_ms, 2000ms)。为什么拒绝而不是截断：静默截断
会让上层以为「说全了但只做了一半」，把契约冲突吞进调度器；拒绝则把超限原因
交回意图生成侧重写（N72 的「丢非法项、其余照行」只作用于单步，不作用于整条
序列的边界）。

失败语义：单步失败（硬超时未到位 / 派发抛异常）跳过继续；连续 2 步失败整条
中止。未知动作、非法参数（未知方向/未知副词档）在 validate 阶段丢步并留
warnings，不假装执行，也不计入运行期失败计数（它们根本没下发）。
"""
from __future__ import annotations

import json
import math
from pathlib import Path

INTENT_VERSION = 1
MAX_STEPS = 6
MAX_TOTAL_MS = 30_000
MIN_STEP_TIMEOUT_MS = 2_000
ARRIVE_TOLERANCE_DEG = 2.0
SPEAK_ALIGN_TOLERANCE_MS = 200        # 契约定值；真机可收窄至 100ms，禁放宽 >300ms
PRIMITIVE_DPS = 40.0                  # look 环视档 40°/s；nudge 同档，避免微调变甩头
NEUTRAL_YAW, NEUTRAL_PITCH, NEUTRAL_DPS = 0.0, 45.0, 25.0   # return 档回正

_PRIMITIVES = ("look", "nudge")

DEFAULT_REGISTRY = Path(__file__).resolve().parents[1] / "protocol" / "actions.v1.json"


def load_registry(path=None) -> dict:
    """读动作注册表（单一真源）；本模块不缓存第二份，构造时现读。"""
    p = Path(path) if path is not None else DEFAULT_REGISTRY
    return json.loads(p.read_text(encoding="utf-8"))


def _finite(v, fallback):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return fallback
    return f if math.isfinite(f) else fallback


class IntentScheduler:
    """意图序列调度器：定时推进 + 到位兜底；单写者，抢占即中止不排队。"""

    def __init__(self, *, now_ms, send_motion, send_cmd,
                 send_speak=None, get_state=None,
                 registry=None, registry_path=None):
        if now_ms is None or send_motion is None or send_cmd is None:
            raise ValueError("IntentScheduler 需要 now_ms / send_motion / send_cmd")
        self._now_ms = now_ms
        self._send_motion = send_motion
        self._send_cmd = send_cmd
        self._send_speak = send_speak
        self._get_state = get_state

        data = registry if registry is not None else load_registry(registry_path)
        self.intent_version = int(_finite(data.get("intent_version", INTENT_VERSION),
                                           INTENT_VERSION))
        self._actions = {a["name"]: a for a in data.get("actions", [])
                         if isinstance(a, dict) and "name" in a}
        self._directions = data.get("directions") or {}
        self._degrees = {k: int(_finite(v, 0))
                         for k, v in (data.get("degrees") or {}).items()}

        self.state = "idle"
        self.abort_reason = None                 # "user_cmd" / "consecutive_failures"
        self.last_error = None                   # 最近一次整体拒绝的原因
        self.plan = []                           # 编译后的可执行步（供上层观察/网页面板）
        self.warnings = []                       # 丢步原因等非致命提示
        self.dropped = []                        # [{"index", "reason"}]
        self.step_index = None
        self.done_at_ms = None
        self.aborted_at_ms = None
        self._idx = 0
        self._pending_start = None               # 下一步开跑时刻；None=有步在跑
        self._fail_streak = 0
        self._last_pose = (NEUTRAL_YAW, NEUTRAL_PITCH)

    # ---------- 入口校验 ----------

    def validate(self, intent):
        """校验 intent；返回 (ok, err)。整体边界越界即拒，不做截断。"""
        self.warnings = []
        self.dropped = []
        plan, errors, warnings = self._compile(intent)
        self.warnings = warnings
        if errors:
            self.plan = []
            self.last_error = errors[0]
            return False, errors[0]
        self.plan = plan
        self.last_error = None
        return True, None

    def start(self, intent):
        """校验并立即启动第一步；返回 (ok, err)。进行中拒绝启动（不排队）。"""
        if self.state == "running":
            return False, "序列进行中：先 on_user_cmd() 中止或等其结束（不排队）"
        ok, err = self.validate(intent)
        if not ok:
            return False, err
        self.state = "running"
        self.abort_reason = None
        self.last_error = None
        self.done_at_ms = None
        self.aborted_at_ms = None
        self._idx = 0
        self._fail_streak = 0
        self._pending_start = self._now()
        self._drive(self._pending_start)
        return True, None

    def on_user_cmd(self):
        """抢占钩子：序列进行中收到用户合法 cmd -> 立即中止，不排队不恢复。"""
        if self.state != "running":
            return False
        self._abort("user_cmd", self._now())
        return True

    # ---------- 推进 ----------

    def tick(self):
        """定时回调：到点推进；返回当前状态。idle/aborted/done 为空操作。"""
        if self.state != "running":
            return self.state
        now = self._now()
        self._poll_step(now)
        self._drive(now)
        return self.state

    @property
    def next_deadline_ms(self):
        """下一次需要 tick 的时刻（供上层排定时器）；非 running 返回 None。"""
        if self.state != "running":
            return None
        if self._pending_start is not None:
            return self._pending_start
        st = self.plan[self._idx]
        if self._now() >= st["deadline_ms"]:
            return st["fail_at_ms"]
        return st["deadline_ms"]

    @property
    def fail_streak(self):
        return self._fail_streak

    # ---------- 内部：步进 ----------

    def _poll_step(self, now):
        """到点结算当前步：到位即推进；未到位等到硬超时记失败后强制推进。"""
        if self._pending_start is not None:      # 正在等 settle，无进行中步
            return
        st = self.plan[self._idx]
        if now < st["deadline_ms"]:
            return
        if self._arrived(st):
            self._finish_step(now, True)
        elif now >= st["fail_at_ms"]:
            self._finish_step(now, False)

    def _drive(self, now):
        """在到点的时刻起步；派发即失败时结算后继续下一步。"""
        guard = 0
        while self.state == "running" and guard <= MAX_STEPS + 1:
            guard += 1
            if self._pending_start is None or now < self._pending_start:
                return
            self._pending_start = None
            if self._begin_step(self._idx, now):
                return
            self._finish_step(now, False)

    def _begin_step(self, index, now):
        """下发一步（speak 与指令同 tick）；返回是否成功派发。"""
        st = self.plan[index]
        self.step_index = index
        st["start_ms"] = now
        st["deadline_ms"] = now + st["duration_ms"]
        st["fail_at_ms"] = now + st["timeout_ms"]
        st["ok"] = None
        target = None
        if st["type"] in _PRIMITIVES:
            target = self._resolve_target(st)
            if target is None:
                st["error"] = "bad target"
                return False
        if st["speak"] is not None:
            self._emit_speak(st["speak"])
        try:
            if st["type"] == "gesture":
                self._send_motion(st["action"])
            else:
                st["target"] = target
                self._send_cmd(target[0], target[1], PRIMITIVE_DPS)
                self._last_pose = target
        except Exception:                        # 效应器拒绝/串口断 -> 该步失败
            st["error"] = "dispatch"
            return False
        return True

    def _finish_step(self, now, ok):
        st = self.plan[self._idx]
        st["ok"] = ok
        st["end_ms"] = now
        if ok:
            self._fail_streak = 0
        else:
            self._fail_streak += 1
        if self._fail_streak >= 2:
            self._abort("consecutive_failures", now)
            return
        if self._idx + 1 >= len(self.plan):
            self.state = "done"
            self.done_at_ms = now
            return
        self._idx += 1
        self._pending_start = now + st["settle_ms"]

    def _abort(self, reason, now):
        self.state = "aborted"
        self.abort_reason = reason
        self.aborted_at_ms = now
        self._pending_start = None
        if reason == "consecutive_failures":
            self._send_neutral()

    def _send_neutral(self):
        try:
            self._send_cmd(NEUTRAL_YAW, NEUTRAL_PITCH, NEUTRAL_DPS)
            self._last_pose = (NEUTRAL_YAW, NEUTRAL_PITCH)
        except Exception:
            self.warnings.append("neutral 回正下发失败")

    def _emit_speak(self, text):
        if self._send_speak is None:
            return
        try:
            self._send_speak(text)               # speak 不是步进条件，失败不记步失败
        except Exception:
            self.warnings.append("speak 下发失败：%r" % (text,))

    # ---------- 内部：位姿 ----------

    def _known_pose(self):
        """当前位姿：state 优先，其次最近一次 cmd 目标（无历史则中位）。"""
        pose = self._state()
        if pose is not None:
            return pose
        return self._last_pose

    def _state(self):
        if self._get_state is None:
            return None
        try:
            raw = self._get_state()
        except Exception:
            return None
        if isinstance(raw, dict):
            yaw, pitch = raw.get("yaw"), raw.get("pitch")
        elif isinstance(raw, (tuple, list)) and len(raw) >= 2:
            yaw, pitch = raw[0], raw[1]
        else:
            return None
        y, p = _finite(yaw, None), _finite(pitch, None)
        if y is None or p is None:
            return None
        self._last_pose = (y, p)
        return (y, p)

    def _resolve_target(self, st):
        """look=绝对方向角；nudge=当前位姿 + 副词档偏移（绝对目标下发）。"""
        d = self._directions.get(st["direction"])
        if not isinstance(d, dict):
            return None
        base = self._known_pose()
        if st["type"] == "look":
            yaw = d.get("yaw")
            pitch = d.get("pitch")
            y = base[0] if yaw is None else _finite(yaw, base[0])
            p = base[1] if pitch is None else _finite(pitch, base[1])
            return (y, p)
        vec = d.get("nudge")
        if not isinstance(vec, (tuple, list)) or len(vec) < 2:
            return None
        deg = float(self._degrees.get(st["degree"], 0))
        return (base[0] + deg * float(vec[0]), base[1] + deg * float(vec[1]))

    def _arrived(self, st):
        """到位判定：无角度目标（gesture）或 state 不可用一律按时间推进。"""
        if st["type"] not in _PRIMITIVES:
            return True
        target = st.get("target")
        if target is None:
            return True
        pose = self._state()
        if pose is None:
            return True
        dy = pose[0] - target[0]
        dp = pose[1] - target[1]
        return math.hypot(dy, dp) <= ARRIVE_TOLERANCE_DEG

    def _now(self):
        return _finite(self._now_ms(), 0.0)

    # ---------- 内部：编译 ----------

    def _compile(self, intent):
        errors, warnings, plan = [], [], []
        if not isinstance(intent, dict):
            errors.append("intent 必须是对象")
            return plan, errors, warnings
        ver = intent.get("intent_version")
        if ver != self.intent_version:
            errors.append("intent_version 必须为 %d（与注册表联动），实际 %r"
                          % (self.intent_version, ver))
            return plan, errors, warnings
        steps = intent.get("steps")
        if not isinstance(steps, list) or not steps:
            errors.append("steps 必须是非空数组")
            return plan, errors, warnings
        if len(steps) > MAX_STEPS:
            errors.append("步数 %d 超过上限 %d：整体拒绝（不截断）"
                          % (len(steps), MAX_STEPS))
            return plan, errors, warnings
        for index, raw in enumerate(steps):
            step, why = self._compile_step(index, raw)
            if step is None:
                warnings.append("第 %d 步丢弃：%s" % (index + 1, why))
                self.dropped.append({"index": index, "reason": why})
                continue
            plan.append(step)
        if not plan:
            errors.append("没有可执行步：全部步被丢弃（未知动作/非法参数）")
            return plan, errors, warnings
        total = sum(s["duration_ms"] + s["settle_ms"] for s in plan)
        if total > MAX_TOTAL_MS:
            errors.append("序列总时长 %dms 超过上限 %dms：整体拒绝（不截断）"
                          % (total, MAX_TOTAL_MS))
            return plan, errors, warnings
        return plan, errors, warnings

    def _compile_step(self, index, raw):
        if not isinstance(raw, dict):
            return None, "步必须是对象"
        name = raw.get("action")
        spec = self._actions.get(name) if isinstance(name, str) else None
        if spec is None:
            return None, "未知动作 %r（注册表无此 name）" % (name,)
        atype = spec.get("type")
        if atype not in ("gesture",) + _PRIMITIVES:
            return None, "动作 %r 类型 %r 不受调度器支持" % (name, atype)
        args = raw.get("args")
        if not isinstance(args, dict):
            args = {}
        speak = raw.get("speak")
        if isinstance(speak, str):
            speak = speak.strip() or None
        else:
            speak = None                         # 非字符串 speak 忽略，不拖累动作
        direction = degree = None
        allowed = (spec.get("params") or {}).get("direction") or []
        if atype == "look":
            direction = args.get("direction")
            if direction not in allowed or direction not in self._directions:
                return None, "look 的 direction %r 不在注册表词表" % (direction,)
        elif atype == "nudge":
            direction = args.get("direction")
            if direction not in allowed or direction not in self._directions:
                return None, "nudge 的 direction %r 不在注册表词表" % (direction,)
            degree = args.get("degree", "正常")
            if degree not in self._degrees:
                return None, "nudge 的 degree %r 不在 %s" % (degree, tuple(self._degrees))
        duration = int(max(0, _finite(spec.get("duration_ms"), 0)))
        settle = int(max(0, _finite(spec.get("settle_ms"), 0)))
        return {
            "index": index,
            "action": name,
            "type": atype,
            "duration_ms": duration,
            "settle_ms": settle,
            "timeout_ms": max(2 * duration, MIN_STEP_TIMEOUT_MS),
            "speak": speak,
            "direction": direction,
            "degree": degree,
            "target": None,
            "start_ms": None,
            "deadline_ms": None,
            "fail_at_ms": None,
            "ok": None,
        }, None
