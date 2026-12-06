# -*- coding: utf-8 -*-
"""N73 意图序列调度器：假时钟驱动的时序 / 失败 / 抢占 / 边界用例。

契约：tests/PROTOCOL.md「动作注册表与意图协议（N65/N66/N71）」+ SDD-04 §5 N73。
纯逻辑用例：时钟与效应器全部注入，不碰硬件 / 服务器 / 网络。
时刻断言按注册表写死：look 900+400、nudge 700+300、nod 760+200、tilt 1420+200。
运行：py -3.12 -m pytest tests/test_intent_scheduler.py -q
"""
from __future__ import annotations

import copy
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

intent_scheduler = pytest.importorskip("intent_scheduler")

IntentScheduler = intent_scheduler.IntentScheduler


class Harness:
    """假时钟 + 效应器记录器：所有下发都落在 calls 里，供时序断言。"""

    def __init__(self, registry=None):
        self.t = 0.0
        self.pose = (0.0, 45.0)
        self.pose_available = True
        self.calls = []
        self.motion_raises = False
        self.cmd_raises = False
        kw = {"registry": registry} if registry is not None else {}
        self.s = IntentScheduler(
            now_ms=self._now,
            send_motion=self._motion,
            send_cmd=self._cmd,
            send_speak=self._speak,
            get_state=self._state,
            **kw,
        )

    def _now(self):
        return self.t

    def _motion(self, name):
        if self.motion_raises:
            raise RuntimeError("motion dispatch failed")
        self.calls.append(("motion", name, self.t))

    def _cmd(self, yaw, pitch, dps):
        if self.cmd_raises:
            raise RuntimeError("cmd dispatch failed")
        self.calls.append(("cmd", (yaw, pitch, dps), self.t))

    def _speak(self, text):
        self.calls.append(("speak", text, self.t))

    def _state(self):
        return self.pose if self.pose_available else None

    def tick_at(self, t):
        self.t = t
        return self.s.tick()

    def kinds(self):
        return [c[0] for c in self.calls]


def intent(*steps, **extra):
    body = {"intent_version": 1, "steps": list(steps)}
    body.update(extra)
    return body


def look(direction):
    return {"action": "look", "args": {"direction": direction}}


def gesture(name, speak=None):
    step = {"action": name}
    if speak is not None:
        step["speak"] = speak
    return step


def _registry_with(extra_actions):
    data = copy.deepcopy(intent_scheduler.load_registry())
    data["actions"] = list(data["actions"]) + list(extra_actions)
    return data


# ---------- 顺序与时刻 ----------

def test_multi_step_order_and_timing():
    h = Harness()
    ok, err = h.s.start(intent(look("right"), gesture("nod", "嗯"), look("center")))
    assert (ok, err) == (True, None)
    assert h.s.state == "running"
    assert h.calls == [("cmd", (30.0, 45.0, 40.0), 0.0)]
    assert h.s.next_deadline_ms == 900.0        # 上层按此排定时器

    # 定时推进为主：已到位但没到点，不提前推进
    h.pose = (30.0, 45.0)
    assert h.tick_at(899) == "running"
    assert len(h.calls) == 1

    # 到点 + 到位 <=2° -> 推进；再等 settle 400 才发下一步
    assert h.tick_at(900) == "running"
    assert len(h.calls) == 1
    assert h.s.next_deadline_ms == 1300.0       # 上一步结束 + settle 400
    h.tick_at(1299)
    assert len(h.calls) == 1
    h.tick_at(1300)
    assert h.calls[-2:] == [("speak", "嗯", 1300.0), ("motion", "nod", 1300.0)]

    # gesture 无角度目标 -> 纯定时（nod 760ms 后推进，settle 200）
    h.tick_at(2059)
    assert len(h.calls) == 3
    h.tick_at(2060)
    assert h.s.state == "running"
    assert len(h.calls) == 3

    h.tick_at(2260)
    assert h.calls[-1] == ("cmd", (0.0, 45.0, 40.0), 2260.0)
    h.pose = (0.0, 45.0)
    assert h.tick_at(3160) == "done"
    assert h.s.next_deadline_ms is None         # 非 running 不再排定时器
    assert h.kinds() == ["cmd", "speak", "motion", "cmd"]
    assert [c[2] for c in h.calls] == [0.0, 1300.0, 1300.0, 2260.0]


def test_step_duration_and_settle_from_registry():
    h = Harness()
    ok, err = h.s.validate(intent(look("right"),
                                 {"action": "nudge", "args": {"direction": "left"}}))
    assert ok, err
    p0, p1 = h.s.plan
    assert (p0["duration_ms"], p0["settle_ms"]) == (900, 400)
    assert (p1["duration_ms"], p1["settle_ms"]) == (700, 300)


def test_step_timeout_formula():
    h = Harness()
    ok, err = h.s.validate(intent({"action": "nod"}, look("right"),
                                 {"action": "scan"}, {"action": "tilt"}))
    assert ok, err
    assert [s["timeout_ms"] for s in h.s.plan] == [2000, 2000, 6000, 2840]
    assert h.s.plan[1]["timeout_ms"] == max(2 * 900, 2000)
    assert h.s.plan[2]["timeout_ms"] == 2 * 3000


