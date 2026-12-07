"""P2 模拟器验收用例：event 帧、rgb 0..5（整型/字符串别名）、emotion 枚举与联动。

只测纯软件的 StackChanDevice 与 SimServer，不依赖真机。协议见 tests/PROTOCOL.md
「P2 事件帧」「P2 灯效与情绪契约」。任何字段/行为改动先改协议再改这里与模拟器。
"""
from __future__ import annotations

import json

import pytest

from simulator.stackchan_sim import (
    EMOTIONS,
    EMOTION_RGB,
    ManualClock,
    SimServer,
    StackChanDevice,
)


def _drive(dev: StackChanDevice, seconds: float, step: float = 0.1) -> None:
    """按仿真时钟推进，让 4.5s 回落等生命周期生效（idle→sleepy 与省电已按 2026-12-07 裁决删除）。"""
    n = int(round(seconds / step))
    for _ in range(n):
        dev.step(step)


def test_hello_declares_p2_caps():
    hello = StackChanDevice().hello("controller")
    assert hello["type"] == "hello"
    assert set(("rgb", "emotion", "night")) <= set(hello["caps"])


def test_state_carries_p2_fields():
    dev = StackChanDevice()
    snap = dev.snapshot(1000.0)
    assert snap["emotion"] == "neutral"
    assert snap["rgb_preset"] == 1
    assert snap["night"] is False
    assert snap["muted"] is False


@pytest.mark.parametrize(
    "value,expected",
    [
        (0, 0), (1, 1), (3, 3), (5, 5),
        (9, 5), (-4, 0),  # 越界按端点夹紧
        ("off", 0), ("none", 0),
        ("ice-blue", 1), ("warm-amber", 2), ("soft-mint", 3),
        ("sunset-blush", 4), ("moonlight-white", 5),
    ],
)
def test_rgb_preset_int_and_alias(value, expected):
    dev = StackChanDevice()
    assert dev.set_rgb(value) is True
    assert dev.state.rgb_preset == expected


@pytest.mark.parametrize("bad", ["teal", "led", "", None, True, 3.5, [1]])
def test_rgb_rejects_unknown(bad):
    dev = StackChanDevice()
    before = dev.state.rgb_preset
    assert dev.set_rgb(bad) is False
    assert dev.state.rgb_preset == before


def test_emotion_enum_links_rgb():
    dev = StackChanDevice()
    for name in EMOTIONS:
        assert dev.set_emotion(name) is True
        assert dev.state.emotion == name
        assert dev.state.rgb_preset == EMOTION_RGB[name]
    assert dev.set_emotion("joy") is False  # 非枚举值拒绝


def test_emotion_falls_back_to_neutral_after_4_5s():
    dev = StackChanDevice(clock=ManualClock(1000.0))
    dev.set_emotion("happy")
    assert dev.state.emotion == "happy" and dev.state.rgb_preset == 2
    _drive(dev, 4.0)
    assert dev.state.emotion == "happy"  # 尚未到 4.5s
    _drive(dev, 1.0)
    assert dev.state.emotion == "neutral"
    assert dev.state.rgb_preset == 1


def test_touch_press_holds_until_release():
    """W9：轻触（Si12T Press）-> happy 常驻不超时，Release 恢复抚摸前表情。"""
    dev = StackChanDevice(clock=ManualClock(1000.0))
    dev.simulate_touch("Press")
    assert dev.state.emotion == "happy"
    _drive(dev, 1.3)
    assert dev.state.emotion == "happy"
    _drive(dev, 10.0)                       # 远超旧时长的任何分级也不回落
    assert dev.state.emotion == "happy"
    dev.simulate_touch("Release")
    assert dev.state.emotion == "neutral"


