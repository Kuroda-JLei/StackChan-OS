# -*- coding: utf-8 -*-
"""WS 心跳/状态请求门禁：主控 ping / state_req 不再落无 id 的 E_NOT_READY。

背景（修复卡）：后端 /ws 收包分支里，主控（controller）发来的 ping / state_req
在「设备链路未连」时会落一帧**没有 id** 的 E_NOT_READY 错误帧。前端把无 id 错误帧
当成设备回执显示（web/js/chat.js 的 showNotice 分支），浏览器每 500ms 一次的心跳
会把真正的原因盖掉——属于误报。

本文件把修复后的行为钉死（被测对象是 app.py 的真实 /ws 端点，走完整 lifespan）：

  - ping：不分角色一律回 pong（带回原 id，若有），链路未连也回，不落 error。
  - state_req：链路未连时优先回 hub.last_state；没有 last_state 就静默（不回 error）。
  - 回归保护：带 id 的其它指令在链路未连时**仍然**回 E_NOT_READY（不能一起被吞掉）。

设备链路用 FakeLink 替身（connected() 恒 False），不碰真实串口/TCP，也不占 8765。

运行：python -m pytest tests/test_ws_ping.py -q
"""
from __future__ import annotations

import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

app_module = pytest.importorskip("app")
vision_api = pytest.importorskip("vision_api")
from fastapi.testclient import TestClient  # noqa: E402


class FakeLink:
    """设备链路替身：未连（connected() 恒 False），send 只记录不外发。"""

    def __init__(self, spec: str = "", on_msg=None) -> None:
        self.spec = spec
        self.on_msg = on_msg
        self.sent: list[dict] = []

    def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    def connected(self) -> bool:
        return False

    async def send(self, msg: dict) -> None:
        self.sent.append(msg)

    @property
    def current(self) -> dict:
        return {"id": self.spec, "kind": "tcp", "label": self.spec, "connected": False}


class FakeAutoLink:
    """替代 device_discovery.AutoLink：测试里不做任何扫描。"""

    def __init__(self, link) -> None:
        self.link = link

    def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass


@pytest.fixture()
def env(monkeypatch):
    """起真 app（lifespan 造 hub），但把设备链路换成未连的 FakeLink。"""
    monkeypatch.setattr(app_module, "ManagedLink", FakeLink)
    monkeypatch.setattr(app_module, "AutoLink", FakeAutoLink)
    monkeypatch.setattr(app_module, "VOICE_ENABLED", False)
    with TestClient(app_module.app) as client:
        hub = app_module.hub_holder["hub"]
        assert hub is not None
        assert not hub.link.connected()   # 本文件的前提：设备链路未连
        try:
            yield client, hub
        finally:
            app_module.hub_holder["hub"] = None
            vision_api._hub = None


def _recv(ws, timeout: float = 5.0) -> dict:
    """带超时的收帧：服务端不回就报错，而不是把整轮测试挂死。"""
    box: dict = {}

    def _run() -> None:
        try:
            box["msg"] = ws.receive_json()
        except BaseException as exc:  # noqa: BLE001 - 原样抛给主线程
            box["exc"] = exc

    worker = threading.Thread(target=_run, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise AssertionError(f"等待回帧超时（{timeout}s）")
    if "exc" in box:
        raise box["exc"]
    return box["msg"]


def _hello(ws) -> dict:
    hello = _recv(ws)
    assert hello["type"] == "hello"
    return hello


# ---------------- ping：一律 pong ----------------

def test_controller_ping_gets_pong_without_error(env):
    """主控 ping（无 id）→ 回 pong，且不夹带 error 帧。"""
    client, _hub = env
    with client.websocket_connect("/ws") as ws:
        assert _hello(ws)["role"] == "controller"
        ws.send_json({"type": "ping", "t": 12.5})
        first = _recv(ws)
        assert first["type"] == "pong"
        assert first["t"] == 12.5
        assert "code" not in first
        # 再发一次：下一个回帧还得是 pong（中间没有偷偷插 error 帧）
        ws.send_json({"type": "ping", "t": 13.0})
        second = _recv(ws)
        assert second["type"] == "pong"
        assert second["t"] == 13.0


def test_observer_ping_gets_pong(env):
    """观察者 ping → 也回 pong（不分角色）。"""
    client, _hub = env
    with client.websocket_connect("/ws?role=observer") as ws:
        assert _hello(ws)["role"] == "observer"
        ws.send_json({"type": "ping", "t": 1.0})
        frame = _recv(ws)
        assert frame["type"] == "pong"
        assert frame["t"] == 1.0
        assert "code" not in frame


def test_ping_echoes_request_id(env):
    """带 id 的 ping → pong 带回原 id（前端按 id 配对）。"""
    client, _hub = env
    with client.websocket_connect("/ws") as ws:
        _hello(ws)
        ws.send_json({"type": "ping", "id": "p-9", "t": 3.0})
        frame = _recv(ws)
        assert frame["type"] == "pong"
        assert frame["id"] == "p-9"
        assert frame["t"] == 3.0


# ---------------- state_req：优先 last_state，没有就静默 ----------------

def test_controller_state_req_without_last_state_is_silent(env):
    """链路未连 + 无 last_state → 不回 error 帧（静默）。"""
    client, hub = env
    assert hub.last_state is None
    with client.websocket_connect("/ws") as ws:
        _hello(ws)
        ws.send_json({"type": "state_req"})
        # 探针：随后的 ping 一定回 pong。若 state_req 落了 error 帧，
        # 下一个收到的就会是那个无 id 的 error，断言会当场失败。
        ws.send_json({"type": "ping", "t": 7.0})
        frame = _recv(ws)
        assert frame["type"] == "pong"
        assert frame.get("code") is None
        assert frame["t"] == 7.0


def test_controller_state_req_returns_last_state_when_link_down(env):
    """链路未连 + 有 last_state → 回状态帧，不是 error 帧。"""
    client, hub = env
    hub.last_state = {"type": "state", "yaw": 1.5, "pitch": 45.0, "battery": 88}
    with client.websocket_connect("/ws") as ws:
        _hello(ws)
        ws.send_json({"type": "state_req"})
        frame = _recv(ws)
        assert frame["type"] == "state"
        assert frame["yaw"] == 1.5
        assert frame["battery"] == 88
        assert "code" not in frame


# ---------------- 回归：带 id 的其它指令仍回 E_NOT_READY ----------------

def test_cmd_with_id_still_gets_e_not_ready(env):
    """带 id 的 cmd 在链路未连时仍然回 E_NOT_READY（别被一起吞掉）。"""
    client, _hub = env
    with client.websocket_connect("/ws") as ws:
        _hello(ws)
        ws.send_json({"type": "cmd", "id": "c-1", "yaw": 0, "pitch": 45})
        frame = _recv(ws)
        assert frame["type"] == "error"
        assert frame["code"] == "E_NOT_READY"
        assert frame["id"] == "c-1"


def test_unknown_frame_with_id_still_gets_e_not_ready(env):
    """带 id 的其它未知帧在链路未连时仍然回 E_NOT_READY。"""
    client, _hub = env
    with client.websocket_connect("/ws") as ws:
        _hello(ws)
        ws.send_json({"type": "face_pose", "id": "p-1"})
        frame = _recv(ws)
        assert frame["type"] == "error"
        assert frame["code"] == "E_NOT_READY"
        assert frame["id"] == "p-1"
