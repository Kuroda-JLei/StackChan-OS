"""P4 模拟器运动协议回归：face/motion 指令语义与 PROTOCOL §P4 一致。

背景：本批 sim 新增的 motion 分支曾因调用错位（SimServer._emit_event 不存在）
在 WS handler 内抛 AttributeError 断连且无覆盖。此文件把协议表全部钉死：
成功转移、E_BAD_STATE、E_UNKNOWN_TYPE、人类优先、teach 期拒绝 cmd。
运行：python -m pytest tests/test_p4_sim_motion.py -q
"""

from __future__ import annotations

import json

import pytest

from simulator import SimServer


def send(server, obj) -> dict:
    return server._on_message("c1", json.dumps(obj))


def test_hello_declares_p4_caps():
    hello = SimServer().device.hello("controller")
    assert {"motion", "face"} <= set(hello["caps"])


def test_motion_transitions_broadcast_event():
    s = SimServer()
    assert send(s, {"type": "motion", "cmd": "dance"})["motion"] == "dance"
    events = [e for e in s.device.drain_events() if e["name"] == "motion"]
    assert events and events[0]["mode"] == "dance"

    assert send(s, {"type": "motion", "cmd": "stop"})["motion"] == "idle"
    assert send(s, {"type": "motion", "cmd": "teach_start"})["motion"] == "teach"
    stop = send(s, {"type": "motion", "cmd": "teach_stop"})
    assert stop["motion"] == "idle"
    play = send(s, {"type": "motion", "cmd": "play"})   # teach_stop 模拟已产轨迹
    assert play["motion"] == "play"


def test_bad_state_edges():
    s = SimServer()
    assert send(s, {"type": "motion", "cmd": "play"}).get("code") == "E_BAD_STATE"   # 空轨迹
    assert send(s, {"type": "motion", "cmd": "teach_stop"}).get("code") == "E_BAD_STATE"
    send(s, {"type": "motion", "cmd": "teach_start"})
    assert send(s, {"type": "cmd", "id": 1, "yaw": 0.0, "pitch": 45.0}).get("code") == "E_BAD_STATE"
    assert send(s, {"type": "motion", "cmd": "clear"}).get("code") == "E_BAD_STATE"  # 仅 IDLE 可清
    send(s, {"type": "motion", "cmd": "stop"})
    assert send(s, {"type": "motion", "cmd": "clear"})["type"] == "state"            # idle 下 unchanged 受理


def test_unknown_cmd():
    s = SimServer()
    for cmd in ("backflip", "", None, 123):
        assert send(s, {"type": "motion", "cmd": cmd}).get("code") in ("E_UNKNOWN_TYPE", "E_INVALID_TYPE")


def test_face_switch_and_human_priority():
    s = SimServer()
    assert send(s, {"type": "face", "on": True})["motion"] == "face"
    assert send(s, {"type": "face", "on": "yes"}).get("code") == "E_INVALID_TYPE"
    s.device.state.controller = "c1"
    r = send(s, {"type": "cmd", "id": 2, "yaw": 10.0, "pitch": 40.0})
    assert r["type"] in ("queued", "state")
    assert s.device.state.motion == "idle"        # 人类优先退出跟头
    assert send(s, {"type": "face", "on": False})["motion"] == "idle"


def test_motion_ws_roundtrip_keeps_connection():
    """端到端：WS 上跑 motion 全流程不得抛异常断连（本批缺陷的直接回归）。"""
    import asyncio

    async def run():
        server = await SimServer().start(0, 0)
        import websockets

        try:
            async with websockets.connect(f"ws://127.0.0.1:{server.ws_port}") as ws:
                hello = json.loads(await ws.recv())
                assert hello["type"] == "hello"
                for cmd in ("dance", "stop", "teach_start", "teach_stop", "play", "stop"):
                    await ws.send(json.dumps({"type": "motion", "cmd": cmd}))
                    reply = json.loads(await asyncio.wait_for(ws.recv(), timeout=2))
                    assert reply["type"] in ("state", "event", "error"), reply
        finally:
            await server.stop()

    asyncio.run(run())
