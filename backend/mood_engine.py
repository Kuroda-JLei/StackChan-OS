# -*- coding: utf-8 -*-
"""mood_engine — 连续心境状态机（灵魂进化 SDD 模块 2）。

设计要点（精而细）：
- 两个连续维度：``valence`` ∈ [-1, 1]（愉悦：负委屈/正开心）、
  ``arousal`` ∈ [0, 1]（唤醒：低慵懒/高兴奋），都从基线出发。
- 交互只施加「脉冲增量」，随后按半衰期指数回归基线：这是情绪余韵的来源，
  而不是每轮对话抽一次表情。
- 持久化快照写进 ``meta`` 表（``mood_valence`` / ``mood_arousal`` /
  ``mood_last_event_at``），重启不清零；``store=None`` 时纯内存。
- 线程安全：单把 ``RLock`` 串行化所有状态变更与落盘。
- 对外零依赖：本模块不 import ai_brain（避免循环导入），只用内嵌的合法情绪名
  常量，测试里断言它与 ai_brain.EMOTIONS 一致。

状态机：idle → 脉冲 → 指数衰减 → 基线；无异步任务。
"""
from __future__ import annotations

import threading
import time

VALENCE_BASE = 0.15
AROUSAL_BASE = 0.35
HALF_LIFE_S = 900.0             # 15 分钟半衰期（SDD 建议 10~20 分钟）
VALENCE_MIN = -1.0
VALENCE_MAX = 1.0
AROUSAL_MIN = 0.0
AROUSAL_MAX = 1.0

# 仓库现有情绪枚举（真源 backend/ai_brain.py:EMOTIONS，action 注册表不含情绪）。
# 内嵌是为了避免 mood_engine ↔ ai_brain 的循环导入；tests 里做一致性断言。
EMOTIONS = ("neutral", "happy", "surprised", "sad", "sleepy", "dizzy",
            "shy", "love", "angry", "curious", "proud", "focused")

META_VALENCE = "mood_valence"
META_AROUSAL = "mood_arousal"
META_LAST_EVENT = "mood_last_event_at"

# 摸头给一点甜。数值来自 SDD 模块 2。
TOUCH_VALENCE = 0.18
TOUCH_AROUSAL = 0.10
SHAKE_VALENCE = -0.10
SHAKE_AROUSAL = 0.35

# 对话情绪增量表：只认 ai_brain.EMOTIONS 里的键，未知键 = 0 增量。
_SENTIMENT_PULSE = {
    "happy":     (0.20, 0.12),
    "love":      (0.25, 0.10),
    "shy":       (0.12, -0.05),
    "proud":     (0.15, 0.08),
    "curious":   (0.05, 0.15),
    "surprised": (0.0, 0.30),
    "focused":   (0.03, -0.05),
    "sad":       (-0.25, -0.10),
    "angry":     (-0.30, 0.20),
    "dizzy":     (-0.12, 0.25),
    "sleepy":    (-0.05, -0.25),
    "neutral":   (0.0, 0.0),
}

# on_idle：每「分钟」的微量变化（再乘一个随时长饱和的系数，避免无限下坠）
_IDLE_AROUSAL_PER_MIN = 0.012
_IDLE_AROUSAL_FLOOR = 0.10      # 慵懒到底也留一点精神
_IDLE_VALENCE_PER_MIN = 0.004
_IDLE_VALENCE_CAP = 0.12        # 小想念/小委屈的上限，不越俎代庖改人设

_EPS_BASELINE = 0.08            # 接近基线的判定阈值（提示词不注入 / hint 走 neutral）


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _as_float(value):
    """宽松转 float；None/坏值/NaN/Inf 一律 None。"""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f != f or f == float("inf") or f == float("-inf"):
        return None
    return f


