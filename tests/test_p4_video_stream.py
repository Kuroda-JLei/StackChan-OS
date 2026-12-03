"""P4 video_stream：第一人称视频流断连恢复状态机。

契约见 tests/P4_CONTRACT.md §3。模块缺失整文件 skip。
运行：python -m pytest tests/test_p4_video_stream.py -q
"""

from __future__ import annotations

import math
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

video_stream = pytest.importorskip("video_stream")

VideoStream = getattr(video_stream, "VideoStream", None)
if VideoStream is None:  # pragma: no cover - 契约缺失
    pytest.skip("video_stream 未提供 VideoStream", allow_module_level=True)


def _new(**kw):
    try:
        return VideoStream(**kw)
    except TypeError:
        return VideoStream()


def test_frame_goes_live():
    vs = _new()
    vs.on_frame(b"\x00\x01frame")
    assert vs.state == "live"


def test_disconnect_enters_backoff():
    vs = _new()
    vs.on_connect()
    vs.on_frame(b"x")
    d = vs.on_disconnect()
    assert isinstance(d, (int, float)) and math.isfinite(d) and d >= 0
    assert vs.state in ("backoff", "connecting", "idle"), f"状态异常：{vs.state}"


def test_backoff_non_decreasing_and_capped():
    vs = _new(max_retries=5, backoff=0.5)
    delays = []
    for _ in range(6):
        delays.append(float(vs.on_disconnect()))
    for a, b in zip(delays, delays[1:]):
        assert b >= a - 1e-9, f"退避非单调：{delays}"
    assert max(delays) <= 60.0, f"退避无上限：{max(delays)}"


def test_reaches_failed_after_max_retries():
    vs = _new(max_retries=3, backoff=0.1)
    for _ in range(10):
        vs.on_disconnect()
    assert vs.state == "failed", f"达到重试上限后应 failed，实际 {vs.state}"


def test_reconnect_restores_live():
    vs = _new(max_retries=3, backoff=0.1)
    vs.on_disconnect()
    vs.on_connect()
    vs.on_frame(b"y")
    assert vs.state == "live"


def test_rapid_jitter_no_leak():
    vs = _new(max_retries=10, backoff=0.05)
    for _ in range(200):
        vs.on_disconnect()
        vs.on_connect()
    vs.on_frame(b"z")
    # 只要最终状态确定即可：live 或 failed，且不挂起
    assert vs.state in ("live", "failed")


def test_empty_frame_not_counted():
    vs = _new()
    vs.on_frame(b"")
    assert vs.state != "live", "空帧不应被计为有效帧"
