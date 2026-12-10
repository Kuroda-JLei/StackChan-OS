# -*- coding: utf-8 -*-
"""vision_api — P4 运动/视觉路由（PROTOCOL P4 + P4_CONTRACT）。

总监架构约束：app.py 只做装配；本模块自带装配函数 `setup(hub)` 与 `router`，
app.py 在 lifespan 里注入 Hub 并 include_router，一行不塞逻辑。

接口面（REST，全部走本机后台，Web 不直连设备）::

    POST /face   {"on": bool}              → 跟头开关（转发设备 face 帧）
    POST /face/target {"yaw": float, "pitch": float}
                                           → 绝对目标角（转发设备 face_target 帧，T3）
    POST /volume {"value": int 0..100}     → 音量绝对值（转发设备 volume 帧，T3）
    POST /motion {"cmd": teach_start|teach_stop|play|dance|clear|stop}
                                           → 示教/回放/跳舞（转发设备 motion 帧）
    POST /camera/frame {"b64": str,"seq": int,"t": float}
                                           → 设备帧上行（仅 TCP 通道；缓存最新帧）
    GET  /camera/frame                     → 最新 JPEG（image/jpeg，无缓存 404）
    GET  /camera/state                     → VideoStream 状态机快照 + 链路类型（P5 联动引导）
    POST /camera/disconnect                → 注入断流（测试/演练退避）
    POST /vision/ask {"question": str}     → VLM 看图问答（无图/离线优雅降级）

设备帧上行纪律（PROTOCOL P4）：绝不走 115200 串口；单帧 ≤64KB，5fps 上限在设备侧，
这里再做一次大小校验防呆。断流退避由 video_stream.VideoStream 承接，Web 只读缓存帧。
"""
from __future__ import annotations

import base64
import logging
import math

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

import ai_brain
from face_pid import PITCH_MAX, PITCH_MIN, YAW_MAX, YAW_MIN
from video_stream import VideoStream

log = logging.getLogger("vision_api")

router = APIRouter()

MAX_FRAME_B64 = 96 * 1024          # 64KB 原始 → base64 ≤ ~88KB，留余量

# setup() 注入的装配对象（app.py 生命周期内单例）。
_hub = None
_video = VideoStream(max_retries=5, backoff=0.5)
# Per-source frame slots (PROTOCOL P4 frame.source): device slot is fed by the
# TCP device link (ingest_frame) and drives the video_stream backoff state;
# the webcam slot is fed by browser POST /camera/frame and never touches _video.
SOURCES = ("device", "webcam")
STALE_S = 2.0                     # device frame older than this falls back to webcam
_frames: dict = {
    s: {"jpeg": b"", "seq": -1, "t": 0.0, "rx": 0.0} for s in SOURCES
}


import time as _time

def _put(source: str, jpeg: bytes, msg: dict) -> None:
    slot = _frames[source]
    slot["jpeg"] = jpeg
    slot["seq"] = int(msg.get("seq", slot["seq"] + 1))
    slot["t"] = float(msg.get("t", 0.0))
    slot["rx"] = _time.monotonic()

def _pick() -> tuple[bytes, str]:
    """Fresh device frame wins; a stale device slot (>STALE_S) falls back to
    the webcam slot (PROTOCOL P4 frame.source)."""
    dev, web = _frames["device"], _frames["webcam"]
    now = _time.monotonic()
    if dev["jpeg"] and now - dev["rx"] <= STALE_S:
        return dev["jpeg"], "device"
    if web["jpeg"]:
        return web["jpeg"], "webcam"
    return b"", ""

