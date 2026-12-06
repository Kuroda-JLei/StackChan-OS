# -*- coding: utf-8 -*-
"""P5 视觉跟踪与图传一体（SDD §9）门禁。

覆盖两件事：

  1. 双通道 ingest 门控（backend/app.py Hub.on_device_msg + device_link）：串口主控 +
     Wi-Fi TCP 旁观链并存时，帧能否入库只看「帧由哪条链路送达」——tcp 送达必须接收，
     serial 送达必须丢弃（固件不许在 115200 串口推帧，PROTOCOL §P4）。
  2. 前端轮询的「先查 /camera/state 再取帧」静态断言（web/js/chat.js）：无浏览器实测，
     只钉住源码顺序与退避阶梯，防止 404 刷屏回归。

运行：py -3.12 -m pytest tests/test_p5_vision.py -q
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

device_link = pytest.importorskip("device_link")
vision_api = pytest.importorskip("vision_api")
app_module = pytest.importorskip("app")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0" + b"\x00\x11\x22\x33" * 16 + b"\xff\xd9"
JPEG_B64 = base64.b64encode(JPEG).decode("ascii")

ROOT = os.path.join(os.path.dirname(__file__), "..")
CHAT_JS = os.path.join(ROOT, "web", "js", "chat.js")
INDEX_HTML = os.path.join(ROOT, "web", "index.html")


class FakeLink:
    """Hub 只需要 connected() / current / send()（帧门控读送达链路，不读主链路）。"""

    def __init__(self, kind: str) -> None:
        self.main_kind = kind
        self.sent: list[dict] = []

    def connected(self) -> bool:
        return True

    @property
    def current(self) -> dict:
        return {"id": f"{self.main_kind}:fake", "kind": self.main_kind,
                "label": self.main_kind, "connected": True}

    async def send(self, msg: dict) -> None:  # pragma: no cover - 本文件不触发下行
        self.sent.append(msg)


def _reset_vision() -> None:
    vision_api._hub = None
    vision_api._video = vision_api.VideoStream(max_retries=5, backoff=0.5)
    vision_api._frames = {
        s: {"jpeg": b"", "seq": -1, "t": 0.0, "rx": 0.0} for s in vision_api.SOURCES
    }


@pytest.fixture()
def client() -> TestClient:
    _reset_vision()
    api = FastAPI()
    api.include_router(vision_api.router)
    # 不用 with：TestClient 直接构造不跑 lifespan，避免真去开串口/TCP。
    yield TestClient(api)
    app_module.hub_holder["hub"] = None
    _reset_vision()


def _hub(main_kind: str):
    hub = app_module.Hub(FakeLink(main_kind))
    app_module.hub_holder["hub"] = hub
    vision_api.setup(hub)   # /camera/state 的 link 视图由 setup() 注入（与 lifespan 一致）
    return hub


def _frame_line(seq: int = 1) -> bytes:
    return (json.dumps({"type": "frame", "fmt": "jpg", "seq": seq,
                        "t": 1.0, "b64": JPEG_B64}) + "\n").encode()


# ---------------- 双通道 ingest 门控 ----------------

def test_frame_from_tcp_link_is_ingested_even_when_main_link_is_serial(client):
    """串口主控 + TCP 旁观链：帧由 tcp 送达就必须入库（旧门控按主链路类型会丢弃）。"""
    hub = _hub("serial")
    asyncio.run(device_link._dispatch(_frame_line(seq=11), hub.on_device_msg, "tcp"))
    assert vision_api._frames["device"]["jpeg"] == JPEG
    assert vision_api._frames["device"]["seq"] == 11
    state = client.get("/camera/state").json()
    assert state["sources"]["device"]["fresh"] is True
    assert client.get("/camera/frame?source=device").status_code == 200


def test_frame_from_serial_link_is_dropped_even_when_main_link_is_tcp(client):
    """反例：帧由 serial 送达，主链路是 tcp 也不许入库（固件不得在串口推帧）。"""
    hub = _hub("tcp")
    asyncio.run(device_link._dispatch(_frame_line(seq=12), hub.on_device_msg, "serial"))
    assert vision_api._frames["device"]["jpeg"] == b""
    assert vision_api._frames["device"]["seq"] == -1
    assert client.get("/camera/state").json()["sources"]["device"]["fresh"] is False
    assert client.get("/camera/frame?source=device").status_code == 404


def test_missing_link_identity_falls_back_to_current_link(client):
    """直接调 hub.on_device_msg（老路径/其它测试）不带身份时，回退到当前链路类型。"""
    hub = _hub("tcp")
    asyncio.run(hub.on_device_msg({"type": "frame", "seq": 13, "t": 1.0, "b64": JPEG_B64}))
    assert vision_api._frames["device"]["seq"] == 13

    _reset_vision()
    hub = _hub("serial")
    asyncio.run(hub.on_device_msg({"type": "frame", "seq": 14, "t": 1.0, "b64": JPEG_B64}))
    assert vision_api._frames["device"]["jpeg"] == b""


def test_links_carry_their_own_kind():
    """链路身份来自 client 类本身（_dispatch 透传给 on_msg 的第二个参数）。"""
    assert device_link._SerialClient.kind == "serial"
    assert device_link._TcpClient.kind == "tcp"


def test_camera_state_exposes_link_kind(client):
    """Web 需要链路类型来区分「等首帧」与「串口不推流，去配网」。"""
    _hub("serial")
    assert client.get("/camera/state").json()["link"]["kind"] == "serial"
    _reset_vision()
    _hub("tcp")
    assert client.get("/camera/state").json()["link"]["kind"] == "tcp"
    # 未装配 Hub（启动早期）不得 500
    vision_api._hub = None
    assert client.get("/camera/state").json()["link"]["kind"] == ""


# ---------------- 前端轮询静态断言（非浏览器实测） ----------------

def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def test_poll_device_frame_queries_state_before_fetching_frame():
    """SDD §9 防刷屏：pollDeviceFrame 必须先查 /camera/state，fresh 为真才取帧。"""
    src = _read(CHAT_JS)
    start = src.index("async function pollDeviceFrame(")
    end = src.index("function clearDeviceFrame(")
    body = src[start:end]
    assert "/camera/state" in body, "轮询必须先查 /camera/state（不得直取帧）"
    state_at = body.index("/camera/state")
    if "/camera/frame" in body:
        assert state_at < body.index("/camera/frame"), "state 预查必须先于取帧"
    # fresh 判定必须发生在真正 new Image() 之前，否则 404 刷屏照样回归
    assert "fresh" in body and "sources" in body
    assert body.index("fresh") < body.index("new Image(")
    # 无新鲜帧时用退避而不是 600ms 死轮询
    assert "setTimeout" in body
    assert "[600, 1200, 2400, 5000]" in src, "SDD-03 退避阶梯（上限 5s）"


def test_polling_is_driven_by_timeout_not_fixed_interval():
    """固定 setInterval(pollDeviceFrame, 600) 必须消失（退避由链自己续）。"""
    src = _read(CHAT_JS)
    assert "setInterval(pollDeviceFrame" not in src


def test_track_badge_and_wifi_hint_exist_in_markup():
    html = _read(INDEX_HTML)
    assert 'id="fwTrackBadge"' in html and "跟踪中" in html
    assert 'id="fwWifiHint"' in html and "一键配网切无线" in html
    # 复用既有配网面板，不新造流程
    assert 'id="wifiPanel"' in html


def test_track_badge_wired_after_face_toggle():
    src = _read(CHAT_JS)
    start = src.index("async function syncFwTrackState(")
    body = src[start:start + 1600]
    assert "/camera/state" in body and "fresh" in body
    assert "syncFwTrackBadge" in body
    assert "wifiPanel" in src and "connectionDialog" in src
