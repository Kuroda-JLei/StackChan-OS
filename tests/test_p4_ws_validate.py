# -*- coding: utf-8 -*-
"""T3 WS 路径校验门禁：app.validate_volume / validate_face_target。

背景：浏览器走 /ws 直接下发 volume / face_target 时，app.py 必须先做与固件
同形的校验，非法帧不得转发到设备。此前只有 REST 面（vision_api）有覆盖，
本文件把 app.py 的 T3 校验函数钉死：错误码分级、axis 回执、取整规则。

运行：python -m pytest tests/test_p4_ws_validate.py -q
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

app = pytest.importorskip("app")

LIMITS = {"yaw": (-128.0, 128.0), "pitch": (3.0, 68.0)}


def test_volume_accepts_abs_range():
    for v in (0, 50, 100, 0.0, 100.0):
        assert app.validate_volume({"value": v}) is None


@pytest.mark.parametrize("value,expected", [(42.4, 42), (42.5, 43), (0.4, 0), (99.5, 100)])
def test_volume_rounds_like_firmware(value, expected):
    """0.5 向上取整，与固件 std::lround 一致（Python round 是银行家舍入）。"""
    msg = {"value": value}
    assert app.validate_volume(msg) is None
    assert msg["value"] == expected


def test_volume_rejects_bad_values():
    assert app.validate_volume({"value": "loud"}) == "E_INVALID_TYPE"
    assert app.validate_volume({"value": True}) == "E_INVALID_TYPE"
    assert app.validate_volume({}) == "E_INVALID_TYPE"
    assert app.validate_volume({"value": float("nan")}) == "E_NOT_FINITE"
    assert app.validate_volume({"value": float("inf")}) == "E_NOT_FINITE"
    assert app.validate_volume({"value": -1}) == "E_OUT_OF_RANGE"
    assert app.validate_volume({"value": 101}) == "E_OUT_OF_RANGE"


def test_face_target_accepts_travel():
    assert app.validate_face_target({"yaw": 0.0, "pitch": 45.0}, LIMITS) == (None, None)
    assert app.validate_face_target({"yaw": -128.0, "pitch": 68.0}, LIMITS) == (None, None)


def test_face_target_reports_axis_and_code():
    assert app.validate_face_target({"yaw": 200.0, "pitch": 45.0}, LIMITS) == ("E_OUT_OF_RANGE", "yaw")
    assert app.validate_face_target({"yaw": 0.0, "pitch": 2.0}, LIMITS) == ("E_OUT_OF_RANGE", "pitch")
    assert app.validate_face_target({"yaw": "left", "pitch": 45.0}, LIMITS) == ("E_INVALID_TYPE", "yaw")
    assert app.validate_face_target({"yaw": float("nan"), "pitch": 45.0}, LIMITS) == ("E_NOT_FINITE", "yaw")


def test_face_target_rejects_partial_frame():
    """缺一个轴就整帧拒收，绝不部分执行。"""
    assert app.validate_face_target({"yaw": 0.0}, LIMITS) == ("E_INVALID_TYPE", "pitch")
    assert app.validate_face_target({"pitch": 45.0}, LIMITS) == ("E_INVALID_TYPE", "yaw")