async def ensure_frame(timeout: float = 3.0) -> tuple[bytes, str]:
    """AI 主动「看一眼」时取一帧：先吃现成鲜帧，没有就让固件按需抓拍。

    帧上行按 P4 合约只走 TCP；串口链路再等也不会来帧，因此直接降级空结果，
    把 3s 超时省下来。抓拍命令由 control.cpp 的 camera/snap 分支接收，固件
    回 camera_ack 并异步推一帧 {"type":"frame"}，这里轮询设备槽。
    """
    import asyncio

    jpeg, src = _pick()
    if jpeg:
        return jpeg, src
    if _hub is None or not _hub.link.connected() or _link_kind() != "tcp":
        return b"", ""
    try:
        await _hub.link.send({"type": "camera", "cmd": "snap", "id": "vision-snap"})
    except ConnectionError:
        return b"", ""
    deadline = _time.monotonic() + max(0.5, min(5.0, timeout))
    while _time.monotonic() < deadline:
        await asyncio.sleep(0.1)
        jpeg, src = _pick()
        if jpeg and src == "device":
            return jpeg, src
    return b"", ""


def ingest_frame(msg: dict) -> None:
    """设备 → 后台的 TCP 帧上行（app.py Hub.on_device_msg 调，PROTOCOL §P4 帧路径）。
    b64 ≤64KB 解码即缓存；空/超限/坏 base64 记无效帧，绝不广播到 WS 客户端。
    """
    b64 = msg.get("b64", "")
    if not isinstance(b64, str) or not b64 or len(b64) > MAX_FRAME_B64:
        _video.on_frame(b"")
        return
    try:
        jpeg = base64.b64decode(b64, validate=True)
    except Exception:  # noqa: BLE001
        _video.on_frame(b"")
        return
    _video.on_frame(jpeg)
    _put("device", jpeg, msg)


def setup(hub) -> None:
    """app.py lifespan 调用：注入 Hub（设备链路）；重复调用以最后一次为准。"""
    global _hub
    _hub = hub


async def _forward(msg: dict) -> JSONResponse:
    """把控制帧转给设备，等一帧 state 刷新后回给调用方（/ws cmd 路径同语义）。"""
    import asyncio
    if _hub is None or not _hub.link.connected():
        return JSONResponse({"type": "error", "code": "E_NOT_READY"}, status_code=503)
    try:
        await _hub.link.send(msg)
    except ConnectionError:
        return JSONResponse({"type": "error", "code": "E_NOT_READY"}, status_code=503)
    # link.send 是单向写；设备 20Hz state 广播已经覆盖 /state 视图。
    # 为让调用方立即看到新 motion/face 字段，等一帧 latest_state 刷新（最多 120ms）。
    before = _hub.last_state
    for _ in range(6):
        await asyncio.sleep(0.02)
        if _hub.last_state is not before:
            break
    return JSONResponse(_hub.last_state or {"type": "state"})


@router.post("/face")
async def face(payload: dict):
    on = payload.get("on")
    if not isinstance(on, bool):
        return JSONResponse({"type": "error", "code": "E_INVALID_TYPE"}, status_code=400)
    return await _forward({"type": "face", "on": on})


def _number(v) -> float | None:
    """bool 不算数字；非数字返回 None，由调用方报 E_INVALID_TYPE。

    非有限值（NaN/Inf）按契约走 E_NOT_FINITE，由调用方再判。
    """
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


@router.post("/volume")
async def volume(payload: dict):
    """T3：音量绝对值 0..100（PROTOCOL `volume`）。"""
    v = _number(payload.get("value"))
    if v is None:
        return JSONResponse({"type": "error", "code": "E_INVALID_TYPE"}, status_code=400)
    if not math.isfinite(v):
        return JSONResponse({"type": "error", "code": "E_NOT_FINITE"}, status_code=400)
    n = int(math.floor(v + 0.5))   # 与固件 std::lround 一致：0.5 向上取整
    if n < 0 or n > 100:
        return JSONResponse({"type": "error", "code": "E_OUT_OF_RANGE"}, status_code=400)
    return await _forward({"type": "volume", "value": n})


