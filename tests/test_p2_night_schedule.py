# -*- coding: utf-8 -*-
"""P2 夜间调度 / 空闲 sleepy 交互门禁（测试先行，锁定时间相关行为）。

背景（2026-12-04 巡检）：开发修正了「模拟器串口连接首帧推 hello」后，backend 首次
真正拿到 `hello.caps`（含 `night`），于是 `night_schedule` 在本地 23:00–07:00 会给设备
下发 `config night=True`。而模拟器/固件的 idle→sleepy 以 `not night` 为前提，导致在夜间
跑回归时 emotion 门禁恒为假失败（环境性抖动）。

本文件做两件事，确保「不是靠关掉断言变绿」：
  1. 直接单测 backend `night_now()` 的时间窗边界（含跨零点、非跨零点、起止相等=禁用）；
  2. 直接单测模拟器「night=True 抑制 idle→sleepy，回到白天后恢复」的交互语义,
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


# ---------------- 模拟器交互：night 与 idle→sleepy ----------------

def _drive(dev: StackChanDevice, seconds: float, step: float = 0.1) -> None:
    n = int(round(seconds / step))
    for _ in range(n):
        dev.step(step)


def _day_device() -> StackChanDevice:
    return StackChanDevice(clock=ManualClock())


def test_daytime_idle_transitions_to_sleepy():
    dev = _day_device()
    assert dev.state.emotion == "neutral"
    _drive(dev, 31.0)
    assert dev.state.emotion == "sleepy", "白天空闲 >30s 必须转 sleepy"


def test_night_suppresses_idle_sleepy():
    dev = _day_device()
    dev.set_config(night=True, mute=True)
    _drive(dev, 31.0)
    assert dev.state.night is True
    assert dev.state.emotion == "neutral", "夜间（night=True）不得转 sleepy"


def test_leaving_night_resumes_sleepy():
    dev = _day_device()
    dev.set_config(night=True)
    _drive(dev, 31.0)
    assert dev.state.emotion == "neutral"
    dev.set_config(night=False)
    _drive(dev, 31.0)
    assert dev.state.emotion == "sleepy", "退出夜间后空闲应恢复 sleepy"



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