def test_stroke_holds_until_release():
    """W9：前后抚摸统一 happy 常驻，Release 恢复抚摸前表情。"""
    dev = StackChanDevice(clock=ManualClock(1000.0))
    dev.simulate_touch("SwipeForward")
    assert dev.state.emotion == "happy"
    _drive(dev, 2.1)
    assert dev.state.emotion == "happy"
    _drive(dev, 10.0)
    assert dev.state.emotion == "happy"
    dev.simulate_touch("Release")
    assert dev.state.emotion == "neutral"
    dev.simulate_touch("SwipeBackward")
    assert dev.state.emotion == "happy"
    _drive(dev, 10.0)
    assert dev.state.emotion == "happy"


def test_shake_holds_3_0s():
    """摇晃（BMI270 shake）-> dizzy，3.0s 后回落 neutral。"""
    dev = StackChanDevice(clock=ManualClock(1000.0))
    dev.simulate_shake()
    assert dev.state.emotion == "dizzy"
    _drive(dev, 2.9)
    assert dev.state.emotion == "dizzy"       # 尚未到 3.0s
    _drive(dev, 0.3)
    assert dev.state.emotion == "neutral"


def test_emotion_hold_ms_optional():
    """emotion 可带 hold_ms（AI 按句时长）；缺省/非法仍为 4.5s，越界按 200ms..30s 夹紧。"""
    dev = StackChanDevice(clock=ManualClock(1000.0))
    assert dev.set_emotion("happy", hold_ms=1200) is True
    _drive(dev, 1.0)
    assert dev.state.emotion == "happy"
    _drive(dev, 0.4)
    assert dev.state.emotion == "neutral"
    dev.set_emotion("sad", hold_ms="abc")     # 非法 -> 默认 4.5s
    _drive(dev, 4.0)
    assert dev.state.emotion == "sad"
    _drive(dev, 1.0)
    assert dev.state.emotion == "neutral"
    dev.set_emotion("happy", hold_ms=10)      # 越界 -> 夹到 200ms
    _drive(dev, 0.3)
    assert dev.state.emotion == "neutral"


async def test_emotion_frame_hold_ms_over_ws():
    """emotion 帧带 hold_ms 时按该时长回落（默认 4.5s 不会在 2s 内回落）。"""
    import websockets

    server = await SimServer().start(0, 0)
    try:
        uri = f"ws://127.0.0.1:{server.ws_port}"
        async with websockets.connect(uri) as ws:
            await _recv_until(ws, lambda m: m.get("type") == "hello")
            await ws.send(json.dumps({"type": "emotion", "name": "happy", "hold_ms": 300}))
            st = await _recv_until(ws, lambda m: m.get("type") == "state" and m.get("emotion") == "happy")
            assert st["emotion"] == "happy"
            st = await _recv_until(ws, lambda m: m.get("type") == "state" and m.get("emotion") == "neutral", timeout_ms=2000)
            assert st["emotion"] == "neutral"
    finally:
        await server.stop()


def test_user_rgb_override_survives_fallback():
    dev = StackChanDevice(clock=ManualClock(1000.0))
    dev.set_emotion("sad")            # rgb -> 4
    dev.set_rgb("ice-blue")           # 用户手选 -> 1，置覆盖
    _drive(dev, 5.0)                  # 表情回落后不应改用户的灯
    assert dev.state.emotion == "neutral"
    assert dev.state.rgb_preset == 1


def test_rgb_three_state_contract():
    """灯效三态（PROTOCOL 2026-12-06）：follow 缺省；preset 锁定 manual；0 锁定 off；mode:follow 回联动。"""
    dev = StackChanDevice(clock=ManualClock(1000.0))
    assert dev.snapshot(1000.0)["rgb_mode"] == "follow"
    # 手动锁定常亮
    dev.set_rgb(3)
    assert dev.snapshot(1000.0)["rgb_mode"] == "manual"
    # 锁定后：emotion 指令 / 触摸 / 摇晃 / 夜间切换都不得改动
    dev.set_emotion("happy")
    assert dev.state.rgb_preset == 3
    dev.simulate_touch("Press")
    assert dev.state.rgb_preset == 3
    dev.simulate_shake()
    assert dev.state.rgb_preset == 3
    dev.set_config(night=True)
    assert dev.state.rgb_preset == 3
    dev.set_config(night=False)
    assert dev.state.rgb_preset == 3
    # 锁定关闭（preset 0 = off）
    dev.set_rgb(0)
    snap = dev.snapshot(1000.0)
    assert snap["rgb_mode"] == "off" and snap["rgb_preset"] == 0
    dev.set_emotion("surprised")
    assert dev.state.rgb_preset == 0
    # 显式回跟随：立即恢复情绪联动
    dev.set_rgb(None, mode="follow")
    snap = dev.snapshot(1000.0)
    assert snap["rgb_mode"] == "follow"
    assert dev.state.rgb_preset == EMOTION_RGB[dev.state.emotion]
    dev.set_emotion("sad")
    assert dev.state.rgb_preset == EMOTION_RGB["sad"]


