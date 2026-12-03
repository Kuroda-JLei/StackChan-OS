"""P3 voice_pipeline：mock 语音 + 打断（barge-in）边界。

契约见 tests/P3_CONTRACT.md §3。模块缺失时整文件 skip。
注：更细的「播放中插话立刻截断」需要知道 tts 播放实现，待模块落地后在
本文件补强；当前先用契约级边界确保不崩、不死锁、终态确定。
运行：python -m pytest tests/test_p3_voice_pipeline.py -q
"""

from __future__ import annotations

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

voice_pipeline = pytest.importorskip("voice_pipeline")

VoicePipeline = getattr(voice_pipeline, "VoicePipeline", None)
if VoicePipeline is None:  # pragma: no cover - 契约缺失
    pytest.skip("voice_pipeline 未提供 VoicePipeline 类", allow_module_level=True)


def _new(**kw):
    try:
        return VoicePipeline(**kw)
    except TypeError:
        return VoicePipeline()


def _speaking(vp):
    if hasattr(vp, "speaking"):
        s = vp.speaking
        return bool(s() if callable(s) else s)
    pytest.fail("VoicePipeline 缺少 speaking 属性")


async def test_construct():
    assert _new() is not None


async def test_empty_input_ignored():
    vp = _new()
    await vp.feed_text("")
    assert _speaking(vp) is False


async def test_whitespace_input_ignored():
    vp = _new()
    await vp.feed_text("   \n\t  ")
    assert _speaking(vp) is False


async def test_long_text_no_crash():
    vp = _new()
    await asyncio.wait_for(vp.speak("长" * 100000), timeout=10)
    assert _speaking(vp) is False


async def test_rapid_interrupt_no_deadlock():
    vp = _new()
    for _ in range(100):
        vp.interrupt()
    assert _speaking(vp) is False


async def test_speak_interrupt_interleave_deterministic():
    vp = _new()
    for _ in range(30):
        task = asyncio.create_task(vp.speak("一句话"))
        await asyncio.sleep(0)
        vp.interrupt()
        try:
            await asyncio.wait_for(task, timeout=3)
        except asyncio.CancelledError:
            pytest.fail("契约 §3.4：被打断的 speak 不得把 Cancelled 抛给调用方")
    assert _speaking(vp) is False, "交错打断后 speaking 必须回到 False"


async def test_tts_error_does_not_crash():
    def bad_tts(_text):
        raise RuntimeError("TTS 设备掉线")

    vp = _new(tts=bad_tts)
    try:
        await asyncio.wait_for(vp.speak("测试异常兜底"), timeout=10)
    except RuntimeError:
        pass  # 允许把错误抛出，但不得挂起进程
    assert _speaking(vp) is False


# ---------- ES7210 AEC barge-in 状态机 ----------

async def test_barge_in_cancels_current_speech():
    """TTS 播放中插话：当前播放被取消、speaking 归 False、on_interrupt 恰好一次。"""
    started = asyncio.Event()
    release = asyncio.Event()
    interrupts = []

    async def blocking_tts(_text):
        started.set()
        await release.wait()  # 一直"播放"直到被打断

    vp = _new(tts=blocking_tts, on_interrupt=lambda: interrupts.append(1))
    task = asyncio.create_task(vp.speak("这是一段很长的话"))
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        assert _speaking(vp) is True, "播放开始后 speaking 应为 True"
        vp.interrupt()
        release.set()  # 双保险：即使实现没取消任务，也让它能结束
        try:
            await asyncio.wait_for(task, timeout=3)
        except asyncio.CancelledError:
            pytest.fail("契约 §3.1：被打断的 speak 应正常返回，不得把 Cancelled 抛给调用方")
        assert _speaking(vp) is False, "打断后 speaking 必须为 False"
        assert len(interrupts) == 1, f"on_interrupt 应恰好一次，实际 {len(interrupts)}"
    finally:
        release.set()


async def test_asr_pipeline_emits_text():
    """feed_audio 走 ASR，识别文本经 on_text 回调；空白识别不回调。"""
    if not hasattr(_new(), "feed_audio"):
        pytest.skip("VoicePipeline 未提供 feed_audio（ASR 管道）")

    texts = []

    async def fake_asr(pcm):
        return "" if pcm == b"" else "打开客厅的灯"

    vp = _new(asr=fake_asr, on_text=lambda t: texts.append(t))
    await vp.feed_audio(b"pcm-bytes")
    assert texts and "客厅" in texts[-1], f"ASR 结果未回调，texts={texts}"
    before = len(texts)
    await vp.feed_audio(b"")  # 空白识别不应再回调
    assert len(texts) == before, "空白 ASR 结果不应触发 on_text"

