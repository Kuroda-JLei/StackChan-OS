# -*- coding: utf-8 -*-
"""P2 夜间调度 / 「不自动睡眠」裁决门禁（测试先行，锁定时间相关行为）。

背景（2026-12-04 巡检）：开发修正了「模拟器串口连接首帧推 hello」后，backend 首次
真正拿到 `hello.caps`（含 `night`），于是 `night_schedule` 在本地 23:00–07:00 会给设备
下发 `config night=True`，设备状态会随跑回归的时刻漂移。
2026-12-07 老板裁决「不要睡眠功能」：idle→sleepy、60s 降背光、120s 卸力全部删除。

本文件做两件事，确保「不是靠关掉断言变绿」：
  1. 直接单测 backend `night_now()` 的时间窗边界（含跨零点、非跨零点、起止相等=禁用）；
  2. 直接单测模拟器「白天 / 夜间 / 退出夜间都不转 sleepy，且不再上发省电事件」的语义,
     把真实产品行为固定在单元级；回归里则把 backend 钉死为白天，保证确定性。
"""
from __future__ import annotations

import os
import sys
import asyncio
import time as _time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

app = pytest.importorskip("app")

from simulator.stackchan_sim import ManualClock, StackChanDevice  # noqa: E402


def _ts(hour: int) -> _time.struct_time:
    return _time.struct_time((2026, 12, 4, hour, 0, 0, 0, 0, -1))


def _expected_in_window(hour: int, start: int, end: int) -> bool:
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


@pytest.mark.parametrize("start,end", [(23, 7), (9, 17), (0, 6), (5, 5)])
def test_night_now_boundaries(monkeypatch, start, end):
    monkeypatch.setattr(app, "NIGHT_START", start)
    monkeypatch.setattr(app, "NIGHT_END", end)
    for hour in range(24):
        got = app.night_now(_ts(hour))
        # 显式布尔，避免 struct_time/整数被 truthy 误判
        assert got is _expected_in_window(hour, start, end), (
            f"window {start}->{end} 在 {hour}:00 期望 "
            f"{_expected_in_window(hour, start, end)} 实际 {got}")


def test_night_start_equals_end_disables(monkeypatch):
    monkeypatch.setattr(app, "NIGHT_START", 5)
    monkeypatch.setattr(app, "NIGHT_END", 5)
    for hour in range(24):
        assert app.night_now(_ts(hour)) is False


# ---------------- 模拟器交互：night 与「不自动睡眠」裁决 ----------------

def _drive(dev: StackChanDevice, seconds: float, step: float = 0.1) -> None:
    n = int(round(seconds / step))
    for _ in range(n):
        dev.step(step)


def _day_device() -> StackChanDevice:
    return StackChanDevice(clock=ManualClock())


def test_daytime_idle_never_drifts_to_sleepy():
    """2026-12-07 老板裁决「不要睡眠功能」：白天空闲再久也不得自动转 sleepy。"""
    dev = _day_device()
    assert dev.state.emotion == "neutral"
    _drive(dev, 31.0)
    assert dev.state.emotion == "neutral", "白天空闲 >30s 不得自动转 sleepy"


def test_night_keeps_neutral():
    dev = _day_device()
    dev.set_config(night=True, mute=True)
    _drive(dev, 31.0)
    assert dev.state.night is True
    assert dev.state.emotion == "neutral", "夜间保持 neutral"


def test_leaving_night_keeps_neutral():
    dev = _day_device()
    dev.set_config(night=True)
    _drive(dev, 31.0)
    assert dev.state.emotion == "neutral"
    dev.set_config(night=False)
    _drive(dev, 31.0)
    assert dev.state.emotion == "neutral", "退出夜间后同样不得自动转 sleepy"


def test_idle_emits_no_power_save_events():
    """省电事件（dim/sleep/wake）已随固件删除，模拟器不得再上发。"""
    dev = _day_device()
    dev.drain_events()
    _drive(dev, 130.0)
    states = [e.get("state") for e in dev.drain_events() if e.get("name") == "power"]
    assert not {"dim", "sleep", "wake"} & set(states), f"仍在上发已删除的省电事件: {states}"



# ---------------- P0 夜间调试门：NIGHT_DISABLE / MUTE_LOCK ----------------

def test_night_disable_flag_beats_window(monkeypatch):
    monkeypatch.setattr(app, "NIGHT_START", 23)
    monkeypatch.setattr(app, "NIGHT_END", 7)
    monkeypatch.setattr(app, "NIGHT_DISABLE", False)
    assert app.night_now(_ts(2)) is True
    monkeypatch.setattr(app, "NIGHT_DISABLE", True)
    for hour in range(24):
        assert app.night_now(_ts(hour)) is False, "NIGHT_DISABLE 必须全天白天"


class _RecLink:
    def __init__(self):
        self.sent = []

    def connected(self):
        return True

    async def send(self, msg):
        self.sent.append(msg)


async def _run_schedule_once(monkeypatch, want, mute_lock, disable):
    monkeypatch.setattr(app, "NIGHT_DISABLE", disable)
    monkeypatch.setattr(app, "MUTE_LOCK", mute_lock)
    monkeypatch.setattr(app, "night_now", lambda ts=None: want)
    link = _RecLink()
    hub = app.Hub(link)
    hub.device_hello = {"caps": ["night"]}
    hub.night_sent = None
    task = asyncio.create_task(hub.night_schedule())
    await asyncio.sleep(0.05)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    return link.sent


def test_night_frame_mutes_only_when_night_or_locked(monkeypatch):
    sent = asyncio.run(_run_schedule_once(monkeypatch, want=True, mute_lock=False, disable=False))
    assert sent == [{"type": "config", "night": True, "mute": True}]
    sent = asyncio.run(_run_schedule_once(monkeypatch, want=False, mute_lock=False, disable=False))
    assert sent == [{"type": "config", "night": False, "mute": False}], "白天帧必须解除静音"
    sent = asyncio.run(_run_schedule_once(monkeypatch, want=False, mute_lock=True, disable=False))
    assert sent == [{"type": "config", "night": False, "mute": True}], "MUTE_LOCK 锁定静音"
    sent = asyncio.run(_run_schedule_once(monkeypatch, want=False, mute_lock=True, disable=True))
    assert sent == [{"type": "config", "night": False, "mute": True}], "调试窗口只清 night 不动 mute"

