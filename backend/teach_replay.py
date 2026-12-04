# -*- coding: utf-8 -*-
"""teach_replay — 手掰示教关键帧录制/回放（Python 参考实现；固件 motion.cpp 同语义）。

契约：tests/P4_CONTRACT.md §2（唯一真源；先改契约再改实现）。

语义（与固件侧示教示波一致）::

    record(yaw, pitch, t)      手掰采样帧（固件侧由 ReadPos 反馈生成）
    play(elapsed_s) -> pose    按时间取样：帧间线性插值；首前/尾后恒边界帧；
                               时间戳录制时插入排序规范化，回放永不倒退

容量：max_frames 硬上限，满时丢最旧帧（滚动窗口），内存不无界。
状态机：无（纯时间函数）。
"""
from __future__ import annotations

import bisect
import math

# 空录制回放的中位（与 PROTOCOL 归中口径一致），不崩不抛。
CENTER_YAW, CENTER_PITCH = 0.0, 45.0


def _finite(v, fallback):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return fallback
    return f if math.isfinite(f) else fallback


class TeachReplay:
    """关键帧轨迹录制器；帧按时间有序存储，play 为分段线性插值。"""

    def __init__(self, *, max_frames: int = 2000):
        self.max_frames = max(1, int(max_frames))
        self._times: list[float] = []
        self._poses: list[tuple[float, float]] = []

    def record(self, yaw: float, pitch: float, t: float | None = None) -> int:
        """录一帧（t 缺省用单调递增序号兜底）；返回该帧在轨迹中的下标。"""
        y = _finite(yaw, CENTER_YAW)
        p = _finite(pitch, CENTER_PITCH)
        ts = _finite(t, float(len(self._times)))
        i = bisect.bisect_left(self._times, ts)
        if i < len(self._times) and self._times[i] == ts:
            self._poses[i] = (y, p)          # 同刻重录视为修正，保持时间严格递增
            return i
        if len(self._times) >= self.max_frames:
            # 满窗：新帧早于全部已存帧时，它自己就是最旧帧——直接丢弃。
            # 否则丢最旧后所有下标左移 1，返回值随之修正（原实现返回了越界旧下标）。
            if i == 0:
                return -1
            self._times.pop(0)
            self._poses.pop(0)
            i -= 1
        self._times.insert(i, ts)
        self._poses.insert(i, (y, p))
        return i

    def clear(self) -> None:
        self._times.clear()
        self._poses.clear()

    def __len__(self) -> int:
        return len(self._times)

    def play(self, elapsed_s: float) -> dict:
        """按时间取样位姿。空→中位；单帧→恒该帧；越界→恒边界帧。"""
        t = _finite(elapsed_s, self._times[0] if self._times else 0.0)
        n = len(self._times)
        if n == 0:
            return {"yaw": CENTER_YAW, "pitch": CENTER_PITCH}
        if n == 1 or t <= self._times[0]:
            y, p = self._poses[0]
            return {"yaw": y, "pitch": p}
        if t >= self._times[-1]:
            y, p = self._poses[-1]
            return {"yaw": y, "pitch": p}
        i = bisect.bisect_right(self._times, t)
        t0, t1 = self._times[i - 1], self._times[i]
        y0, p0 = self._poses[i - 1]
        y1, p1 = self._poses[i]
        span = t1 - t0
        frac = 0.0 if span <= 0 else (t - t0) / span
        return {"yaw": y0 + (y1 - y0) * frac, "pitch": p0 + (p1 - p0) * frac}