class MoodEngine:
    """连续心境：脉冲 + 半衰期回归。所有公开方法线程安全。"""

    def __init__(self, store=None, *, now=time.time):
        self._store = store
        self._now = now
        self._lock = threading.RLock()
        self._valence = VALENCE_BASE
        self._arousal = AROUSAL_BASE
        self._last_event_at = float(self._now())
        self._load()

    # ---------- 持久化 ----------

    def _load(self) -> None:
        """从 meta 读快照；缺键/坏值/无 store 都用基线，绝不抛。"""
        if self._store is None:
            return
        try:
            v = _as_float(self._store.get_meta(META_VALENCE, None))
            a = _as_float(self._store.get_meta(META_AROUSAL, None))
            t = _as_float(self._store.get_meta(META_LAST_EVENT, None))
        except Exception:  # noqa: BLE001 - 老库/异常 store 都不该让灵魂起不来
            return
        if v is not None:
            self._valence = _clamp(v, VALENCE_MIN, VALENCE_MAX)
        if a is not None:
            self._arousal = _clamp(a, AROUSAL_MIN, AROUSAL_MAX)
        if t is not None and t > 0:
            self._last_event_at = t

    def _save(self) -> None:
        if self._store is None:
            return
        try:
            self._store.set_meta(META_VALENCE, repr(float(self._valence)))
            self._store.set_meta(META_AROUSAL, repr(float(self._arousal)))
            self._store.set_meta(META_LAST_EVENT, repr(float(self._last_event_at)))
        except Exception:  # noqa: BLE001 - 落盘失败只丢持久化，不打断交互
            pass

    # ---------- 属性 ----------

    @property
    def valence(self) -> float:
        with self._lock:
            return self._valence

    @property
    def arousal(self) -> float:
        with self._lock:
            return self._arousal

    @property
    def last_event_at(self) -> float:
        with self._lock:
            return self._last_event_at

    # ---------- 内部状态迁移 ----------

    def _apply(self, dv: float, da: float, *, at=None) -> None:
        """施加脉冲：先把上次事件到现在的衰减补齐，再叠加增量并夹紧。"""
        with self._lock:
            ts = float(self._now() if at is None else at)
            self._decay_locked(ts)
            self._valence = _clamp(self._valence + float(dv), VALENCE_MIN, VALENCE_MAX)
            self._arousal = _clamp(self._arousal + float(da), AROUSAL_MIN, AROUSAL_MAX)
            self._last_event_at = float(ts)
            self._save()

    def _decay_locked(self, ts: float) -> None:
        dt = float(ts) - self._last_event_at
        if dt <= 0:
            return
        factor = 0.5 ** (dt / HALF_LIFE_S)
        self._valence = _clamp(
            VALENCE_BASE + (self._valence - VALENCE_BASE) * factor,
            VALENCE_MIN, VALENCE_MAX)
        self._arousal = _clamp(
            AROUSAL_BASE + (self._arousal - AROUSAL_BASE) * factor,
            AROUSAL_MIN, AROUSAL_MAX)

    # ---------- 脉冲接口 ----------

    def on_touch(self, gesture: str = "pet") -> None:
        """摸头：甜一点、精神一点。任何 gesture（含空串/None）都是同一份温柔。"""
        self._apply(TOUCH_VALENCE, TOUCH_AROUSAL)

    def on_shake(self) -> None:
        """摇晃：被晃得有点晕、有点上头。"""
        self._apply(SHAKE_VALENCE, SHAKE_AROUSAL)

    def on_chat_sentiment(self, emotion: str) -> None:
        """按对话情绪名加增量；未知/非字符串 = 0 增量，不抛异常。"""
        key = emotion.strip().lower() if isinstance(emotion, str) else ""
        dv, da = _SENTIMENT_PULSE.get(key, (0.0, 0.0))
        if dv == 0.0 and da == 0.0:
            # 0 增量不动状态、不刷新事件时间，只做衰减补齐，保持时间线纯净。
            with self._lock:
                self._decay_locked(float(self._now()))
            return
        self._apply(dv, da)

    def on_idle(self, minutes: float) -> None:
        """久未理睬：arousal 缓降、valence 轻微下沉；系数随时长饱和。minutes<=0 不动。"""
        m = _as_float(minutes)
        if m is None or m <= 0:
            return
        span = min(float(m), 240.0)
        sat = span / (span + 60.0)          # 0→1 渐近，久坐不越界
        dv = max(-_IDLE_VALENCE_PER_MIN * span * sat, -_IDLE_VALENCE_CAP)
        da = -_IDLE_AROUSAL_PER_MIN * span * sat
        with self._lock:
            ts = float(self._now())
            self._decay_locked(ts)
            if self._arousal + da < _IDLE_AROUSAL_FLOOR:
                da = _IDLE_AROUSAL_FLOOR - self._arousal
            self._valence = _clamp(self._valence + dv, VALENCE_MIN, VALENCE_MAX)
            self._arousal = _clamp(self._arousal + da, AROUSAL_MIN, AROUSAL_MAX)
            self._last_event_at = ts
            self._save()

    def decay(self, now=None) -> None:
        """按半衰期向基线指数衰减；默认用注入时钟的当前时间。"""
        with self._lock:
            ts = float(self._now() if now is None else float(now))
            before = (self._valence, self._arousal)
            self._decay_locked(ts)
            # 只有真的推进了时间才更新事件时间，避免把时间线往后拽。
            if ts > self._last_event_at:
                self._last_event_at = ts
            if before != (self._valence, self._arousal):
                self._save()

    # ---------- 读出 ----------

    def snapshot(self) -> dict:
        with self._lock:
            return {"valence": float(self._valence),
                    "arousal": float(self._arousal),
                    "last_event_at": float(self._last_event_at)}

    def _near_baseline(self) -> bool:
        return (abs(self._valence - VALENCE_BASE) < _EPS_BASELINE
                and abs(self._arousal - AROUSAL_BASE) < _EPS_BASELINE)

    def mood_prompt_block(self) -> str:
        """一句中文心情描述，注入提示词用；接近基线返回空串。"""
        with self._lock:
            if self._near_baseline():
                return ""
            v, a = self._valence, self._arousal
        if v >= 0.55 and a >= 0.55:
            mood = "心情特别好，兴奋得有点静不下来"
        elif v >= 0.55:
            mood = "心里甜丝丝的，有点小开心"
        elif v <= -0.55:
            mood = "有点委屈低落，想被哄一哄"
        elif v <= -0.25:
            mood = "心里有点闷闷的，不太想逞强"
        elif a >= 0.65:
            mood = "被吓到或者被晃得有点上头，心跳还快着"
        elif a <= 0.18:
            mood = "懒懒的、有点犯困，说话会软一点慢一点"
        elif v >= 0.30:
            mood = "心情还不错，语气会轻快一点"
        else:
            mood = "情绪有点起伏，说话带点小脾气"
        return "你现在的状态：" + mood + "（愉悦度 %+.2f，唤醒度 %.2f）。" % (v, a)

    def emotion_hint(self) -> str:
        """给表情屏建议情绪名；只返回仓库现有枚举键，拿不准就 neutral。"""
        with self._lock:
            if self._near_baseline():
                return "neutral"
            v, a = self._valence, self._arousal
        if a >= 0.70 and v <= -0.10:
            return "dizzy"
        if a >= 0.70 and v < 0.30:
            return "surprised"
        if v >= 0.60 and a <= 0.55:
            return "shy"
        if v >= 0.55:
            return "love"
        if v >= 0.20:
            return "happy"
        if v <= -0.55:
            return "sad"
        if v <= -0.25:
            return "angry" if a >= 0.45 else "sad"
        if a <= 0.20:
            return "sleepy"
        return "neutral"
