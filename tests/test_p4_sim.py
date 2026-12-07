"""P4/W9 行为仲裁契约测试。

覆盖：社交原语 gesture 帧、低电 sad 联动、抚摸语义（happy 常驻/Release 恢复）、
W9b 手动保持态（指哪停哪，显式回正/主动交互解除）、W9a 双计时器（心跳不刷新用户活动）。
"""
from __future__ import annotations

from simulator.stackchan_sim import GESTURE_CMDS, ManualClock, StackChanDevice


def _drive(dev: StackChanDevice, seconds: float, step: float = 0.1) -> None:
    n = int(round(seconds / step))
    for _ in range(n):
        dev.step(step)


# ---------- W9 社交原语 gesture 契约 ----------

def test_gesture_primitives_accepted_from_idle():
    for name in GESTURE_CMDS:
        dev = StackChanDevice(clock=ManualClock(1000.0))
        assert dev.motion_command(name) == "ok", name
        assert dev.state.motion == "gesture"
        assert dev.motion_command("stop") == "ok"
        assert dev.state.motion == "idle"


def test_gesture_busy_and_unknown():
    dev = StackChanDevice(clock=ManualClock(1000.0))
    assert dev.motion_command("nod") == "ok"
    for name in ("greet", "dance", "play"):
        assert dev.motion_command(name) == "bad_state", name
    assert dev.motion_command("stop") == "ok"
    # idle 时 stop = bad_state；未知/非字符串 = unknown
    assert dev.motion_command("stop") == "bad_state"
    assert dev.motion_command("backflip") == "unknown"
    assert dev.motion_command(123) == "unknown"
    assert dev.motion_command(None) == "unknown"


# ---------- W9 低电 sad 联动 ----------

def test_low_battery_sad_and_recovery():
    dev = StackChanDevice(clock=ManualClock(1000.0))
    dev.set_battery(10)
    _drive(dev, 0.5)
    assert dev.state.emotion == "sad"
    dev.set_battery(80)
    _drive(dev, 0.5)
    assert dev.state.emotion == "neutral"


def test_low_battery_does_not_override_locked_emotion():
    dev = StackChanDevice(clock=ManualClock(1000.0))
    dev.set_emotion("happy", hold_ms=0)     # 手动锁定持久保持
    dev.set_battery(10)
    _drive(dev, 0.5)
    assert dev.state.emotion == "happy"


# ---------- W9 抚摸语义：happy 常驻不超时，Release 恢复抚摸前 ----------

def test_petting_happy_latches_until_release():
    dev = StackChanDevice(clock=ManualClock(1000.0))
    dev.set_emotion("thinking")             # 4.5s 后自己回落 neutral
    _drive(dev, 10.0)
    assert dev.state.emotion == "neutral"
    dev.simulate_touch("Press")
    assert dev.state.emotion == "happy"
    _drive(dev, 20.0)                       # 抚摸期间绝不超时
    assert dev.state.emotion == "happy"
    # Swipe 不覆盖抚摸前基线
    dev.simulate_touch("SwipeForward")
    assert dev.state.emotion == "happy"
    _drive(dev, 5.0)
    assert dev.state.emotion == "happy"
    # Release 恢复抚摸前表情（此处为 neutral）
    dev.simulate_touch("Release")
    assert dev.state.emotion == "neutral"


# ---------- W9b 手动保持态：指哪停哪，仅显式回正/主动交互解除 ----------

def test_manual_hold_set_by_cmd_and_cleared_by_center():
    dev = StackChanDevice(clock=ManualClock(1000.0))
    assert dev._manual_hold is False
    ok, _ = dev.submit("c1", 30.0, 45.0)
    assert ok and dev._manual_hold is True
    # 普通 cmd 继续保持（微调不算回正）
    ok, _ = dev.submit("c1", 31.0, 46.0)
    assert ok and dev._manual_hold is True
    # 显式 center:true 回正解除
    ok, _ = dev.submit("c1", 0.0, 45.0, center=True)
    assert ok and dev._manual_hold is False


def test_manual_hold_cleared_by_active_interactions():
    dev = StackChanDevice(clock=ManualClock(1000.0))
    # 触摸接管
    dev.submit("c1", -20.0, 50.0)
    assert dev._manual_hold is True
    dev.simulate_touch("Press")
    assert dev._manual_hold is False
    # 摇晃接管
    dev.submit("c1", -20.0, 50.0)
    assert dev._manual_hold is True
    dev.simulate_shake()
    assert dev._manual_hold is False
    # AI 手势接管
    dev.submit("c1", 10.0, 40.0)
    assert dev._manual_hold is True
    assert dev.motion_command("nod") == "ok"
    assert dev._manual_hold is False
    # 视觉目标接管
    dev.submit("c1", 10.0, 40.0)
    assert dev._manual_hold is True
    assert dev.set_face_target(5.0, 45.0) is None
    assert dev._manual_hold is False


# ---------- W9a 双计时器：链路心跳不刷新用户互动计时 ----------

def test_heartbeat_does_not_refresh_user_activity():
    """W9a 双计时器：链路心跳不刷新用户互动计时（待机张望仍按 last_user 排程）。

    2026-12-07 老板裁决「不要睡眠功能」后，空闲转 sleepy 与 60s 降背光已从固件与模拟器删除，
    本用例改为锁「心跳不计入用户互动」这条仍然成立的语义。
    """
    dev = StackChanDevice(clock=ManualClock(1000.0))
    dev.drain_events()
    before = dev._last_user
    steps = int(65.0 / 0.5)
    for _ in range(steps):
        dev.heartbeat(dev._clock())         # 模拟后端周期性 ping
        dev.step(0.5)
    assert dev._last_user == before, "心跳不得刷新用户互动计时"
    assert dev.state.emotion == "neutral", "空闲不得自动转 sleepy（已裁决不做）"
    names = [(e["name"], e.get("state")) for e in dev.drain_events()]
    assert ("power", "dim") not in names, "降背光事件已删除，不得再上发"
