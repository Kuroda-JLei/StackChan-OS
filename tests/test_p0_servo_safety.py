"""P0 舵机安全：非法输入拒收、安全余量夹紧、全程不越界。

限位来自固件实测值（tests/PROTOCOL.md）：yaw ±128°，pitch 3..65°（执行上限内缩 5° = 60°）。
用例不写死数字，一律从常量取，固件标定一变这里自动跟上。
"""

import math
import random

import pytest

from simulator import SAFE_MARGIN_DEG, PITCH_LIMIT, YAW_LIMIT, StackChanDevice
from simulator.stackchan_sim import (
    ERR_INVALID_TYPE,
    ERR_NOT_FINITE,
    ERR_OUT_OF_RANGE,
    ManualClock,
)

YAW_LO, YAW_HI = YAW_LIMIT
PITCH_LO, PITCH_HI = PITCH_LIMIT
MID_YAW = (YAW_LO + YAW_HI) / 2
MID_PITCH = (PITCH_LO + PITCH_HI) / 2


@pytest.fixture()
def dev() -> StackChanDevice:
    d = StackChanDevice(clock=ManualClock())
    assert d.attach("c1") == "controller"
    d.state.yaw, d.state.pitch = MID_YAW, MID_PITCH
    d.state.target_yaw, d.state.target_pitch = MID_YAW, MID_PITCH
    return d


def test_limits_match_firmware_contract():
    """固件改了行程而测试没跟，必须在这里炸出来。"""
    assert YAW_LIMIT == (-128.0, 128.0), "yaw 行程与 servo_bus.cpp 的 ±128° 不一致"
    assert PITCH_LIMIT == (3.0, 65.0), "pitch 行程与固件 3..65° 不一致"
    assert YAW_LO + SAFE_MARGIN_DEG < YAW_HI - SAFE_MARGIN_DEG
    assert PITCH_LO + SAFE_MARGIN_DEG < PITCH_HI - SAFE_MARGIN_DEG


@pytest.mark.parametrize(
    "yaw,pitch,code",
    [
        (YAW_LO - 1, MID_PITCH, ERR_OUT_OF_RANGE),
        (YAW_HI + 1, MID_PITCH, ERR_OUT_OF_RANGE),
        (9999, MID_PITCH, ERR_OUT_OF_RANGE),
        (-9999, MID_PITCH, ERR_OUT_OF_RANGE),
        (MID_YAW, PITCH_LO - 1, ERR_OUT_OF_RANGE),
        (MID_YAW, PITCH_HI + 1, ERR_OUT_OF_RANGE),
        (MID_YAW, -1, ERR_OUT_OF_RANGE),
        (MID_YAW, 91, ERR_OUT_OF_RANGE),
        (181, MID_PITCH, ERR_OUT_OF_RANGE),
        (math.nan, MID_PITCH, ERR_NOT_FINITE),
        (MID_YAW, math.inf, ERR_NOT_FINITE),
        (MID_YAW, -math.inf, ERR_NOT_FINITE),
        (None, MID_PITCH, ERR_INVALID_TYPE),
        (MID_YAW, None, ERR_INVALID_TYPE),
        ("90", MID_PITCH, ERR_INVALID_TYPE),
        (MID_YAW, "45", ERR_INVALID_TYPE),
        (True, MID_PITCH, ERR_INVALID_TYPE),
        (MID_YAW, False, ERR_INVALID_TYPE),
    ],
)
def test_illegal_value_rejected(dev, yaw, pitch, code):
    before = (dev.state.target_yaw, dev.state.target_pitch)
    ok, resp = dev.submit("c1", yaw, pitch, cmd_id=1)
    assert not ok
    assert resp["code"] == code
    assert dev.stats.commands_applied == 0
    assert dev.stats.rejects_by_code[code] >= 1
    # 拒收不得产生任何目标变化
    assert (dev.state.target_yaw, dev.state.target_pitch) == before


def test_boundary_values_are_accepted(dev):
    """边界值是合法的，靠安全余量在执行时夹紧，不能直接拒收。"""
    for yaw in (YAW_LO, YAW_HI, 0.0):
        ok, resp = dev.submit("c1", yaw, MID_PITCH, cmd_id=f"y{yaw}")
        assert ok, f"边界 {yaw} 不该被拒: {resp}"