def test_emotion_hold_zero_locks_until_next_event():
    """W8/W9：emotion hold_ms:0 = 手动锁定持久保持，直到下一个 emotion/touch/imu 事件。

    W9 起触摸抚摸期间 happy 常驻不超时，Release 恢复抚摸前表情。
    """
    dev = StackChanDevice(clock=ManualClock(1000.0))
    dev.set_emotion("happy", hold_ms=0)
    _drive(dev, 60.0)                 # 远超 4.5s，锁定不回落（空闲也不转 sleepy）
    assert dev.state.emotion == "happy"
    # 抚摸接管：happy 常驻且不超时（即使驱动远超抚摸时长）
    dev.simulate_touch("Press")
    assert dev.state.emotion == "happy"
    _drive(dev, 10.0)
    assert dev.state.emotion == "happy"
    # 松手恢复抚摸前表情（此处抚摸前就是被锁定的 happy）
    dev.simulate_touch("Release")
    assert dev.state.emotion == "happy"
    # 再次锁定后摇晃事件接管
    dev.set_emotion("thinking", hold_ms=0)
    _drive(dev, 45.0)
    assert dev.state.emotion == "thinking"
    dev.simulate_shake()
    assert dev.state.emotion == "dizzy"
    _drive(dev, 3.5)
    assert dev.state.emotion == "neutral"


def test_touch_and_shake_emit_event_frames():
    dev = StackChanDevice()
    dev.drain_events()
    ev = dev.simulate_touch("Press")
    assert ev["type"] == "event" and ev["name"] == "touch" and ev["gesture"] == "Press"
    assert dev.state.emotion == "happy"
    ev2 = dev.simulate_touch("SwipeBackward")
    assert ev2["gesture"] == "SwipeBackward" and dev.state.emotion == "happy"  # W9: 手势统一 happy
    ev3 = dev.simulate_shake()
    assert ev3["name"] == "imu" and ev3["event"] == "shake"
    assert dev.state.emotion == "dizzy"
    assert dev.simulate_touch("Nope") is None
    names = [(e["name"], e.get("gesture") or e.get("event")) for e in dev.drain_events()]
    assert names == [("touch", "Press"), ("touch", "SwipeBackward"), ("imu", "shake")]


def test_face_pose_override_contract():
    """P3：face_pose 姿态覆盖——设置/清除/夹紧/事件接管/E_INVALID_TYPE。"""
    dev = StackChanDevice(clock=ManualClock(1000.0))
    assert dev.snapshot(1000.0)["pose_active"] is False
    # 设置覆盖（含越界夹紧）
    assert dev.set_face_pose([15, 99, 30, 5.5, 3, 0, -1]) is None
    snap = dev.snapshot(1000.0)
    assert snap["pose_active"] is True
    assert dev._face_pose[1] == 20.0        # ry 99 夹到 20
    assert dev._face_pose[0] == 15.0
    # emotion 事件清除覆盖
    dev.set_emotion("happy")
    assert dev.snapshot(1000.0)["pose_active"] is False
    # 触摸事件也清除
    dev.set_face_pose([12, 13, 26, 0, 0, 0, 0])
    assert dev.state.pose_active is True
    dev.simulate_touch("Press")
    assert dev.state.pose_active is False
    # 显式 null 清除
    dev.set_face_pose([12, 13, 26, 0, 0, 0, 0])
    assert dev.set_face_pose(None) is None
    assert dev.state.pose_active is False
    # 非法：长度≠7 / 非数字 / 布尔
    assert dev.set_face_pose([1, 2, 3]) == "E_INVALID_TYPE"
    assert dev.set_face_pose([12, "x", 26, 0, 0, 0, 0]) == "E_INVALID_TYPE"
    assert dev.set_face_pose([12, True, 26, 0, 0, 0, 0]) == "E_INVALID_TYPE"
    assert dev.state.pose_active is False


