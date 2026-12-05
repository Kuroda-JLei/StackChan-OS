# -*- coding: utf-8 -*-
"""P4 camera 帧端到端链路门禁（2026-12-04 设计评审条件③：先测试后动工）。

覆盖 design §6 的三条核心缺口：
  1. 端到端：设备 TCP 上行 frame → Hub.on_device_msg（app.py:229-235）→ ingest_frame
     → GET /camera/frame 回 200 image/jpeg。现有测试只到 vision_api 单元级，没覆盖 Hub 路由。
  2. 串口防御：契约规定 115200 串口永不推帧（PROTOCOL.md:119）；serial: 链路收到 frame 时
     后端必须防御性丢弃，不得缓存。
  3. ingest 边界：b64 >96KB / 坏 base64 忽略不计帧、不缓存（与 POST 面行为对齐）。

运行：python -m pytest tests/test_p4_camera_link_e2e.py -q
"""
from __future__ import annotations

import asyncio
import base64
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

vision_api = pytest.importorskip("vision_api")
app_module = pytest.importorskip("app")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0" + b"\x00\x11\x22\x33" * 16 + b"\xff\xd9"
JPEG_B64 = base64.b64encode(JPEG).decode("ascii")


class FakeLink:
    """Hub 需要 spec / connected() / send() / current（T1 frame 门改读 current.kind）。"""

    def __init__(self, spec: str) -> None:
        self.spec = spec

    def connected(self) -> bool:
        return True

    @property
    def current(self) -> dict:
        kind = "tcp" if self.spec.startswith("tcp:") else "serial"
        return {"id": self.spec, "kind": kind, "label": self.spec, "connected": True}

    async def send(self, msg: dict) -> None:  # pragma: no cover - 本测试不触发下行
        pass


@pytest.fixture()
def client() -> TestClient:
    app = FastAPI()
    app.include_router(vision_api.router)
    vision_api._hub = None
    vision_api._video = vision_api.VideoStream(max_retries=5, backoff=0.5)
    vision_api._frames = {s: {"jpeg": b"", "seq": -1, "t": 0.0, "rx": 0.0} for s in vision_api.SOURCES}
    return TestClient(app)


def _ingest_via_hub(spec: str, msg: dict) -> None:
    hub = app_module.Hub(FakeLink(spec))
    asyncio.run(hub.on_device_msg(msg))


# ---------------- 1. 端到端链路 ----------------

def test_tcp_frame_end_to_end(client):
    _ingest_via_hub("tcp:192.168.137.10:8765",
                    {"type": "frame", "fmt": "jpg", "seq": 7, "t": 123.0, "b64": JPEG_B64})
    r = client.get("/camera/frame")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/jpeg")
    assert r.content == JPEG


def test_tcp_frame_updates_seq_and_state(client):
    _ingest_via_hub("tcp:192.168.137.10:8765",
                    {"type": "frame", "fmt": "jpg", "seq": 7, "t": 1.0, "b64": JPEG_B64})
    state = client.get("/camera/state").json()
    assert state["state"] == "live"


# ---------------- 2. 串口防御 ----------------

def test_serial_frame_dropped(client):
    _ingest_via_hub("serial:COM3:115200",
                    {"type": "frame", "fmt": "jpg", "seq": 1, "t": 0.0, "b64": JPEG_B64})
    r = client.get("/camera/frame")
    assert r.status_code == 404  # 串口帧不得进入缓存


# ---------------- 3. ingest 边界 ----------------

def test_oversize_b64_ignored(client):
    big = base64.b64encode(b"\x00" * (97 * 1024)).decode("ascii")  # >96KB 上限
    _ingest_via_hub("tcp:192.168.137.10:8765",
                    {"type": "frame", "fmt": "jpg", "seq": 1, "t": 0.0, "b64": big})
    assert client.get("/camera/frame").status_code == 404


def test_bad_base64_ignored(client):
    _ingest_via_hub("tcp:192.168.137.10:8765",
                    {"type": "frame", "fmt": "jpg", "seq": 1, "t": 0.0, "b64": "!!!not-b64!!!"})
    assert client.get("/camera/frame").status_code == 404


def test_frame_not_broadcast_to_ws_clients(client):
    """帧 blob 绝不广播到 WS 客户端（app.py:230 注释钉死的行为）。"""
    hub = app_module.Hub(FakeLink("tcp:192.168.137.10:8765"))

    class FakeWS:
        def __init__(self):
            self.received = []

        async def send_json(self, msg):
            self.received.append(msg)

    ws = FakeWS()
    hub.clients.add(ws)
    asyncio.run(hub.on_device_msg(
        {"type": "frame", "fmt": "jpg", "seq": 1, "t": 0.0, "b64": JPEG_B64}))
    assert ws.received == []  # 观察者一个 blob 都收不到