def test_zero_point_and_center_pose(dev):
    """零点定义为 yaw 0°，左转 -1° 合法；归中 = (0, 45)。"""
    ok, _ = dev.submit("c1", -1, MID_PITCH, cmd_id=6)
    assert ok, "yaw 零点对称，-1° 是合法左转，不能拒"
    dev.apply_pending(dev._clock())
    assert dev.state.target_yaw == -1.0

    # 俯仰量程收口后（3..65°，执行 8..60°）量程中点不再是平视基准：平视仍是 45°，
    # 必须落在可执行行程内（老板 2026-12-08：平视 45° 往上最多抬 15°）。
    assert PITCH_LO + SAFE_MARGIN_DEG <= 45.0 <= PITCH_HI - SAFE_MARGIN_DEG
    ok, _ = dev.submit("c1", 0, 45, cmd_id=7)
    assert ok
    dev.apply_pending(dev._clock() + 1)
    assert (dev.state.target_yaw, dev.state.target_pitch) == (0.0, 45.0)


def test_missing_axis_rejected(dev):
    ok, resp = dev.submit("c1", MID_YAW, None, cmd_id=2)
    assert not ok and resp["code"] == ERR_INVALID_TYPE


def test_legal_value_accepted(dev):
    ok, resp = dev.submit("c1", 45, 30, cmd_id=3)
    assert ok and resp["type"] == "queued"
    dev.apply_pending(dev._clock())
    assert (dev.state.target_yaw, dev.state.target_pitch) == (45.0, 30.0)


def test_execution_clamped_inside_safe_margin(dev):
    """指令打到机械极限时，执行角度必须内缩 SAFE_MARGIN_DEG。"""
    ok, _ = dev.submit("c1", YAW_HI, PITCH_HI, cmd_id=4)
    assert ok
    dev.apply_pending(dev._clock())
    assert dev.state.target_yaw == YAW_HI - SAFE_MARGIN_DEG
    assert dev.state.target_pitch == PITCH_HI - SAFE_MARGIN_DEG

    ok, _ = dev.submit("c1", YAW_LO, PITCH_LO, cmd_id=5)
    assert ok
    dev.apply_pending(dev._clock() + 1)
    assert dev.state.target_yaw == YAW_LO + SAFE_MARGIN_DEG
    assert dev.state.target_pitch == PITCH_LO + SAFE_MARGIN_DEG


def test_never_exceeds_limits_under_spam(dev):
    """5 秒高频乱打（含越界值），实际角度与目标角度都不许越界。"""
    rng = random.Random(20261203)
    dt = 1 / 100
    for i in range(500):
        yaw = rng.choice([rng.uniform(-400, 400), rng.uniform(YAW_LO - 30, YAW_HI + 30), 9999, -9999, math.nan])
        pitch = rng.choice([rng.uniform(-60, 120), PITCH_HI + 1, PITCH_LO - 1, math.inf])
        dev.submit("c1", yaw, pitch, cmd_id=i)
        dev.step(dt)
        assert YAW_LO <= dev.state.yaw <= YAW_HI
        assert PITCH_LO <= dev.state.pitch <= PITCH_HI
        assert YAW_LO + SAFE_MARGIN_DEG - 1e-9 <= dev.state.target_yaw <= YAW_HI - SAFE_MARGIN_DEG + 1e-9
        assert PITCH_LO + SAFE_MARGIN_DEG - 1e-9 <= dev.state.target_pitch <= PITCH_HI - SAFE_MARGIN_DEG + 1e-9


def test_sharp_reversal_no_overshoot(dev):
    """极限位置急反向不得冲过目标（打齿的典型成因）。"""
    hi_yaw, hi_pitch = YAW_HI - SAFE_MARGIN_DEG, PITCH_HI - SAFE_MARGIN_DEG
    lo_yaw, lo_pitch = YAW_LO + SAFE_MARGIN_DEG, PITCH_LO + SAFE_MARGIN_DEG

    dev.submit("c1", hi_yaw, hi_pitch, cmd_id=10)
    for _ in range(400):
        dev.step(1 / 100)
    assert abs(dev.state.yaw - hi_yaw) < 1e-6

    dev.submit("c1", lo_yaw, lo_pitch, cmd_id=11)
    for _ in range(400):
        dev.step(1 / 100)
        assert lo_yaw - 1e-6 <= dev.state.yaw <= hi_yaw + 1e-6
    assert abs(dev.state.yaw - lo_yaw) < 1e-6
