"""P4 T3 模拟器回归：volume / face_target 的协议语义与 PROTOCOL.md 一致。

钉死三件事：
  1. 音量是 0..100 绝对值，与 mute 独立，非整数就近取整；
  2. face_target 是绝对目标角，行程内受理、行程外整帧拒收；
  3. 500ms 断供交还控制权（回 idle 保持位姿），与 face{on} 互斥，
     人类 cmd 优先，teach 期拒绝。
运行：python -m pytest tests/test_p4_sim_target.py -q
"""

from __future__ import annotations

import json

import pytest

from simulator import ManualClock, SimServer, StackChanDevice


def send(server, obj) -> dict:
    return server._on_message("c1", json.dumps(obj))


def new_server() -> tuple[SimServer, ManualClock]:
    clock = ManualClock()
    return SimServer(StackChanDevice(clock=clock)), clock


def step(server, seconds: float, dt: float = 0.05) -> None:
    for _ in range(int(round(seconds / dt))):
        server.device.step(dt)


def test_hello_declares_t3_caps():
    hello = SimServer().device.hello("controller")
    assert {"volume", "face_target"} <= set(hello["caps"])


# ---------------- volume ----------------

def test_volume_default_reported_in_state():
    s, _ = new_server()
    assert send(s, {"type": "state_req"})["volume"] == 80


def test_volume_rounds_and_echoes():
    s, _ = new_server()
    assert send(s, {"type": "volume", "value": 42.6})["volume"] == 43
    assert s.device.state.volume == 43


@pytest.mark.parametrize("value,expected", [(42.4, 42), (42.5, 43), (0.4, 0), (99.5, 100)])
def test_volume_half_rounds_up(value, expected):
    """0.5 向上取整，与固件 std::lround 及后端校验一致（Python round 是银行家舍入）。"""
    s, _ = new_server()
    assert send(s, {"type": "volume", "value": value})["volume"] == expected


def test_volume_type_and_range_errors():
    s, _ = new_server()
    assert send(s, {"type": "volume", "value": "loud"}).get("code") == "E_INVALID_TYPE"
    assert send(s, {"type": "volume", "value": True}).get("code") == "E_INVALID_TYPE"
    assert send(s, {"type": "volume", "value": None}).get("code") == "E_INVALID_TYPE"
    assert send(s, {"type": "volume", "value": -1}).get("code") == "E_OUT_OF_RANGE"
    assert send(s, {"type": "volume", "value": 101}).get("code") == "E_OUT_OF_RANGE"
    assert s.device.state.volume == 80, "非法帧不得部分执行"


def test_volume_independent_from_mute():
    s, _ = new_server()
    send(s, {"type": "config", "night": False, "mute": True})
    r = send(s, {"type": "volume", "value": 30})
    assert r["muted"] is True and r["volume"] == 30


# ---------------- face_target ----------------

def test_face_target_drives_pose_and_reports_face():
    s, _ = new_server()
    r = send(s, {"type": "face_target", "yaw": 60.0, "pitch": 30.0})
    assert r["type"] == "state"
    assert r["motion"] == "face"
    assert r["target_yaw"] == pytest.approx(60.0)
    step(s, 0.4)
    assert s.device.state.yaw == pytest.approx(60.0, abs=0.5)


def test_face_target_type_and_range_errors():
    s, _ = new_server()
    assert send(s, {"type": "face_target", "yaw": "left", "pitch": 45.0}).get("code") == "E_INVALID_TYPE"
    assert send(s, {"type": "face_target", "yaw": 0.0}).get("code") == "E_INVALID_TYPE"
    assert send(s, {"type": "face_target", "yaw": 200.0, "pitch": 45.0}).get("code") == "E_OUT_OF_RANGE"
    assert send(s, {"type": "face_target", "yaw": 0.0, "pitch": 2.0}).get("code") == "E_OUT_OF_RANGE"
    assert s.device.state.motion == "idle", "非法帧不得进入目标模式"


def test_face_target_rejected_during_teach():
    s, _ = new_server()
    send(s, {"type": "motion", "cmd": "teach_start"})
    assert send(s, {"type": "face_target", "yaw": 0.0, "pitch": 45.0}).get("code") == "E_BAD_STATE"
    assert s.device.state.motion == "teach"


def test_face_target_stale_hands_back_and_holds_pose():
    s, _ = new_server()
    send(s, {"type": "face_target", "yaw": 60.0, "pitch": 45.0})
    step(s, 0.4)
    yaw_at_expiry = s.device.state.yaw
    step(s, 0.3)                       # 累计 0.7s，超过 500ms 保活
    assert s.device.state.motion == "idle", "断供 500ms 后应回 idle"
    held = s.device.state.yaw
    step(s, 0.5)
    assert s.device.state.yaw == pytest.approx(held, abs=1e-6), "交还后位姿必须保持不动"
    assert held == pytest.approx(yaw_at_expiry, abs=5.0), "断供瞬间不得跳变"


def test_target_mode_exits_when_face_switch_arrives():
    """face{on} 后到者接管：目标保活失效，跟头继续。"""
    s, _ = new_server()
    send(s, {"type": "face_target", "yaw": 60.0, "pitch": 45.0})
    assert send(s, {"type": "face", "on": True})["motion"] == "face"
    step(s, 0.7)
    assert s.device.state.motion == "face", "face{on} 后到后不得被目标超时踢回 idle"


def test_face_target_exits_face_follow():
    """face_target 后到者接管：500ms 无新帧即退出，不无限跟头。"""
    s, _ = new_server()
    send(s, {"type": "face", "on": True})
    assert send(s, {"type": "face_target", "yaw": 30.0, "pitch": 45.0})["motion"] == "face"
    step(s, 0.7)
    assert s.device.state.motion == "idle"


def test_human_cmd_preempts_target():
    s, _ = new_server()
    s.device.state.controller = "c1"
    send(s, {"type": "face_target", "yaw": 60.0, "pitch": 45.0})
    r = send(s, {"type": "cmd", "id": 1, "yaw": 10.0, "pitch": 40.0})
    assert r["type"] in ("queued", "state")
    assert s.device.state.motion == "idle"
    step(s, 0.7)
    assert s.device.state.target_yaw == pytest.approx(10.0, abs=1e-6), "人类指令后目标不得复活"


def test_target_yielded_to_playback():
    """PLAY 期间受理但不抢动作：回放结束/stop 后位置由动作决定。"""
    s, _ = new_server()
    send(s, {"type": "motion", "cmd": "teach_start"})
    send(s, {"type": "motion", "cmd": "teach_stop"})
    assert send(s, {"type": "motion", "cmd": "play"})["motion"] == "play"
    r = send(s, {"type": "face_target", "yaw": 50.0, "pitch": 45.0})
    assert r["type"] == "state"
    assert s.device.state.motion == "play", "回放期间不得被目标角抢占"
