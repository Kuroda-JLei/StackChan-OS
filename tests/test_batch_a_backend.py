# -*- coding: utf-8 -*-
"""Batch A（2026-12-08 台账）后端回归：BE-1 / BE-2 / BE-3 / BE-4 / BE-7。

被测对象是 backend/app.py 的真实 /ws 端点与 device_link 的真实类（走完整 lifespan），
设备链路用 FakeLink 替身——不碰真实串口/TCP，不占 8765/8094。

运行：python -m pytest tests/test_batch_a_backend.py -q
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

app_module = pytest.importorskip("app")
device_link = pytest.importorskip("device_link")
vision_api = pytest.importorskip("vision_api")
from fastapi.testclient import TestClient  # noqa: E402


class FakeLink:
    """设备链路替身：connected() 恒 True，send 只记录不外发。"""

    def __init__(self, spec: str = "", on_msg=None) -> None:
        self.spec = spec
        self.on_msg = on_msg
        self.sent: list[dict] = []

    def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    def connected(self) -> bool:
        return True

    async def send(self, msg: dict) -> None:
        self.sent.append(msg)

    @property
    def current(self) -> dict:
        return {"id": self.spec, "kind": "tcp", "label": self.spec, "connected": True}


class FakeAutoLink:
    """替代 device_discovery.AutoLink：测试里不做任何扫描。"""

    def __init__(self, link) -> None:
        self.link = link

    def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, obj) -> None:
        self.sent.append(obj)


@pytest.fixture()
def env_up(monkeypatch):
    """起真 app（lifespan 造 hub），设备链路换成「已连接」的 FakeLink。"""
    monkeypatch.setattr(app_module, "ManagedLink", FakeLink)
    monkeypatch.setattr(app_module, "AutoLink", FakeAutoLink)
    monkeypatch.setattr(app_module, "VOICE_ENABLED", False)
    with TestClient(app_module.app) as client:
        hub = app_module.hub_holder["hub"]
        assert hub is not None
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


def _wait_until(pred, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return bool(pred())


# ---------------- BE-2：特权帧必须过控制权门禁 ----------------

@pytest.mark.parametrize("frame", [
    {"type": "zero_cal", "id": "z-1"},
    {"type": "config", "id": "c-1", "night": True},
    {"type": "wifi_cfg", "id": "w-1", "ssid": "MyHome", "password": "secret123"},
])
def test_observer_privileged_frames_are_rejected(env_up, frame):
    """observer 发 zero_cal/config/wifi_cfg 一律 E_NOT_CONTROLLER，且不得下设备。"""
    client, hub = env_up
    with client.websocket_connect("/ws?role=observer") as ws:
        assert _hello(ws)["role"] == "observer"
        ws.send_json(frame)
        err = _recv(ws)
        assert err["type"] == "error"
        assert err["code"] == "E_NOT_CONTROLLER"
        assert err["id"] == frame["id"]
    assert frame not in hub.link.sent, f"observer 的特权帧不得下设备：{hub.link.sent}"


@pytest.mark.parametrize("frame", [
    {"type": "zero_cal", "id": "z-2"},
    {"type": "config", "id": "c-2", "night": False},
    {"type": "wifi_cfg", "id": "w-2", "ssid": "MyHome", "password": "secret123"},
])
def test_controller_privileged_frames_still_reach_device(env_up, frame):
    """门禁只拦 observer：controller 的特权帧仍原样下设备。"""
    client, hub = env_up
    with client.websocket_connect("/ws") as ws:
        assert _hello(ws)["role"] == "controller"
        ws.send_json(frame)
        assert _wait_until(lambda: frame in hub.link.sent), \
            f"controller 的特权帧应下设备：{hub.link.sent}"


# ---------------- BE-3：显式 observer 不得接管 ----------------

def test_explicit_observer_cannot_take_over(env_up):
    """?role=observer 发 controller_takeover 必须被拒，主控位不动。"""
    client, hub = env_up
    with client.websocket_connect("/ws") as ctl:
        assert _hello(ctl)["role"] == "controller"
        controller = hub.controller
        with client.websocket_connect("/ws?role=observer") as obs:
            assert _hello(obs)["role"] == "observer"
            obs.send_json({"type": "controller_takeover", "id": "t-9"})
            hello = _recv(obs)
            assert hello["type"] == "hello" and hello["role"] == "observer"
            err = _recv(obs)
            assert err["type"] == "error"
            assert err["code"] == "E_TAKEOVER_DENIED"
            assert err["id"] == "t-9"
            assert hub.controller is controller


# ---------------- BE-7：/state 在 hub 未建时不得 500 ----------------

def test_state_returns_503_before_hub_exists():
    previous = app_module.hub_holder["hub"]
    app_module.hub_holder["hub"] = None
    try:
        client = TestClient(app_module.app)   # 不进 lifespan：hub 尚未创建
        resp = client.get("/state")
        assert resp.status_code == 503
        assert resp.json()["mode"] == "offline"
    finally:
        app_module.hub_holder["hub"] = previous


def test_state_ok_when_hub_exists(env_up):
    client, _hub = env_up
    assert client.get("/state").status_code == 200


# ---------------- BE-1：串口写异常不得杀死下发泵 ----------------

async def test_serial_write_error_becomes_connection_error():
    """pyserial 的 SerialException 继承 OSError，必须翻译成 ConnectionError。"""
    class BoomSerial:
        def write(self, data):
            raise OSError("boom")

    client = device_link._SerialClient("COMX", 115200, lambda *a: None)
    client.ser = BoomSerial()
    client.connected = True
    with pytest.raises(ConnectionError):
        await client.send({"type": "ping"})


async def test_pump_survives_unexpected_send_error():
    """下发泵遇到非 ConnectionError 也不得退出，后续 cmd 仍要下发。"""
    class FlakyLink:
        def __init__(self) -> None:
            self.sent: list[dict] = []
            self.calls = 0

        def connected(self) -> bool:
            return True

        async def send(self, msg: dict) -> None:
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("unexpected boom")   # 非 ConnectionError
            self.sent.append(msg)

    link = FlakyLink()
    hub = app_module.Hub(link)
    ws = FakeWs()
    task = asyncio.create_task(hub.pump_commands())
    try:
        hub.queue_cmd(ws, {"type": "cmd", "id": "c-1", "yaw": 0, "pitch": 45})
        await asyncio.sleep(0.15)
        assert not task.done(), "下发泵被未预期异常杀死了（BE-1 回归）"
        hub.queue_cmd(ws, {"type": "cmd", "id": "c-2", "yaw": 10, "pitch": 45})
        await asyncio.sleep(0.15)
        assert [m["id"] for m in link.sent] == ["c-2"], f"泵存活后应继续下发：{link.sent}"
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


# ---------------- BE-4：初始 ping 必须走 _send_lock ----------------

async def test_initial_ping_goes_through_send_lock():
    link = device_link.ManagedLink("tcp:127.0.0.1:9", lambda *a: None)
    seen: list[tuple] = []

    class RecordingClient:
        def __init__(self) -> None:
            self.connected = True

        async def start(self) -> None:
            pass

        async def send(self, obj: dict) -> None:
            seen.append((obj.get("type"), link._send_lock.locked()))

        def close(self) -> None:
            self.connected = False

    client = RecordingClient()
    link._build = lambda: client
    task = asyncio.create_task(link.run())
    try:
        await asyncio.sleep(0.05)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    assert seen and seen[0][0] == "ping", f"初始 ping 未发出：{seen}"
    assert seen[0][1] is True, "初始 ping 必须持 _send_lock，否则与并发 send 交错（BE-4）"