# ---------- 容错：丢步 / 拒整体 ----------

def test_unknown_action_dropped_and_continue():
    h = Harness()
    ok, err = h.s.validate(intent(gesture("nod"), {"action": "wiggle"}, gesture("nod")))
    assert ok, err
    assert [s["action"] for s in h.s.plan] == ["nod", "nod"]
    assert h.s.dropped and h.s.dropped[0]["index"] == 1
    assert any("wiggle" in w for w in h.s.warnings)

    ok, err = h.s.start(intent(gesture("nod"), {"action": "wiggle"}))
    assert ok, err
    assert h.calls == [("motion", "nod", 0.0)]
    assert h.tick_at(760) == "done"
    assert [c[1] for c in h.calls if c[0] == "motion"] == ["nod"]


def test_invalid_args_dropped():
    h = Harness()
    ok, err = h.s.validate(intent(
        {"action": "look", "args": {"direction": "north"}},
        {"action": "nudge", "args": {"direction": "left", "degree": "巨幅"}},
        gesture("nod"),
    ))
    assert ok, err
    assert [s["action"] for s in h.s.plan] == ["nod"]
    assert len(h.s.dropped) == 2


def test_all_steps_dropped_rejected():
    h = Harness()
    ok, err = h.s.validate(intent({"action": "nope"}))
    assert ok is False
    assert "没有可执行步" in err
    ok2, err2 = h.s.start(intent({"action": "nope"}))
    assert ok2 is False
    assert h.s.state == "idle"
    assert h.calls == []


def test_reject_too_many_steps():
    h = Harness()
    bad = intent(*[gesture("nod")] * 7)
    ok, err = h.s.validate(bad)
    assert ok is False
    assert "步数" in err and "6" in err
    assert h.s.state == "idle"
    assert h.s.start(bad) == (False, err)
    assert h.calls == []


def test_reject_total_over_30s():
    reg = _registry_with([{"name": "long_hold", "type": "gesture", "label": "长等待",
                           "duration_ms": 5000, "settle_ms": 200}])
    h = Harness(registry=reg)
    five = intent(*[gesture("long_hold")] * 5)          # 5*(5000+200)=26000 <= 30s
    assert h.s.validate(five)[0] is True
    six = intent(*[gesture("long_hold")] * 6)           # 6*5200=31200 > 30s
    ok, err = h.s.validate(six)
    assert ok is False
    assert "总时长" in err and "30" in err
    assert h.s.start(six)[0] is False
    assert h.s.state == "idle"
    assert h.calls == []


def test_bad_intent_version_rejected():
    h = Harness()
    ok, err = h.s.validate({"intent_version": 2, "steps": [gesture("nod")]})
    assert ok is False and "intent_version" in err
    ok2, err2 = h.s.validate({"steps": [gesture("nod")]})
    assert ok2 is False and "intent_version" in err2


def test_unknown_fields_ignored():
    h = Harness()
    it = intent({"action": "nod", "args": {}, "mood": "happy", "id": 7},
                trace="abc", model="m3")
    ok, err = h.s.validate(it)
    assert ok, err
    assert [s["action"] for s in h.s.plan] == ["nod"]
    assert h.s.start(it)[0] is True
    assert h.calls == [("motion", "nod", 0.0)]


# ---------- 失败语义 ----------

def test_look_not_arrived_fails_at_hard_timeout_then_continues():
    h = Harness()
    h.s.start(intent(look("right"), gesture("nod")))
    h.pose = (0.0, 45.0)                    # 永远差 30°，落脚不到
    h.tick_at(900)                          # 到点查 state：未到位 -> 继续等
    assert len(h.calls) == 1
    h.tick_at(1999)                         # 硬超时 max(2*900,2000)=2000 前不判失败
    assert len(h.calls) == 1 and h.s.state == "running"
    h.tick_at(2000)                         # 超时 -> 该步失败，强制推进（settle 400）
    assert h.s.plan[0]["ok"] is False
    assert h.s.state == "running"
    h.tick_at(2400)
    assert h.calls[-1] == ("motion", "nod", 2400.0)
    assert h.tick_at(3160) == "done"
    assert [c[0] for c in h.calls] == ["cmd", "motion"]     # 未回 neutral，未重试


def test_arrival_grace_one_duration_then_force_advance():
    # 自定义 look 原语：1500ms -> 宽限一个 duration（1500），硬超时 3000
    reg = _registry_with([{"name": "gaze_long", "type": "look", "label": "慢看",
                           "channel": "cmd", "duration_ms": 1500, "settle_ms": 0,
                           "params": {"direction": ["left", "right", "up", "down",
                                                    "ceiling", "floor", "center"]}}])
    h = Harness(registry=reg)
    h.s.start(intent({"action": "gaze_long", "args": {"direction": "right"}},
                     gesture("nod")))
    assert h.s.plan[0]["timeout_ms"] == 3000
    h.pose = (0.0, 45.0)
    h.tick_at(1500)                         # 到点未到位 -> 不推进
    assert h.s.state == "running" and len(h.calls) == 1
    h.tick_at(2999)                         # 宽限内继续等
    assert h.s.state == "running" and len(h.calls) == 1
    h.tick_at(3000)                         # 宽限耗尽 -> 记失败并强制推进
    assert h.s.plan[0]["ok"] is False
    assert h.calls[-1] == ("motion", "nod", 3000.0)


