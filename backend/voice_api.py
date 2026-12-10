# -*- coding: utf-8 -*-
"""voice_api — 浏览器语音上行（麦克风 ASR）路由。

总监架构约束（与 vision_api 同纪律）：app.py 只做装配；本模块自带 `router`
与 `setup(assistant_getter)`，语音链路零逻辑进 app.py。

接口面（REST，本机后台）::

    POST /voice/audio
        请求 JSON: {"pcm_b64": str, "samplerate": int?, "channels": int?, "ms": float?}
          - pcm_b64: **小端 int16 单声道 PCM** 的 base64（浏览器 WebAudio 自采重采样，
            契约同固件 P3 口径：16kHz/mono/16bit；单帧上限 64KB 原始数据）。
          - 可选字段仅用于前端埋点（采样率/时长），后端不重采样、直接喂 ASR。
        响应 200: {"ok": true, "speaking": bool}          音频已入识别管线
        响应 400: {"ok": false, "reason": "..."}          空/超限/坏 base64
        响应 503: {"error": "voice disabled"}             STACKCHAN_VOICE=0

    POST /voice/interrupt   {}  → 立即打断当前 TTS（barge-in，等效用户插话）
        响应 200: {"ok": true, "speaking": false}

    GET /voice/status
        响应 200: {"enabled": bool, "speaking": bool, "asr_ready": bool,
                   "feed_errors": int, "frames_in": int}
        - speaking 用于前端打断按钮态；feed_errors 为 ASR/解码累计异常计数
          （只增不崩，对齐 P3 契约"异常兜底"条款）。

    GET /voice/state        → 状态聚合（供 UI 渲染按钮/指示）
        响应 200: {"speaking": bool, "motion": str, "face_on": bool}
        - motion/face_on 取后台 latest_state（设备 20Hz 流），无设备流时为
          "idle"/false。

行为契约：
1. 音频进入 `VoicePipeline.feed_audio(pcm)`：asr→on_text→AI 回复→TTS→设备
   表情/动作联动，全部复用 voice_assistant 既有编排，本模块不改其语义。
2. 并发安全：feed_audio 本身 await 串行；本模块再做一次 in-flight 互斥
   （同时刻只跑一路识别，多余帧立即 200 丢弃并计数，防止前端连发拖垮 ASR）。
3. 空 pcm / 非 str / 坏 base64 / 超限一律 400，绝不抛 500，异常计数进 feed_errors。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response

from reward_tracker import get_reward

log = logging.getLogger("voice_api")

router = APIRouter()

MAX_PCM_BYTES = 64 * 1024     # 单帧上限：16k/16bit/mono ≤2s

_assistant_getter = None      # callable() -> VoiceAssistant | None（app.py 注入）
_hub_getter = None            # callable() -> Hub | None（/voice/state 聚合用）
_stats = {"frames_in": 0, "feed_errors": 0}
_busy = asyncio.Lock()


def setup(assistant_getter, hub_getter=None) -> None:
    """app.py lifespan 调用：注入 assistant/hub 获取器（支持运行时重建）。"""
    global _assistant_getter, _hub_getter, _filler_warm_task
    _assistant_getter = assistant_getter
    _hub_getter = hub_getter
    # 后台预热垫词池：有事件循环才起（测试/离线导入时不碰网络）。
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _filler_warm_task is None or _filler_warm_task.done():
        _filler_warm_task = loop.create_task(warm_fillers())


@router.post("/voice/audio")
async def voice_audio(payload: dict):
    assistant = _assistant_getter() if _assistant_getter else None
    if assistant is None:
        return JSONResponse({"error": "voice disabled"}, status_code=503)

    b64 = payload.get("pcm_b64", "")
    if not isinstance(b64, str) or not b64:
        _stats["feed_errors"] += 1
        return JSONResponse({"ok": False, "reason": "empty pcm_b64"}, status_code=400)
    # base64 文本长度粗筛（解码后才是真尺寸）；非法字符交给解码器统一拒收。
    if len(b64) > MAX_PCM_BYTES * 2:
        _stats["feed_errors"] += 1
        return JSONResponse({"ok": False, "reason": "pcm too large"}, status_code=400)
    try:
        pcm = base64.b64decode(b64, validate=True)
    except Exception:  # noqa: BLE001 - 坏 base64 属客户端错误
        _stats["feed_errors"] += 1
        return JSONResponse({"ok": False, "reason": "bad base64"}, status_code=400)
    if not pcm or len(pcm) > MAX_PCM_BYTES:
        _stats["feed_errors"] += 1
        return JSONResponse({"ok": False, "reason": "pcm size out of range"}, status_code=400)
    if len(pcm) % 2:
        _stats["feed_errors"] += 1
        return JSONResponse({"ok": False, "reason": "pcm not 16-bit aligned"}, status_code=400)

    _stats["frames_in"] += 1
    # 同刻只跑一路识别；前端连发时多余帧即收即弃（丢的不算错误，只计数）。
    if _busy.locked():
        return JSONResponse({"ok": True, "dropped": True,
                             "speaking": assistant.pipeline.speaking})
    async with _busy:
        try:
            await assistant.pipeline.feed_audio(pcm)
        except Exception as exc:  # noqa: BLE001 - 管线内部已兜底，这里防装配级异常
            _stats["feed_errors"] += 1
            log.warning("voice feed failed: %r", exc)
            return JSONResponse({"ok": False, "reason": "asr failed"}, status_code=500)
    return {"ok": True, "speaking": assistant.pipeline.speaking,
            "frames_in": _stats["frames_in"]}


@router.get("/voice/status")
def voice_status():
    assistant = _assistant_getter() if _assistant_getter else None
    return {
        "enabled": assistant is not None,
        "speaking": bool(assistant and assistant.pipeline.speaking),
        "asr_ready": bool(assistant and assistant.pipeline.asr_ready),
        "feed_errors": _stats["feed_errors"],
        "frames_in": _stats["frames_in"],
    }


@router.post("/voice/interrupt")
async def voice_interrupt():
    """打断当前 TTS（前端"插话"按钮；等效设备 AEC barge-in）。"""
    assistant = _assistant_getter() if _assistant_getter else None
    if assistant is None:
        return JSONResponse({"error": "voice disabled"}, status_code=503)
    assistant.pipeline.interrupt()
    try:
        get_reward().on_barge_in()     # 相处学习：打断播报是一次明确的负反馈
    except Exception:  # noqa: BLE001 - 学习是加分项，绝不拦打断
        pass
    return {"ok": True, "speaking": assistant.pipeline.speaking}


_EMOTION_PROSODY = {
    "happy":     ("+8%", "+6Hz"),
    "surprised": ("+10%", "+10Hz"),
    "sad":       ("-10%", "-5Hz"),
    "sleepy":    ("-16%", "-8Hz"),
    "dizzy":     ("-6%", "+3Hz"),
    "shy":       ("-10%", "-3Hz"),
    "love":      ("-4%", "+4Hz"),
    "angry":     ("+8%", "+4Hz"),
    "curious":   ("+4%", "+6Hz"),
    "proud":     ("+6%", "+2Hz"),
    "focused":   ("+0%", "+0Hz"),
    "neutral":   ("+2%", "+0Hz"),
}
_ALLOWED_VOICES = {
    "zh-CN-XiaoxiaoNeural",
}
_YINPIN_DIR = Path(__file__).resolve().parent.parent / "yinpin"
_YINPIN_MAX = 200   # 缓存上限：超出按 mtime 最旧先清（LRU），避免 yinpin/ 无限膨胀


def _yinpin_evict() -> None:
    try:
        files = [p for p in _YINPIN_DIR.glob("*.mp3") if p.is_file()]
        if len(files) <= _YINPIN_MAX:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        for p in files[: len(files) - _YINPIN_MAX]:
            p.unlink(missing_ok=True)
    except Exception as exc:  # noqa: BLE001
        log.warning("yinpin evict failed: %r", exc)


# ---------- TTSProvider（灵魂进化 模块 4：可插拔语音合成后端） ----------
class TTSProvider:
    """语音合成后端接口：实现者只需给出 name 与 async synth()。

    换声线只换后端，不动路由、缓存与前端——商用情绪流式语音（火山豆包 / MiniMax /
    FishAudio）接这里即可消除播音腔。
    """

    name = "base"

    async def synth(self, text: str, *, emotion: str = "neutral",
                    voice: str | None = None) -> bytes:
        raise NotImplementedError


class EdgeTTSProvider(TTSProvider):
    """默认后端：Edge-TTS 晓晓 + 情绪韵律（rate/pitch）。"""

    name = "edge"

    def __init__(self, voice: str = "zh-CN-XiaoxiaoNeural"):
        self.voice = voice

    async def synth(self, text: str, *, emotion: str = "neutral",
                    voice: str | None = None) -> bytes:
        chosen = voice if voice in _ALLOWED_VOICES else self.voice
        rate, pitch = _EMOTION_PROSODY.get((emotion or "neutral").lower(), ("+2%", "+0Hz"))
        import edge_tts
        comm = edge_tts.Communicate(text, chosen, rate=rate, pitch=pitch)
        chunks = []
        async for msg in comm.stream():
            if msg.get("type") == "audio":
                chunks.append(msg["data"])
        return b"".join(chunks)


_PROVIDERS: dict[str, TTSProvider] = {}


def register_provider(provider: TTSProvider) -> None:
    """注册一个合成后端（同名覆盖）。"""
    _PROVIDERS[str(provider.name).strip().lower()] = provider


def get_provider(name: str | None = None) -> TTSProvider:
    """取合成后端：环境变量 STACKCHAN_TTS_PROVIDER 可一键切换；未注册一律回落 edge。"""
    key = (name or os.environ.get("STACKCHAN_TTS_PROVIDER") or "edge").strip().lower()
    return _PROVIDERS.get(key) or _PROVIDERS["edge"]


register_provider(EdgeTTSProvider())

# 短语气垫词预热池：复杂问题首包稍慢时先瞬发一句过渡，消灭死寂等待。
_FILLERS = ("嗯？", "等一下哦。", "哎呀。", "让我想想…", "唔……", "在呢。")
_filler_audio: dict[str, bytes] = {}
_filler_warm_task: asyncio.Task | None = None


async def warm_fillers() -> int:
    """预热垫词池：把极短口语垫词提前合成进内存。失败只记日志，不影响主链路。"""
    ready = 0
    provider = get_provider()
    for text in _FILLERS:
        if text in _filler_audio:
            ready += 1
            continue
        try:
            audio = await provider.synth(text, emotion="neutral")
        except Exception as exc:  # noqa: BLE001 - 预热是加分项，绝不拖垮启动
            log.warning("垫词预热失败 %s: %r", text, exc)
            continue
        if audio:
            _filler_audio[text] = audio
            ready += 1
    return ready


@router.get("/voice/filler")
async def voice_filler():
    """随机返回一句已预热的语气垫词（audio/mpeg）；池子空且合成失败时 503。"""
    import random
    from urllib.parse import quote
    if not _filler_audio:
        await warm_fillers()
    if not _filler_audio:
        return JSONResponse({"error": "filler unavailable"}, status_code=503)
    text = random.choice(list(_filler_audio))
    return Response(content=_filler_audio[text], media_type="audio/mpeg",
                    headers={"Cache-Control": "no-store",
                             "X-Filler-Text": quote(text)})

@router.get("/voice/tts")
async def voice_tts(text: str = "", emotion: str = "neutral", voice: str = "zh-CN-XiaoxiaoNeural"):
    """情绪化语音合成（后端可插拔，见 TTSProvider），缓存至 yinpin/ 并返回 audio/mpeg。"""
    clean = (text or "").strip()[:300]
    if not clean:
        return JSONResponse({"error": "empty text"}, status_code=400)
    provider = get_provider()
    emo_key = (emotion or "neutral").lower()
    try:
        _YINPIN_DIR.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha1(
            f"{provider.name}|{voice}|{emo_key}|{clean}".encode("utf-8")).hexdigest()[:12]
        prefix = "xiaoxiao" if provider.name == "edge" else provider.name
        cache_path = _YINPIN_DIR / f"{prefix}_{emo_key}_{digest}.mp3"
        if cache_path.exists():
            audio = cache_path.read_bytes()
        else:
            audio = await provider.synth(clean, emotion=emo_key, voice=voice)
            if audio:
                cache_path.write_bytes(audio)
                _yinpin_evict()
        if not audio:
            return JSONResponse({"error": "no audio"}, status_code=503)
        return Response(content=audio, media_type="audio/mpeg",
                        headers={"Cache-Control": "no-store"})
    except Exception as exc:  # noqa: BLE001
        log.warning("voice_tts failed: %r", exc)
        return JSONResponse({"error": "tts unavailable"}, status_code=503)


@router.get("/voice/state")
def voice_state():
    """UI 渲染聚合：说话态 + 动作态 + 跟头态（全部从设备 20Hz 流取）。"""
    assistant = _assistant_getter() if _assistant_getter else None
    hub = _hub_getter() if _hub_getter else None
    st = getattr(hub, "last_state", None) or {}
    return {
        "speaking": bool(assistant and assistant.pipeline.speaking),
        "motion": st.get("motion", "idle"),
        "face_on": bool(st.get("face", False)),
    }
