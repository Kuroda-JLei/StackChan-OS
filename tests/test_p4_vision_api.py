# -*- coding: utf-8 -*-
"""P4 vision_api REST 接口门禁（/face /motion /camera/* /vision/ask）。

背景（2026-12-04 巡检）：backend/vision_api.py 是 P4 运动/视觉的本机后台 REST 面，
app.py 只做装配。此前无自动化覆盖，本文件把其契约钉死在单元级：

  - /face、/motion：非法输入 400；设备未就绪 503 E_NOT_READY；就绪则转发正确的
    设备帧（{"type":"face","on":...} / {"type":"motion","cmd":...}）并回一帧 state。
  - /camera/frame(POST)：空 / 超限 / 坏 base64 400 且计无效帧；合法帧缓存并回 seq。
  - /camera/frame(GET)：无缓存 404；有则 image/jpeg + Cache-Control: no-store。
  - /camera/state、/camera/disconnect：状态机快照与退避（超 max_retries 进 failed）。
  - /vision/ask：无图优雅降级；有图把最新帧字节交给 ai_brain.vision_reply。
  - ingest_frame：设备 TCP 上行路径（合法缓存、无效忽略）。

运行：python -m pytest tests/test_p4_vision_api.py -q
"""
from __future__ import annotations

import base64
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

vision_api = pytest.importorskip("vision_api")
ai_brain = pytest.importorskip("ai_brain")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0" + b"\x00\x11\x22\x33" * 16 + b"\xff\xd9"
JPEG_B64 = base64.b64encode(JPEG).decode("ascii")


class FakeLink:
    def __init__(self, connected: bool = True, fail: bool = False) -> None:
        self._connected = connected
        self.fail = fail
        self.sent: list[dict] = []

    def connected(self) -> bool:
        return self._connected

    async def send(self, msg: dict) -> None:
        if self.fail:
            raise ConnectionError("link down")
        self.sent.append(msg)


class FakeHub:
    def __init__(self, link: FakeLink | None = None, state: dict | None = None) -> None:
        self.link = link or FakeLink()
        self._state = state or {"type": "state", "motion": "idle"}

    @property
    def last_state(self) -> dict:
        # 每次返回新对象：_forward 的「state 是否刷新」判定可在首轮即命中，
        # 避免每个转发用例都固定等满 120ms。
        return dict(self._state)


@pytest.fixture()
def client() -> TestClient:
    app = FastAPI()
    app.include_router(vision_api.router)
    # 每个用例重置模块级装配/缓存，避免用例间串味（与 app 生命周期一致的单例）
    vision_api._hub = None
    vision_api._video = vision_api.VideoStream(max_retries=5, backoff=0.5)
    vision_api._frames = {s: {"jpeg": b"", "seq": -1, "t": 0.0, "rx": 0.0} for s in vision_api.SOURCES}
    return TestClient(app)


# ---------------- /face ----------------

def test_face_invalid_type_400(client):
    r = client.post("/face", json={"on": "yes"})
    assert r.status_code == 400
    assert r.json()["code"] == "E_INVALID_TYPE"


def test_face_not_ready_when_no_hub(client):
    vision_api.setup(None)
    r = client.post("/face", json={"on": True})
    assert r.status_code == 503
    assert r.json()["code"] == "E_NOT_READY"


def test_face_not_ready_when_disconnected(client):
    vision_api.setup(FakeHub(FakeLink(connected=False)))
    r = client.post("/face", json={"on": True})
    assert r.status_code == 503
    assert r.json()["code"] == "E_NOT_READY"


def test_face_forwards_when_connected(client):
    hub = FakeHub()
    vision_api.setup(hub)
    r = client.post("/face", json={"on": True})
    assert r.status_code == 200
    assert hub.link.sent == [{"type": "face", "on": True}]
    assert r.json()["type"] == "state"


def test_face_send_error_maps_503(client):
    vision_api.setup(FakeHub(FakeLink(fail=True)))
    r = client.post("/face", json={"on": False})
    assert r.status_code == 503
    assert r.json()["code"] == "E_NOT_READY"


# ---------------- /volume（T3） ----------------

def test_volume_invalid_type_400(client):
    r = client.post("/volume", json={"value": "loud"})
    assert r.status_code == 400
    assert r.json()["code"] == "E_INVALID_TYPE"


def test_volume_bool_rejected_400(client):
    r = client.post("/volume", json={"value": True})
    assert r.status_code == 400
    assert r.json()["code"] == "E_INVALID_TYPE"