def test_config_night_emits_power_events_and_moonlight():
    dev = StackChanDevice()
    dev.drain_events()
    dev.set_config(night=True, mute=True)
    assert dev.state.night is True and dev.state.muted is True
    assert dev.state.rgb_preset == 5
    dev.set_config(night=False)
    assert dev.state.night is False
    evs = [e for e in dev.drain_events() if e["name"] == "power"]
    assert [e["state"] for e in evs] == ["night_on", "night_off"]


def test_battery_low_emits_once_and_restricts_travel():
    dev = StackChanDevice(clock=ManualClock(1000.0))
    dev.drain_events()
    dev.set_battery(10)
    evs = [e for e in dev.drain_events() if e["name"] == "power"]
    assert [e["state"] for e in evs] == ["battery_low"]
    dev.set_battery(9)                 # 仍低，不重复上报
    assert [e for e in dev.drain_events() if e["name"] == "power"] == []
    # 低电量下行执行行程收窄到 yaw ±40 / pitch 25..65
    dev.submit("c1", 100.0, 45.0)
    dev.step(0.02)
    assert dev.state.target_yaw <= 40.0
    dev.set_battery(60)                # 回升解除
    dev.submit("c1", 100.0, 45.0)
    dev.step(0.1)
    assert dev.state.target_yaw > 40.0


def test_idle_never_drifts_to_sleepy():
    """2026-12-07 老板裁决「不要睡眠功能」：空闲不得自动转 sleepy（固件已无此路径）。"""
    dev = StackChanDevice(clock=ManualClock(1000.0))
    _drive(dev, 31.0)
    assert dev.state.emotion == "neutral"
    assert dev.state.rgb_preset == 1


async def _recv_until(ws, pred, timeout_ms=3000):
    import asyncio

    loop = asyncio.get_event_loop()
    start = loop.time()
    while loop.time() - start < timeout_ms / 1000:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=timeout_ms / 1000)
        except asyncio.TimeoutError:
            break
        msg = json.loads(raw)
        if pred(msg):
            return msg
    raise AssertionError("未收到期望的消息")


async def test_server_ws_roundtrip_p2():
    import websockets

    server = await SimServer().start(0, 0)
    try:
        uri = f"ws://127.0.0.1:{server.ws_port}"
        async with websockets.connect(uri) as ws:
            hello = await _recv_until(ws, lambda m: m.get("type") == "hello")
            assert "rgb" in hello["caps"]

            await ws.send(json.dumps({"type": "rgb", "preset": 3}))
            st = await _recv_until(ws, lambda m: m.get("type") == "state" and m.get("rgb_preset") == 3)
            assert st["mode"] in ("online", "safe")

            await ws.send(json.dumps({"type": "emotion", "name": "surprised"}))
            st = await _recv_until(ws, lambda m: m.get("type") == "state" and m.get("emotion") == "surprised")
            assert st["rgb_preset"] == 3

            # 设备主动事件广播（observer/controller 都收）
            server.device.simulate_shake()
            ev = await _recv_until(ws, lambda m: m.get("type") == "event" and m.get("name") == "imu")
            assert ev["event"] == "shake"

            await ws.send(json.dumps({"type": "bogus"}))
            err = await _recv_until(ws, lambda m: m.get("type") == "error")
            assert err["code"] == "E_UNKNOWN_TYPE"
    finally:
        await server.stop()
