# -*- coding: utf-8 -*-
"""voice_pipeline — 全双工语音管线：ASR → 文本回调 → TTS 播放 → AEC 打断。

契约：tests/P3_CONTRACT.md §3（唯一真源；先改契约再改实现）。

本轮交付**可注入的 mock 管线**（契约测试全部用 mock asr/tts）；真实引擎
（Faster-Whisper ASR / Edge-TTS 合成 / ES7210 硬件 AEC 参考通道）在 P3 联调轮
通过构造参数接入，本模块不硬依赖任何重引擎包。

打断状态机（barge-in，speaking 的唯一写者是本对象）::

    idle ──speak(text非空)──▶ speaking ──tts 正常播完──▶ idle
                              │
                    interrupt()│ 取消播放任务、触发 on_interrupt 恰好一次、
                              ▼   speak 的 await 正常返回（吞掉 Cancelled）
                            idle

- 并发 speak 串行化：后到的 speak 顶掉前一段播放（等价一次打断）。
- 空/纯空白文本不进入播放；超长文本截断到 MAX_SPEAK_CHARS。
- asr/tts 抛错只记日志，speaking 必回 False，进程不崩。

PSRAM/内存上限（固件侧 audio_link 对齐口径，唯一真源 tests/P3_CONTRACT.md §0，总监定稿）：
PCM 16kHz/mono/16bit；audio_link capture/ref/play 各一个**定帧**环形缓冲
（2KB/帧、64ms、深度 8，16KB/方向，三方向 48KB 硬上限）；
push 只收恰好 2048 字节（半帧/超长一律 reject+计数），pop 部分读同一帧续读不吞帧，
满则丢新写并计数。MAX_SPEAK_CHARS 是本层待播文本字符上限，与音频帧口径分属两层。
"""
from __future__ import annotations

import asyncio
import inspect
import logging

log = logging.getLogger("voice_pipeline")

MAX_SPEAK_CHARS = 2000          # 单条播放文本上限（超出截断）


class VoicePipeline:
    """ASR→on_text 与 speak→tts 的双向管线，支持随时打断。"""

    def __init__(self, *, asr=None, tts=None, on_text=None, on_interrupt=None):
        self._asr = asr                          # (pcm bytes) -> str | Awaitable[str]
        self._tts = tts or self._default_tts     # (text) -> None | Awaitable[None]
        self._on_text = on_text                  # (text) -> None | Awaitable[None]
        self._on_interrupt = on_interrupt        # () -> None
        self._play_task: asyncio.Task | None = None
        self._speaking = False

    # ---------- 对外状态 ----------

    @property
    def speaking(self) -> bool:
        return self._speaking

    @property
    def asr_ready(self) -> bool:
        """是否已注入真实 ASR 引擎（None = 离线 mock 占位）。"""
        return self._asr is not None

    def set_on_text(self, on_text) -> None:
        """集成层回填文本回调（构造时回调需要引用本管线，晚绑定解循环依赖）。"""
        self._on_text = on_text

    # ---------- 播放方向 ----------

    async def speak(self, text: str) -> None:
        """播放一段话；await 到播完或被 interrupt 顶掉为止，正常返回。"""
        if not isinstance(text, str):
            return
        text = text.strip()[:MAX_SPEAK_CHARS]
        if not text:
            return
        self._stop_current(fire_interrupt=True)  # 顶掉上一段 = 一次打断
        task = asyncio.ensure_future(self._play(text))
        self._play_task = task
        self._speaking = True
        try:
            await task
        except asyncio.CancelledError:
            # 播放任务被 interrupt()/新 speak 取消：吞掉，调用方看到正常返回
            if self._play_task is not task and task.cancelled():
                pass
            else:
                raise                            # speak() 自身被外部取消，继续传播
        finally:
            if self._play_task is task:
                self._play_task = None
                self._speaking = False

    async def _play(self, text: str) -> None:
        try:
            result = self._tts(text)
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - TTS 异常兜底：记错误、不崩
            log.warning("TTS 播放失败: %r", exc)

    def interrupt(self) -> None:
        """用户插话 / ES7210 AEC barge-in：立刻停当前播放。"""
        self._stop_current(fire_interrupt=True)

    def _stop_current(self, *, fire_interrupt: bool) -> None:
        """取消在播任务并复位 speaking；打断真实发生时触发 on_interrupt 恰好一次。"""
        task, was_speaking = self._play_task, self._speaking
        self._play_task = None
        self._speaking = False
        if task is not None and not task.done():
            task.cancel()
        if fire_interrupt and was_speaking and self._on_interrupt is not None:
            try:
                self._on_interrupt()
            except Exception as exc:  # noqa: BLE001
                log.warning("on_interrupt 回调异常: %r", exc)

    # ---------- 识别方向 ----------

    async def feed_audio(self, pcm: bytes) -> None:
        """模拟 ES7210 采集帧 → asr → on_text。空白结果不回调。"""
        if self._asr is None or not pcm:
            return
        try:
            text = self._asr(pcm)
            if inspect.isawaitable(text):
                text = await text
        except Exception as exc:  # noqa: BLE001
            log.warning("ASR 识别失败: %r", exc)
            return
        if isinstance(text, str) and text.strip():
            await self._emit_text(text.strip())

    async def feed_text(self, text: str) -> None:
        """识别结果直接进入管线（跳过 ASR），供测试/文本输入用。"""
        if isinstance(text, str) and text.strip():
            await self._emit_text(text.strip())

    async def _emit_text(self, text: str) -> None:
        if self._on_text is None:
            return
        try:
            result = self._on_text(text)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:  # noqa: BLE001
            log.warning("on_text 回调异常: %r", exc)

    # ---------- 默认实现（离线 mock；真实引擎 P3 联调轮注入） ----------

    @staticmethod
    async def _default_tts(text: str) -> None:
        """占位播放：按长度限时（100k 字符也 ≤5s），不阻塞契约测试。"""
        await asyncio.sleep(min(len(text) * 0.01, 5.0))
