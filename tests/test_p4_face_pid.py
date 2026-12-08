"""P4 face_pid：人脸跟头 PID 死区/防抖/限位防撞边界。

契约见 tests/P4_CONTRACT.md §1。模块缺失整文件 skip，落地自动变硬门禁。
运行：python -m pytest tests/test_p4_face_pid.py -q
"""

from __future__ import annotations

import math
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

face_pid = pytest.importorskip("face_pid")

FacePid = getattr(face_pid, "FacePid", None)
if FacePid is None:  # pragma: no cover - 契约缺失
    pytest.skip("face_pid 未提供 FacePid，无法测试", allow_module_level=True)

YAW_MIN, YAW_MAX = -128.0, 128.0
PITCH_MIN, PITCH_MAX = 3.0, 65.0


def _new(**kw):
    try:
        return FacePid(**kw)
    except TypeError:
        return FacePid()


def _out(o):
    assert isinstance(o, dict), f"update 应返回 dict，实际 {type(o)}"
    for k in ("yaw", "pitch"):
        assert isinstance(o.get(k), (int, float)), f"缺少数值 {k}：{o!r}"
        assert math.isfinite(o[k]), f"{k} 非有限值：{o[k]!r}"
    return o


def _limits():
    """读取实现导出的限位，缺省按契约值。"""
    return dict(
        yaw_min=float(getattr(face_pid, "YAW_MIN", YAW_MIN)),
        yaw_max=float(getattr(face_pid, "YAW_MAX", YAW_MAX)),
        pitch_min=float(getattr(face_pid, "PITCH_MIN", PITCH_MIN)),
        pitch_max=float(getattr(face_pid, "PITCH_MAX", PITCH_MAX)),
    )


def test_deadzone_does_not_move():
    pid = _new(deadzone=3.0)
    a = _out(pid.update(0.0, 0.0, 0.02))
    b = _out(pid.update(1.0, -1.5, 0.02))  # 死区内
    assert a["yaw"] == pytest.approx(b["yaw"], abs=1e-6), "死区内 yaw 不应移动"
    assert a["pitch"] == pytest.approx(b["pitch"], abs=1e-6), "死区内 pitch 不应移动"


def test_deadzone_respects_moving_flag():
    pid = _new(deadzone=3.0)
    _out(pid.update(0.5, 0.5, 0.02))
    o = _out(pid.update(100.0, 0.0, 0.02))  # 远离死区
    assert o.get("moving", True) is True, "大误差时应标记 moving=True"


@pytest.mark.parametrize("err_y,err_p", [(1e6, -1e6), (-1e6, 1e6), (1e9, 1e9)])
def test_output_always_clamped(err_y, err_p):
    pid = _new()
    lim = _limits()
    for _ in range(200):
        o = _out(pid.update(err_y, err_p, 0.02))
        assert lim["yaw_min"] - 1e-6 <= o["yaw"] <= lim["yaw_max"] + 1e-6, f"yaw 越界 {o['yaw']}"
        assert lim["pitch_min"] - 1e-6 <= o["pitch"] <= lim["pitch_max"] + 1e-6, f"pitch 越界 {o['pitch']}"


def test_no_flip_flop_near_deadzone():
    """死区边界来回抖动，方向翻转次数必须受控（防抖/迟滞）。"""
    pid = _new(deadzone=3.0, hysteresis=1.5)
    prev_dir = 0
    flips = 0
    sign = 1.0
    for i in range(400):
        err = sign * (3.0 + 1.2 * (i % 2))  # 在 4.2 与 3.0 间跳
        o = _out(pid.update(err, 0.0, 0.02))
        d = o["yaw"] - prev_dir
        if prev_dir and abs(d) > 0.05:
            pass
        # 统计输出变化方向翻转
        if prev_dir != 0 and d != 0:
            new_dir = 1 if d > 0 else -1
            if prev_dir != new_dir:
                flips += 1
            prev_dir = new_dir
        elif prev_dir == 0 and d != 0:
            prev_dir = 1 if d > 0 else -1
        sign = -sign
    assert flips <= 60, f"死区边界方向翻转 {flips} 次，疑似抖动"


def test_proportional_rate_positive_correlation():
    small = _new()
    big = _new()
    rs, rb = [], []
    for _ in range(30):
        rs.append(abs(_out(small.update(6.0, 0.0, 0.02)).get("rate", 0.0)))
        rb.append(abs(_out(big.update(80.0, 0.0, 0.02)).get("rate", 0.0)))
    assert max(rb) > max(rs), "大误差的 rate 应明显大于小误差"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_non_finite_input_never_breaks(bad):
    pid = _new()
    o = _out(pid.update(bad, bad, 0.02))
    assert math.isfinite(o["yaw"]) and math.isfinite(o["pitch"])