def test_two_consecutive_failures_abort_with_neutral():
    h = Harness()
    h.s.start(intent(look("right"), look("left"), gesture("nod")))
    h.pose = (0.0, 45.0)
    h.tick_at(2000)
    assert h.s.state == "running" and h.s.fail_streak == 1
    h.tick_at(2400)                          # 第 2 步起步（相对绝对 -30°）
    assert h.calls[-1] == ("cmd", (-30.0, 45.0, 40.0), 2400.0)
    h.tick_at(4400)                          # 第 2 步也超时 -> 连续 2 败中止
    assert h.s.state == "aborted"
    assert h.s.abort_reason == "consecutive_failures"
    assert h.calls[-1] == ("cmd", (0.0, 45.0, 25.0), 4400.0)   # 回 neutral 25°/s
    assert "motion" not in h.kinds()                            # 第 3 步不再执行
    h.tick_at(9000)
    assert len(h.calls) == 3                                    # 不重试、无残留


def test_dispatch_failure_counts_as_failed_step():
    h = Harness()
    h.motion_raises = True
    ok, _ = h.s.start(intent(gesture("nod"), gesture("nod")))
    assert ok is True and h.s.state == "running"
    assert h.s.fail_streak == 1
    h.tick_at(200)                           # settle 200 后第 2 步派发也失败
    assert h.s.state == "aborted"
    assert h.s.abort_reason == "consecutive_failures"
    assert h.calls == [("cmd", (0.0, 45.0, 25.0), 200.0)]


# ---------- 抢占 ----------

def test_preemption_aborts_immediately_without_recovery():
    h = Harness()
    h.s.start(intent(look("right"), gesture("nod", "嗯")))
    h.tick_at(300)
    assert h.s.on_user_cmd() is True
    assert h.s.state == "aborted"
    assert h.s.abort_reason == "user_cmd"
    assert h.calls == [("cmd", (30.0, 45.0, 40.0), 0.0)]     # 不回 neutral
    h.pose = (30.0, 45.0)
    h.tick_at(1300)                          # 不排队、不恢复：原第 2 步永不发
    h.tick_at(5000)
    assert h.calls == [("cmd", (30.0, 45.0, 40.0), 0.0)]
    assert h.s.on_user_cmd() is False         # 非 running 幂等


def test_preemption_noop_when_idle():
    h = Harness()
    assert h.s.on_user_cmd() is False
    assert h.s.state == "idle"


def test_start_rejects_second_intent_while_running():
    h = Harness()
    assert h.s.start(intent(gesture("nod")))[0] is True
    ok, err = h.s.start(intent(look("right")))
    assert ok is False
    assert "进行中" in err
    assert len(h.calls) == 1                  # 不排队


# ---------- 方向原语 ----------

def test_nudge_relative_offset_and_default_degree():
    h = Harness()
    h.pose = (10.0, 50.0)
    h.s.start(intent({"action": "nudge", "args": {"direction": "left",
                                                 "degree": "稍微"}}))
    assert h.calls[0] == ("cmd", (2.0, 50.0, 40.0), 0.0)      # -8°
    h.pose = (2.0, 50.0)
    assert h.tick_at(700) == "done"

    h2 = Harness()
    h2.pose = (0.0, 45.0)
    h2.s.start(intent({"action": "nudge", "args": {"direction": "right"}}))
    assert h2.calls[0] == ("cmd", (20.0, 45.0, 40.0), 0.0)    # 缺省档 正常 +20°


def test_no_state_channel_still_advances_by_timer():
    h = Harness()
    h.pose_available = False
    assert h.s.start(intent(gesture("nod"), look("center")))[0] is True
    h.tick_at(760)                            # gesture 纯定时
    assert h.s.state == "running"
    h.tick_at(960)
    assert h.calls[-1] == ("cmd", (0.0, 45.0, 40.0), 960.0)
    h.tick_at(1860)                           # 无 state 也推进：不把确认当唯一条件
    assert h.s.state == "done"


# ---------- speak 对齐 ----------

def test_speak_lands_on_step_start_tick():
    h = Harness()
    assert h.s.start(intent(look("center"), gesture("nod", "我看看")))[0] is True
    h.tick_at(900)
    h.tick_at(1300)
    step = h.s.plan[1]
    speak = [c for c in h.calls if c[0] == "speak"][0]
    motion = [c for c in h.calls if c[0] == "motion"][0]
    assert speak[2] == motion[2] == step["start_ms"] == 1300.0
    assert abs(speak[2] - step["start_ms"]) <= intent_scheduler.SPEAK_ALIGN_TOLERANCE_MS
    assert intent_scheduler.SPEAK_ALIGN_TOLERANCE_MS == 200