@router.post("/face/target")
async def face_target(payload: dict):
    """T3：绝对目标角（PROTOCOL `face_target`），行程外整帧拒收。"""
    yaw = _number(payload.get("yaw"))
    pitch = _number(payload.get("pitch"))
    if yaw is None or pitch is None:
        return JSONResponse({"type": "error", "code": "E_INVALID_TYPE"}, status_code=400)
    if not (math.isfinite(yaw) and math.isfinite(pitch)):
        return JSONResponse({"type": "error", "code": "E_NOT_FINITE"}, status_code=400)
    if not (YAW_MIN <= yaw <= YAW_MAX and PITCH_MIN <= pitch <= PITCH_MAX):
        return JSONResponse({"type": "error", "code": "E_OUT_OF_RANGE"}, status_code=400)
    return await _forward({"type": "face_target", "yaw": yaw, "pitch": pitch})


@router.post("/motion")
async def motion(payload: dict):
    cmd = payload.get("cmd")
    allowed = ("teach_start", "teach_stop", "play", "dance", "clear", "stop")
    if cmd not in allowed:
        return JSONResponse({"type": "error", "code": "E_UNKNOWN_TYPE"}, status_code=400)
    return await _forward({"type": "motion", "cmd": cmd})


@router.post("/camera/frame")
async def camera_frame(payload: dict):
    b64 = payload.get("b64", "")
    source = payload.get("source", "webcam")
    if source not in SOURCES:
        return JSONResponse({"type": "error", "code": "E_INVALID_TYPE"}, status_code=400)
    if not isinstance(b64, str) or not b64 or len(b64) > MAX_FRAME_B64:
        return JSONResponse({"ok": False, "state": _video.state}, status_code=400)
    try:
        jpeg = base64.b64decode(b64, validate=True)
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "reason": "bad base64"}, status_code=400)
    # Only the device path drives the backoff state machine (PROTOCOL P4 frame.source).
    if source == "device":
        _video.on_frame(jpeg)
    _put(source, jpeg, payload)
    return {"ok": True, "state": _video.state, "source": source, "seq": _frames[source]["seq"]}


@router.get("/camera/frame")
def camera_frame_get(source: str = ""):
    slot = _frames.get(source) if source else None
    if slot is not None:
        if not slot["jpeg"]:
            return Response(status_code=404)
        jpeg = slot["jpeg"]
    else:
        jpeg, _src = _pick()
        if not jpeg:
            return Response(status_code=404)
    return Response(content=jpeg, media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})


def _link_kind() -> str:
    """当前设备链路类型（serial/tcp/空）。Web 轮询据此给链路相关的引导文案。

    只读视图：Hub 未装配（单测 / 启动早期）或假链路没有 current 时回退空串。
    """
    link = getattr(_hub, "link", None)
    try:
        return str(link.current.get("kind", "")) if link is not None else ""
    except Exception:  # noqa: BLE001 - 状态查询绝不因链路对象异常而 500
        return ""


@router.get("/camera/state")
def camera_state():
    now = _time.monotonic()
    slots = {
        s: {"seq": _frames[s]["seq"],
            "fresh": bool(_frames[s]["jpeg"]) and now - _frames[s]["rx"] <= STALE_S}
        for s in SOURCES}
    # link.kind 让 Web 在 fresh=false 时能分辨「等首帧」还是「串口不推流」
    # （SDD §9 联动引导），无需另外拉 /device/scan。
    return {"state": _video.state, "retries": _video.retries,
            "next_retry_delay": _video.next_retry_delay(), "sources": slots,
            "link": {"kind": _link_kind()}}


@router.post("/camera/disconnect")
async def camera_disconnect():
    delay = _video.on_disconnect()
    return {"state": _video.state, "retry_in": delay}


@router.post("/vision/ask")
async def vision_ask(payload: dict, request: Request):
    question = str(payload.get("question", ""))[:2000]
    frame, _src = _pick()
    frame = frame or None
    result = await ai_brain.vision_reply(question, image_jpeg=frame)
    return JSONResponse(result)


def video() -> VideoStream:
    """测试/巡检用只读句柄。"""
    return _video