def test_zero_dt_safe():
    pid = _new()
    o = _out(pid.update(50.0, 50.0, 0.0))
    assert math.isfinite(o["yaw"]) and math.isfinite(o["pitch"])


# ---------------- TargetPid（P4_CONTRACT §4 face_target，T3） ----------------

TargetPid = getattr(face_pid, "TargetPid", None)


def _tpid(**kw):
    if TargetPid is None:  # pragma: no cover - 契约缺失
        pytest.skip("face_pid 未提供 TargetPid，无法测试")
    return TargetPid(**kw)


def _converge(pid, start=(0.0, 45.0), dt=0.02, steps=2000):
    y, p = start
    o = {"yaw": y, "pitch": p}
    for _ in range(steps):
        o = _out(pid.update(y, p, dt))
        y, p = o["yaw"], o["pitch"]
    return y, p, o


def test_target_converges_into_deadzone():
    pid = _tpid()
    pid.set_target(60.0, 60.0)
    y, p, _ = _converge(pid)
    assert abs(60.0 - y) <= 3.0 + 1e-6, f"yaw 未进入死区：{y}"
    assert abs(60.0 - p) <= 3.0 + 1e-6, f"pitch 未进入死区：{p}"


def test_target_holds_without_drift():
    pid = _tpid()
    pid.set_target(60.0, 60.0)
    y, p, _ = _converge(pid)
    o = _out(pid.update(y, p, 0.02))
    assert o["yaw"] == pytest.approx(y, abs=1e-9), "到点后应原地保持"
    assert o["pitch"] == pytest.approx(p, abs=1e-9)
    assert o.get("moving", False) is False, "到点后不应标记 moving"


def test_target_clamped_to_travel():
    pid = _tpid()
    pid.set_target(1e6, -1e6)
    assert pid.target_yaw == pytest.approx(pid.yaw_hi)
    assert pid.target_pitch == pytest.approx(pid.pitch_lo)
    pid.set_target(-1e6, 1e6)
    assert pid.target_yaw == pytest.approx(pid.yaw_lo)
    assert pid.target_pitch == pytest.approx(pid.pitch_hi)


def test_target_respects_rate_limit():
    pid = _tpid()
    pid.set_target(60.0, 45.0)
    o = _out(pid.update(0.0, 45.0, 0.02))
    assert o["yaw"] <= 60.0 * 0.02 + 1e-6, f"首拍步进超过限速：{o['yaw']}"


def test_target_step_never_exceeds_rate():
    pid = _tpid()
    pid.set_target(60.0, 60.0)
    y, p = 0.0, 45.0
    for _ in range(200):
        o = _out(pid.update(y, p, 0.02))
        assert abs(o["yaw"] - y) <= 60.0 * 0.02 + 1e-6, f"yaw 步进超限：{o['yaw'] - y}"
        assert abs(o["pitch"] - p) <= 60.0 * 0.02 + 1e-6, f"pitch 步进超限：{o['pitch'] - p}"
        y, p = o["yaw"], o["pitch"]


def test_target_never_overshoots():
    pid = _tpid()
    pid.set_target(30.0, 45.0)
    prev, y = 0.0, 0.0
    for _ in range(500):
        o = _out(pid.update(y, 45.0, 0.02))
        y = o["yaw"]
        assert y >= prev - 1e-9, "目标在前方时输出不得回退"
        assert y <= 30.0 + 1e-9, f"输出越过目标：{y}"
        prev = y
    assert abs(30.0 - y) <= 1.5 + 1e-6, f"应停在迟滞带内：{y}"


def test_target_approaches_from_other_side():
    pid = _tpid()
    pid.set_target(30.0, 45.0)
    y = 40.0
    for _ in range(500):
        y = _out(pid.update(y, 45.0, 0.02))["yaw"]
        assert 30.0 - 1e-9 <= y <= 40.0, f"反向逼近越过目标：{y}"
    assert abs(30.0 - y) <= 1.5 + 1e-6, f"应停在迟滞带内：{y}"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_target_non_finite_safe(bad):
    pid = _tpid()
    pid.set_target(bad, bad)
    o = _out(pid.update(bad, bad, 0.02))
    assert pid.yaw_lo - 1e-6 <= o["yaw"] <= pid.yaw_hi + 1e-6
    assert pid.pitch_lo - 1e-6 <= o["pitch"] <= pid.pitch_hi + 1e-6


def test_target_zero_dt_freezes():
    pid = _tpid()
    pid.set_target(60.0, 60.0)
    o = _out(pid.update(0.0, 45.0, 0.0))
    assert o["yaw"] == pytest.approx(0.0, abs=1e-9)
    assert o["pitch"] == pytest.approx(45.0, abs=1e-9)
    assert o.get("moving", False) is False