@pytest.mark.parametrize("value", [-1, 101, 1000])
def test_volume_out_of_range_400(client, value):
    r = client.post("/volume", json={"value": value})
    assert r.status_code == 400
    assert r.json()["code"] == "E_OUT_OF_RANGE"


def test_volume_rounds_and_forwards(client):
    hub = FakeHub()
    vision_api.setup(hub)
    r = client.post("/volume", json={"value": 42.6})
    assert r.status_code == 200
    assert hub.link.sent == [{"type": "volume", "value": 43}]


@pytest.mark.parametrize("value,expected", [(42.4, 42), (42.5, 43), (0.4, 0), (99.5, 100)])
def test_volume_rounds_like_firmware(client, value, expected):
    """0.5 必须向上取整，与固件 std::lround 完全一致（Python round 是银行家舍入）。"""
    hub = FakeHub()
    vision_api.setup(hub)
    assert client.post("/volume", json={"value": value}).status_code == 200
    assert hub.link.sent == [{"type": "volume", "value": expected}]


def test_volume_non_finite_400(client):
    # httpx 的 json= 拒绝 NaN/Inf，直接发原始 JSON（服务端 json.loads 接受）。
    r = client.post("/volume", content=b'{"value": NaN}',
                    headers={"content-type": "application/json"})
    assert r.status_code == 400
    assert r.json()["code"] == "E_NOT_FINITE"


def test_volume_not_ready(client):
    vision_api.setup(FakeHub(FakeLink(connected=False)))
    r = client.post("/volume", json={"value": 50})
    assert r.status_code == 503
    assert r.json()["code"] == "E_NOT_READY"


# ---------------- /face/target（T3） ----------------

def test_face_target_invalid_type_400(client):
    r = client.post("/face/target", json={"yaw": "left", "pitch": 45})
    assert r.status_code == 400
    assert r.json()["code"] == "E_INVALID_TYPE"


@pytest.mark.parametrize("yaw,pitch", [(200.0, 45.0), (0.0, 200.0), (-200.0, 45.0), (0.0, -1.0)])
def test_face_target_out_of_range_400(client, yaw, pitch):
    r = client.post("/face/target", json={"yaw": yaw, "pitch": pitch})
    assert r.status_code == 400
    assert r.json()["code"] == "E_OUT_OF_RANGE"


def test_face_target_forwards_when_connected(client):
    hub = FakeHub()
    vision_api.setup(hub)
    r = client.post("/face/target", json={"yaw": 30.0, "pitch": 60.0})
    assert r.status_code == 200
    assert hub.link.sent == [{"type": "face_target", "yaw": 30.0, "pitch": 60.0}]


def test_face_target_non_finite_400(client):
    # httpx 的 json= 拒绝 NaN/Inf，直接发原始 JSON（服务端 json.loads 接受）。
    r = client.post("/face/target", content=b'{"yaw": Infinity, "pitch": 45.0}',
                    headers={"content-type": "application/json"})
    assert r.status_code == 400
    assert r.json()["code"] == "E_NOT_FINITE"


def test_face_target_not_ready(client):
    vision_api.setup(FakeHub(FakeLink(connected=False)))
    r = client.post("/face/target", json={"yaw": 0.0, "pitch": 45.0})
    assert r.status_code == 503
    assert r.json()["code"] == "E_NOT_READY"


# ---------------- /motion ----------------

def test_motion_unknown_cmd_400(client):
    r = client.post("/motion", json={"cmd": "backflip"})
    assert r.status_code == 400
    assert r.json()["code"] == "E_UNKNOWN_TYPE"


@pytest.mark.parametrize("cmd", ["teach_start", "teach_stop", "play", "dance", "clear", "stop"])
def test_motion_allowed_cmds_forward(client, cmd):
    hub = FakeHub()
    vision_api.setup(hub)
    r = client.post("/motion", json={"cmd": cmd})
    assert r.status_code == 200
    assert hub.link.sent == [{"type": "motion", "cmd": cmd}]


def test_motion_not_ready(client):
    vision_api.setup(FakeHub(FakeLink(connected=False)))
    r = client.post("/motion", json={"cmd": "dance"})
    assert r.status_code == 503


# ---------------- /camera/frame ----------------

def test_camera_frame_get_404_when_empty(client):
    assert client.get("/camera/frame").status_code == 404


def test_camera_frame_post_empty_400(client):
    r = client.post("/camera/frame", json={"b64": ""})
    assert r.status_code == 400
    assert r.json()["ok"] is False


def test_camera_frame_post_oversize_400(client):
    r = client.post("/camera/frame", json={"b64": "A" * (vision_api.MAX_FRAME_B64 + 1)})
    assert r.status_code == 400
    assert r.json()["ok"] is False


