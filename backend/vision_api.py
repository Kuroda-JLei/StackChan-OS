# -*- coding: utf-8 -*-
"""vision_api — P4 运动/视觉路由（PROTOCOL P4 + P4_CONTRACT）。

总监架构约束：app.py 只做装配；本模块自带装配函数 `setup(hub)` 与 `router`，
app.py 在 lifespan 里注入 Hub 并 include_router，一行不塞逻辑。

接口面（REST，全部走本机后台，Web 不直连设备）::

    POST /face   {"on": bool}              → 跟头开关（转发设备 face 帧）
    POST /motion {"cmd": teach_start|teach_stop|play|dance|clear|stop}
                                           → 示教/回放/跳舞（转发设备 motion 帧）
    POST /camera/frame {"b64": str,"seq": int,"t": float}
                                           → 设备帧上行（仅 TCP 通道；缓存最新帧）
    GET  /camera/frame                     → 最新 JPEG（image/jpeg，无缓存 404）
    GET  /camera/state                     → VideoStream 状态机快照
    POST /camera/disconnect                → 注入断流（测试/演练退避）
    POST /vision/ask {"question": str}     → VLM 看图问答（无图/离线优雅降级）

设备帧上行纪律（PROTOCOL P4）：绝不走 115200 串口；单帧 ≤64KB，5fps 上限在设备侧，
这里再做一次大小校验防呆。断流退避由 video_stream.VideoStream 承接，Web 只读缓存帧。
"""
from __future__ import annotations

import base64
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

import ai_brain
from video_stream import VideoStream

log = logging.getLogger("vision_api")

router = APIRouter()

MAX_FRAME_B64 = 96 * 1024          # 64KB 原始 → base64 ≤ ~88KB，留余量

# setup() 注入的装配对象（app.py 生命周期内单例）。
_hub = None
_video = VideoStream(max_retries=5, backoff=0.5)
_latest_frame: dict = {"jpeg": b"", "seq": -1, "t": 0.0}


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
    _latest_frame["jpeg"] = jpeg
    _latest_frame["seq"] = int(msg.get("seq", _latest_frame["seq"] + 1))
    _latest_frame["t"] = float(msg.get("t", 0.0))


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
    if not isinstance(b64, str) or not b64 or len(b64) > MAX_FRAME_B64:
        _video.on_frame(b"")               # 空/超限：不计有效帧（video_stream 语义）
        return JSONResponse({"ok": False, "state": _video.state}, status_code=400)
    try:
        jpeg = base64.b64decode(b64, validate=True)
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "reason": "bad base64"}, status_code=400)
    _video.on_frame(jpeg)
    _latest_frame["jpeg"] = jpeg
    _latest_frame["seq"] = int(payload.get("seq", _latest_frame["seq"] + 1))
    _latest_frame["t"] = float(payload.get("t", 0.0))
    return {"ok": True, "state": _video.state, "seq": _latest_frame["seq"]}


@router.get("/camera/frame")
def camera_frame_get():
    if not _latest_frame["jpeg"]:
        return Response(status_code=404)
    return Response(content=_latest_frame["jpeg"], media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})


@router.get("/camera/state")
def camera_state():
    return {"state": _video.state, "retries": _video.retries,
            "next_retry_delay": _video.next_retry_delay(),
            "frame_seq": _latest_frame["seq"]}


@router.post("/camera/disconnect")
async def camera_disconnect():
    delay = _video.on_disconnect()
    return {"state": _video.state, "retry_in": delay}


@router.post("/vision/ask")
async def vision_ask(payload: dict, request: Request):
    question = str(payload.get("question", ""))[:2000]
    frame = _latest_frame["jpeg"] or None
    result = await ai_brain.vision_reply(question, image_jpeg=frame)
    return JSONResponse(result)


def video() -> VideoStream:
    """测试/巡检用只读句柄。"""
    return _video
