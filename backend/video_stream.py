# -*- coding: utf-8 -*-
"""video_stream — 第一人称视频流断连恢复状态机（Python 参考实现）。

契约：tests/P4_CONTRACT.md §3（唯一真源；先改契约再改实现）。本模块是**纯同步状态机**，
调度/定时器由调用方（app.py 或测试）驱动——不创建任何异步任务，故抖动场景零句柄泄漏。

状态机::

    idle ──on_connect()──▶ connecting ──on_frame(non-empty)──▶ live
     ▲   ◀──on_disconnect()──┐            │(断开→backoff)
     │                      ▼            ▼
     └────(on_connect)──── backoff ──(超过 max_retries)──▶ failed
                            │
                 next_retry_delay() 指数退避：backoff×2^n，封顶 MAX_BACKOFF_S

退避：on_disconnect 计数+1，延迟 = min(backoff * 2**(n-1), MAX_BACKOFF_S)，单调不减；
达到 max_retries 后 state=failed，后续调用幂等不再增长。
on_connect 成功链路清零退避计数（恢复视为一次新的会话）。
"""
from __future__ import annotations

import math

MAX_BACKOFF_S = 60.0            # 退避硬上限（不无限增长）


class VideoStream:
    """帧/连接事件驱动的链路状态机；调用方按 next_retry_delay() 定时重连。"""

    def __init__(self, *, max_retries: int = 5, backoff: float = 0.5):
        self.max_retries = max(0, int(max_retries))
        self.backoff = max(0.0, float(backoff))
        self._state = "idle"
        self._retries = 0

    # ---------- 事件入口 ----------

    def on_frame(self, data: bytes) -> None:
        """收到非空帧即 live；空帧忽略（不计有效帧、不改状态）。"""
        if isinstance(data, (bytes, bytearray)) and len(data) > 0:
            self._state = "live"
            self._retries = 0

    def on_connect(self) -> None:
        """发起重连。failed 后不再复活（防无限重试）；其余进入 connecting。"""
        if self._state != "failed":
            self._state = "connecting"

    def on_disconnect(self) -> float:
        """链路断开：进入 backoff，返回下次重试延迟（秒）；超限进 failed。

        幂等：连续断开不重复计数 beyond cap；failed 后仍返回当前退避值。
        """
        if self._state == "failed":
            return self._delay_for(self._retries)
        self._retries += 1
        if self._retries > self.max_retries:
            self._state = "failed"
        else:
            self._state = "backoff"
        return self._delay_for(self._retries)

    # ---------- 查询 ----------

    @property
    def state(self) -> str:
        return self._state

    @property
    def retries(self) -> int:
        """当前连续重试计数（live/on_connect 成功链路会清零）。"""
        return self._retries

    def next_retry_delay(self) -> float:
        """当前退避时长（live/idle 下为 0）。"""
        return 0.0 if self._retries == 0 else self._delay_for(self._retries)

    # ---------- 内部 ----------

    def _delay_for(self, attempt: int) -> float:
        a = max(1, min(attempt, 64))                   # 防 2**n 溢出
        return min(self.backoff * float(2 ** (a - 1)), MAX_BACKOFF_S)