def test_camera_frame_post_bad_base64_400(client):
    r = client.post("/camera/frame", json={"b64": "!!!not-base64!!!"})
    assert r.status_code == 400
    assert r.json().get("reason") == "bad base64"


def test_camera_frame_post_then_get_roundtrip(client):
    r = client.post("/camera/frame", json={"b64": JPEG_B64, "seq": 7, "t": 123.0})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["seq"] == 7
    # 缺省 source=webcam：只入 webcam 槽，不驱动 _video 状态机（PROTOCOL P4 frame.source）
    assert body["state"] == "idle" and body["source"] == "webcam"
    rd = client.post("/camera/frame", json={"b64": JPEG_B64, "seq": 8, "t": 1.0, "source": "device"})
    assert rd.json()["state"] == "live" and rd.json()["source"] == "device"

    g = client.get("/camera/frame")
    assert g.status_code == 200
    assert g.headers["content-type"] == "image/jpeg"
    assert g.headers.get("cache-control") == "no-store"
    assert g.content == JPEG


# ---------------- /camera/state, /camera/disconnect ----------------

def test_camera_state_snapshot(client):
    r = client.get("/camera/state")
    j = r.json()
    assert set(["state", "retries", "next_retry_delay", "sources"]).issubset(j)
    assert j["state"] == "idle" and j["sources"]["device"]["seq"] == -1


def test_camera_disconnect_backoff_then_failed(client):
    # max_retries=5：前 5 次进 backoff，第 6 次进 failed，之后幂等不再增长
    states = []
    for _ in range(5):
        states.append(client.post("/camera/disconnect").json())
    assert all(s["state"] == "backoff" for s in states)
    assert states[-1]["retry_in"] > 0
    sixth = client.post("/camera/disconnect").json()
    assert sixth["state"] == "failed"
    # 再断一次仍是 failed、计数不增长（幂等）
    v = vision_api.video()
    retries_after = v.retries
    client.post("/camera/disconnect")
    assert v.retries == retries_after


# ---------------- /vision/ask ----------------

def test_vision_ask_no_frame_real_degrades(client):
    # 无缓存帧：真实 ai_brain.vision_reply 走无图降级分支（不触网）
    r = client.post("/vision/ask", json={"question": "你看到什么"})
    assert r.status_code == 200
    j = r.json()
    assert j["emotion"] == "neutral" and j["action"] is None
    assert isinstance(j["text"], str) and j["text"]


def test_vision_ask_with_frame_passes_jpeg(client, monkeypatch):
    captured = {}

    async def fake_vision_reply(question, *, image_jpeg=None, timeout=12.0, **kwargs):
        captured["question"] = question
        captured["image_jpeg"] = image_jpeg
        return {"text": "ok", "emotion": "happy", "action": None}

    monkeypatch.setattr(ai_brain, "vision_reply", fake_vision_reply)
    # 先缓存一帧
    client.post("/camera/frame", json={"b64": JPEG_B64, "seq": 1, "t": 1.0})
    r = client.post("/vision/ask", json={"question": "这是什么"})
    assert r.status_code == 200
    assert r.json()["text"] == "ok"
    assert captured["image_jpeg"] == JPEG
    assert captured["question"] == "这是什么"


# ---------------- ingest_frame（设备 TCP 上行路径） ----------------

def test_ingest_frame_valid_caches(client):
    vision_api.ingest_frame({"b64": JPEG_B64, "seq": 3, "t": 9.0})
    assert vision_api._frames["device"]["jpeg"] == JPEG
    assert vision_api._frames["device"]["seq"] == 3
    assert vision_api.video().state == "live"


def test_ingest_frame_invalid_ignored(client):
    vision_api.ingest_frame({"b64": JPEG_B64, "seq": 3, "t": 9.0})
    snap = dict(vision_api._frames["device"])
    vision_api.ingest_frame({"b64": ""})                       # 空
    vision_api.ingest_frame({"b64": "!!!"})                    # 坏 base64
    vision_api.ingest_frame({"b64": "A" * (vision_api.MAX_FRAME_B64 + 1)})  # 超限
    assert vision_api._frames["device"]["jpeg"] == snap["jpeg"]    # 未被无效帧污染
    assert vision_api._frames["device"]["seq"] == snap["seq"]


def test_setup_and_video_handle(client):
    hub = FakeHub()
    vision_api.setup(hub)
    assert vision_api._hub is hub
    assert isinstance(vision_api.video(), vision_api.VideoStream)
