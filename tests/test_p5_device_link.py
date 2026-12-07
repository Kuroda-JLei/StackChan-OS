# -*- coding: utf-8 -*-
"""P5/T1 自动链路测试（device_discovery + device_link + /device/* REST）。

覆盖（SDD §E-131 / 顾问 N-5/N-6）：
  - scan_serial 按 VID 0x303A 过滤；scan_tcp 只收过协议身份校验的候选（N-5-①
    校园网他机只开 8765 不得误判为机身）；hello 校验正/反两例（真 asyncio 服务器）。
  - AutoLink：serial 优先；serial 连续 3 次扫不到切 TCP；TCP 期间 serial 连续
    3 次扫到回切；全灭保持重试；单飞扫描（tick 小于扫描耗时也不叠加）。
  - ManagedLink：空 spec 在 auto 起步合法（_build 明确报错）；retarget 换 spec
    并关当前 client；current 属性给出 kind/label/connected。
  - REST：/device/scan 形状（含 auto 复用其扫描）；/device/connect 坏 spec 400、
    retarget 并停 auto、mode=auto 启动；/device/wifi 离线 503、在线帧内容断言且
    密码不落日志、字节长度校验（中文 SSID 字符数≠字节数）。
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

device_discovery = pytest.importorskip("device_discovery")
device_link = pytest.importorskip("device_link")
app_module = pytest.importorskip("app")
from fastapi.testclient import TestClient  # noqa: E402

SERIAL_CAND = {"id": "serial:COM3", "kind": "serial", "label": "USB 串口 (COM3)"}
TCP_CAND = {"id": "tcp:stackchan.local:8765", "kind": "tcp",
            "label": "Wi-Fi 无线 (stackchan.local)"}


class FakeLink:
    def __init__(self, spec: str = "", connected: bool = True) -> None:
        self.spec = spec
        self._connected = connected
        self.sent: list[dict] = []
        self.targets: list[str] = []

    def connected(self) -> bool:
        return self._connected

    @property
    def current(self) -> dict:
        kind = "tcp" if self.spec.startswith("tcp:") else (
            "serial" if self.spec.startswith("serial:") else "")
        return {"id": self.spec, "kind": kind, "label": self.spec,
                "connected": self._connected}

    async def send(self, msg: dict) -> None:
        if not self._connected:
            raise ConnectionError("link down")
        self.sent.append(msg)

    async def retarget(self, spec: str) -> None:
        self.spec = spec
        self.targets.append(spec)


def make_auto(link, serial_list, tcp_list, debounce=3, tick_s=0.01):
    cache = device_discovery.LastGoodCache(path="")

    async def tcp_scan(cache_arg, active_id=None):
        return list(tcp_list)
    return device_discovery.AutoLink(
        link, cache=cache, tick_s=tick_s, debounce=debounce,
        serial_scanner=lambda: list(serial_list), tcp_scanner=tcp_scan)


# ---------------- 发现与身份校验 ----------------

def test_scan_serial_filters_vid(monkeypatch):
    from serial.tools import list_ports
    fake = [SimpleNamespace(device="COM3", vid=0x303A),
            SimpleNamespace(device="COM4", vid=0x10C4),
            SimpleNamespace(device="COM5", vid=None)]
    monkeypatch.setattr(list_ports, "comports", lambda: fake)
    got = device_discovery.scan_serial()
    assert [c["id"] for c in got] == ["serial:COM3"]
    assert got[0]["label"] == "USB 串口 (COM3)"


async def test_scan_tcp_accepts_only_verified(monkeypatch):
    async def fake_verify(host, port):
        if host == "stackchan.local":
            return {"type": "hello", "fw": "0.3.0", "caps": ["camera"]}
        return None
    monkeypatch.setattr(device_discovery, "verify_tcp_identity", fake_verify)
    monkeypatch.setattr(device_discovery, "_mdns_hosts", lambda: [])
    got = await device_discovery.scan_tcp(cache=device_discovery.LastGoodCache(path=""))
    assert [c["id"] for c in got] == ["tcp:stackchan.local:8765"]


async def test_tcp_identity_accepts_hello():
    async def handler(reader, writer):
        writer.write(b'{"type":"hello","fw":"0.3.0","caps":["camera"]}\n')
        await writer.drain()
        await asyncio.sleep(0.2)
        writer.close()
    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        hello = await device_discovery.verify_tcp_identity(
            "127.0.0.1", port, identity_timeout=0.6)
        assert hello is not None and hello["fw"] == "0.3.0"
    finally:
        server.close()
        await server.wait_closed()


async def test_tcp_identity_rejects_non_protocol_host():
    # 顾问 N-5-①：校园网里 192.168.4.1 只开 8765 的他机不得误判为机身。
    async def handler(reader, writer):
        writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
        await writer.drain()
        await asyncio.sleep(0.2)
        writer.close()
    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        hello = await device_discovery.verify_tcp_identity(
            "127.0.0.1", port, identity_timeout=0.6)
        assert hello is None
    finally:
        server.close()
        await server.wait_closed()


# ---------------- AutoLink 状态机 ----------------

async def test_auto_prefers_serial_when_both_available():
    link = FakeLink(spec="")
    auto = make_auto(link, [SERIAL_CAND], [TCP_CAND])
    await auto._step()
    assert link.targets == ["serial:COM3"]


async def test_auto_switches_to_tcp_after_three_serial_misses():
    link = FakeLink(spec="serial:COM3")
    auto = make_auto(link, [], [TCP_CAND], debounce=3)
    await auto._step()
    await auto._step()
    assert link.targets == []  # 两次掉线仍在去抖窗口内
    await auto._step()
    assert link.targets == ["tcp:stackchan.local:8765"]


async def test_auto_returns_to_serial_after_three_sightings():
    link = FakeLink(spec="tcp:stackchan.local:8765")
    auto = make_auto(link, [SERIAL_CAND], [TCP_CAND], debounce=3)
    await auto._step()
    await auto._step()
    assert link.targets == []
    await auto._step()
    assert link.targets == ["serial:COM3"]


async def test_auto_all_dead_keeps_retrying():
    link = FakeLink(spec="serial:COM3")
    auto = make_auto(link, [], [], debounce=3)
    for _ in range(4):
        await auto._step()
    assert link.targets == []


async def test_auto_scans_never_overlap():
    active = 0
    peak = 0

    async def slow_tcp(cache, active_id=None):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.05)
        active -= 1
        return []
    auto = device_discovery.AutoLink(
        FakeLink(), cache=device_discovery.LastGoodCache(path=""),
        tick_s=0.01, debounce=3, serial_scanner=lambda: [], tcp_scanner=slow_tcp)
    task = asyncio.create_task(auto.run())
    await asyncio.sleep(0.25)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert peak == 1


# ---------------- ManagedLink ----------------

def test_empty_spec_builder_raises():
    async def on_msg(msg, kind=""):
        return None
    link = device_link.ManagedLink("", on_msg)
    with pytest.raises(ConnectionError):
        link._build()


async def test_retarget_closes_client_and_swaps_spec():
    async def on_msg(msg, kind=""):
        return None
    link = device_link.ManagedLink("serial:COM3", on_msg)
    fake_client = SimpleNamespace(connected=True, closed=False)

    def close():
        fake_client.closed = True
        fake_client.connected = False
    fake_client.close = close
    link.client = fake_client
    await link.retarget("tcp:192.168.4.2:8765")
    assert link.spec == "tcp:192.168.4.2:8765"
    assert fake_client.closed
    cur = link.current
    assert cur["kind"] == "tcp" and cur["connected"] is False


def test_describe_spec_labels():
    assert device_link.describe_spec("serial:COM3")["kind"] == "serial"
    assert device_link.describe_spec("tcp:stackchan.local:8765")["label"] == "Wi-Fi 无线 (stackchan.local)"
    assert device_link.describe_spec("")["kind"] == ""


# ---------------- REST /device/* ----------------

class FakeAuto:
    def __init__(self, link):
        self.link = link
        self.started = False
        self.stopped = False
        self.scan_calls = 0

    def start(self):
        self.started = True

    async def stop(self):
        self.stopped = True

    async def scan_once(self):
        self.scan_calls += 1
        return [TCP_CAND]


@pytest.fixture()
def rest():
    client = TestClient(app_module.app)
    fake = FakeLink(spec="serial:COM3")
    hub = SimpleNamespace(link=fake)
    app_module.hub_holder["hub"] = hub
    app_module.auto_holder["auto"] = None
    yield SimpleNamespace(client=client, link=fake, hub=hub)
    app_module.hub_holder["hub"] = None
    app_module.auto_holder["auto"] = None


def test_device_scan_shape(monkeypatch, rest):
    async def fake_scan_all(cache=None, active_id=None):
        return [SERIAL_CAND]
    monkeypatch.setattr(app_module, "scan_all", fake_scan_all)
    r = rest.client.get("/device/scan")
    body = r.json()
    assert r.status_code == 200
    assert body["ok"] is True and body["auto"] is False
    assert body["current"]["kind"] == "serial"
    assert [c["id"] for c in body["candidates"]] == ["serial:COM3"]


def test_device_scan_reuses_auto_scanner(rest):
    auto = FakeAuto(rest.link)
    app_module.auto_holder["auto"] = auto
    r = rest.client.get("/device/scan")
    body = r.json()
    assert body["auto"] is True and auto.scan_calls == 1
    assert [c["id"] for c in body["candidates"]] == ["tcp:stackchan.local:8765"]


def test_device_connect_bad_spec_400(rest):
    r = rest.client.post("/device/connect", json={"link": "ftp://nope"})
    assert r.status_code == 400
    assert r.json()["ok"] is False


def test_device_connect_retargets_and_stops_auto(rest):
    auto = FakeAuto(rest.link)
    app_module.auto_holder["auto"] = auto
    r = rest.client.post("/device/connect", json={"link": "tcp:192.168.4.2:8765"})
    body = r.json()
    assert body["ok"] is True and body["auto"] is False
    assert rest.link.targets == ["tcp:192.168.4.2:8765"]
    assert auto.stopped and app_module.auto_holder["auto"] is None


def test_device_connect_mode_auto_starts_auto(monkeypatch, rest):
    monkeypatch.setattr(app_module, "AutoLink", FakeAuto)
    r = rest.client.post("/device/connect", json={"mode": "auto"})
    body = r.json()
    assert body["ok"] is True and body["auto"] is True
    auto = app_module.auto_holder["auto"]
    assert isinstance(auto, FakeAuto) and auto.started


def test_device_wifi_offline_503(rest):
    rest.link._connected = False
    r = rest.client.post("/device/wifi", json={"ssid": "MyHome", "password": "secret123"})
    assert r.status_code == 503
    assert r.json()["code"] == "E_NOT_READY"


def test_device_wifi_sends_frame_password_not_logged(caplog, rest):
    caplog.set_level(logging.INFO)
    r = rest.client.post("/device/wifi", json={"ssid": "MyHome", "password": "secret123"})
    assert r.json()["ok"] is True
    frame = rest.link.sent[-1]
    assert frame == {"type": "wifi_cfg", "ssid": "MyHome", "password": "secret123"}
    assert "secret123" not in caplog.text


def test_device_wifi_validation(rest):
    # 非字符串 → E_INVALID_TYPE
    r = rest.client.post("/device/wifi", json={"ssid": 12, "password": "secret123"})
    assert r.status_code == 400 and r.json()["code"] == "E_INVALID_TYPE"
    # 空 SSID / 超长 → E_OUT_OF_RANGE
    assert rest.client.post("/device/wifi", json={"ssid": "", "password": "secret123"}).json()["code"] == "E_OUT_OF_RANGE"
    assert rest.client.post("/device/wifi", json={"ssid": "x" * 33, "password": "secret123"}).json()["code"] == "E_OUT_OF_RANGE"
    # 密码 1..7 字节 → E_OUT_OF_RANGE
    assert rest.client.post("/device/wifi", json={"ssid": "MyHome", "password": "short"}).json()["code"] == "E_OUT_OF_RANGE"
    # 中文 SSID 按 UTF-8 字节校验：18 字 ×3B = 54B > 32 → 拒
    assert rest.client.post("/device/wifi", json={"ssid": "路由器" * 6, "password": "secret123"}).json()["code"] == "E_OUT_OF_RANGE"

class FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, obj) -> None:
        self.sent.append(obj)


async def test_controller_released_on_disconnect_promotes_next():
    # T14（并入 T1）：controller 断开即释放并移交下一位客户端（顾问复审补测试）
    hub = app_module.Hub(FakeLink())
    a, b = FakeWs(), FakeWs()
    assert await hub.add(a) == "controller"
    assert await hub.add(b) == "observer"
    await hub.remove(a)
    assert hub.controller is b
    assert b.sent[-1]["type"] == "hello" and b.sent[-1]["role"] == "controller"


async def test_tcp_probes_only_at_switch_decision():
    # 顾问复审：serial 在线期间与 TCP 期间都不做 TCP 身份探测
    calls = []

    async def counting_tcp(cache, active_id=None):
        calls.append(active_id)
        return [TCP_CAND]
    link = FakeLink(spec="serial:COM3")
    auto = device_discovery.AutoLink(
        link, cache=device_discovery.LastGoodCache(path=""),
        tick_s=0.01, debounce=3,
        serial_scanner=lambda: [SERIAL_CAND], tcp_scanner=counting_tcp)
    for _ in range(5):
        await auto._step()
    assert calls == []
    await link.retarget("tcp:stackchan.local:8765")
    for _ in range(3):
        await auto._step()
    assert calls == []


async def test_scan_tcp_skips_active_address(monkeypatch):
    # 顾问复审：活动 tcp 地址不重复探测（在线链路自证），但仍列为候选
    probed = []

    async def fake_verify(host, port):
        probed.append((host, port))
        return {"type": "hello", "fw": "0.3.0", "caps": []}
    monkeypatch.setattr(device_discovery, "verify_tcp_identity", fake_verify)
    monkeypatch.setattr(device_discovery, "_mdns_hosts", lambda: [])
    got = await device_discovery.scan_tcp(
        cache=device_discovery.LastGoodCache(path=""),
        active_id="tcp:192.168.4.1:8765")
    assert ("192.168.4.1", 8765) not in probed
    assert got[0]["id"] == "tcp:192.168.4.1:8765"




async def test_takeover_refused_while_other_controller_is_driving():
    """2026-12-07：原 controller 正在拖摇杆（刚发过 cmd）时不允许抢控制权。"""
    import time as _time
    hub = app_module.Hub(FakeLink())
    a, b = FakeWs(), FakeWs()
    assert await hub.add(a) == "controller"
    assert await hub.add(b) == "observer"
    hub.last_cmd_at = _time.monotonic()
    assert await hub.claim(b) is False
    assert hub.controller is a
    hub.last_cmd_at = 0.0
    assert await hub.claim(b) is True
    assert hub.controller is b
