"""P4 teach_replay：手掰示教关键帧录制/回放边界。

契约见 tests/P4_CONTRACT.md §2。模块缺失整文件 skip。
运行：python -m pytest tests/test_p4_teach_replay.py -q
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

teach_replay = pytest.importorskip("teach_replay")

TeachReplay = getattr(teach_replay, "TeachReplay", None)
if TeachReplay is None:  # pragma: no cover - 契约缺失
    pytest.skip("teach_replay 未提供 TeachReplay", allow_module_level=True)


def _new(**kw):
    try:
        return TeachReplay(**kw)
    except TypeError:
        return TeachReplay()


def _play(tr, t):
    o = tr.play(t)
    assert isinstance(o, dict), f"play 应返回 dict，实际 {type(o)}"
    assert "yaw" in o and "pitch" in o, f"play 缺 yaw/pitch：{o!r}"
    return float(o["yaw"]), float(o["pitch"])


def test_endpoints_exact():
    tr = _new()
    tr.record(10.0, 20.0, t=0.0)
    tr.record(50.0, 40.0, t=1.0)
    assert _play(tr, 0.0) == pytest.approx((10.0, 20.0), abs=1e-6)
    assert _play(tr, 1.0) == pytest.approx((50.0, 40.0), abs=1e-6)


def test_interpolates_between_frames():
    tr = _new()
    tr.record(0.0, 0.0, t=0.0)
    tr.record(100.0, 50.0, t=1.0)
    y, p = _play(tr, 0.5)
    assert 0.0 <= y <= 100.0 and 0.0 <= p <= 50.0
    assert y == pytest.approx(50.0, abs=25.0), f"中点插值偏离过大：{y}"


def test_hold_before_first_and_after_last():
    tr = _new()
    tr.record(30.0, 20.0, t=1.0)
    tr.record(60.0, 40.0, t=2.0)
    assert _play(tr, -5.0) == pytest.approx((30.0, 20.0), abs=1e-6), "早于首帧应保持首帧"
    assert _play(tr, 99.0) == pytest.approx((60.0, 40.0), abs=1e-6), "晚于末帧应保持末帧"


def test_unordered_timestamps_no_reverse_jitter():
    tr = _new()
    tr.record(0.0, 0.0, t=0.0)
    tr.record(90.0, 40.0, t=1.0)
    tr.record(45.0, 20.0, t=0.5)  # 乱序插入
    prev = _play(tr, 0.0)[0]
    for i in range(1, 21):
        y = _play(tr, i / 20.0)[0]
        assert y >= prev - 1e-6, f"回放 yaw 倒退：{prev} -> {y}"
        prev = y


def test_empty_replay_no_crash():
    tr = _new()
    y, p = _play(tr, 0.0)
    assert isinstance(y, float) and isinstance(p, float)


def test_single_frame_constant():
    tr = _new()
    tr.record(77.0, 33.0, t=5.0)
    for t in (-1.0, 0.0, 5.0, 10.0, 1e6):
        assert _play(tr, t) == pytest.approx((77.0, 33.0), abs=1e-6)


def test_capacity_bounded():
    tr = _new(max_frames=100)
    for i in range(500):
        tr.record(float(i), float(i), t=float(i))
    n = len(tr)
    assert n <= 100, f"帧数超过 max_frames：{n}"


def test_clear_empties():
    tr = _new()
    tr.record(10.0, 10.0, t=0.0)
    tr.clear()
    assert len(tr) == 0
    _play(tr, 0.0)  # 不应崩
