# -*- coding: utf-8 -*-
"""voice_assistant — 语音回合集成层：voice_pipeline × ai_brain × memory_store × 设备下发。

总监架构约束：app.py 只做路由/生命周期，集成逻辑在这里；本模块零 FastAPI 依赖，
设备下发通过构造时注入的 async sender（app.py 传 hub.link.send），单向依赖不成环。

一次语音回合（feed_audio 或 feed_text 起）::

    ASR ─▶ on_text ─▶ memory.recall(关键词共振) ─▶ ai_brain.reply(context)
                    └─ emotion 下发（action 白名单过滤后逐帧 cmd）
                    └─ speak(reply.text)（TTS 后台播放；barge-in 由管线处理）
                    └─ memory.remember(对话对) + add_affinity 好感养成

emotion → 灯效不在这里映射：固件收到 emotion 后自动联动 rgb（PROTOCOL §P2 单一真源）；
设备没声明 emotion 能力（hello.caps 缺项）时只发文本+动作位姿。
action 白名单 greet/center/dance/think/nap（P3 骨架巡检观察项：集成层过滤）。

状态机：无内部状态；回合即发即忘的编排函数，并发回合共享同一管线
（speak 串行顶替由 voice_pipeline 保证）。
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Awaitable, Callable, Optional

import ai_brain
import memory_store as memory_store_mod
from voice_pipeline import VoicePipeline

log = logging.getLogger("voice_assistant")

ACTION_WHITELIST = ("greet", "center", "dance", "think", "nap")

# 关键词候选上限（契约 §4.3 建议 ≤24）：滑窗再长也只取前 24 个候选做 LIKE。
_KEYWORD_CAND_LIMIT = 24


def _keywords(text: str) -> list[str]:
    """标点/空白切分 → 中文片段取 2、3 字滑窗；去重保序，上限 24 个候选。"""
    segments = [seg for seg in re.split(r"[\W_]+", text or "", flags=re.UNICODE) if seg]
    seen: list[str] = []
    for seg in segments:
        for width in (2, 3):
            for i in range(len(seg) - width + 1):
                cand = seg[i:i + width]
                if cand not in seen:
                    seen.append(cand)
        if seg not in seen:
            seen.append(seg)
    return seen[:_KEYWORD_CAND_LIMIT]
# 动作位姿逐帧节流：多帧动作一次性连发时，吞帧发生在设备 submit 的
# latest-wins/队列深度 1（不是 backend CMD_MERGE_HZ——动作 cmd 经 link.send 直发），
# 只落末帧等于不动作。间隔 ≥25ms > 设备物理步进 10ms（sim PHYSICS_TICK_HZ=100），
# 各中间位姿进入独立 tick 生效，动作真实可见。
ACTION_FRAME_INTERVAL_S = 0.025

# 动作位姿序列与 web 快捷动作同口径（角度都在 ±123/8..82 安全行程内）。
ACTION_POSES = {
    "greet": [(-16, 52), (16, 54), (0, 48)],
    "center": [(0, 45)],
    "dance": [(-28, 56), (28, 40), (-22, 54), (22, 46), (0, 45)],
    "think": [(24, 62)],
    "nap": [(0, 18)],
}


class VoiceAssistant:
    """把识别文本变成一个有记忆的高情商回合，并驱动设备表情/动作/语音。"""

    def __init__(self, *, pipeline: VoicePipeline,
                 sender: Callable[[dict], Awaitable[None]],
                 store: "Optional[memory_store_mod.MemoryStore]" = None,
                 caps_provider: Callable[[], set[str]] = lambda: set()):
        self.pipeline = pipeline
        self._send = sender
        self._caps = caps_provider
        if store is None:
            # STACKCHAN_DATA_DIR 可指到仓库外；默认 backend/data（已在 .gitignore）。
            data_dir = os.environ.get("STACKCHAN_DATA_DIR", "") or \
                os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
            os.makedirs(data_dir, exist_ok=True)
            store = memory_store_mod.MemoryStore(os.path.join(data_dir, "memory.db"))
        self.store = store
        self.turn = 0
        self._speak_tasks: set[asyncio.Task] = set()   # 持引用防 GC，完成自清
        pipeline.set_on_text(self._on_text)

    # ---------- 回合主流程 ----------

    async def _on_text(self, text: str) -> None:
        self.turn += 1
        context = self._build_context(text)
        result = await ai_brain.reply(text, context=context)
        log.info("voice turn %d: emotion=%s action=%s text=%.40s",
                 self.turn, result["emotion"], result["action"], result["text"])

        await self._drive_device(result)
        self._remember_turn(text, result)
        self._start_speak(result["text"])

    def _build_context(self, user_text: str) -> list[dict]:
        """契约 §4.3 方案 B：关键词命中（按命中数排序）优先 + 最近 3 条兜底，
        合并去重后最多 3 条。召回失败只降级为空上下文，不中断回合。"""
        try:
            hits: dict[int, dict] = {}
            counts: dict[int, int] = {}
            for cand in _keywords(user_text):
                for row in self.store.recall(query=cand, limit=3):
                    hits[row["id"]] = row
                    counts[row["id"]] = counts.get(row["id"], 0) + 1
            # 命中多者优先，同分新者优先；命中的旧事实也排在使用它的最近项之前。
            ranked = sorted(counts, key=lambda i: (-counts[i], -i))
            recent = self.store.recall(limit=3)
            for row in recent:
                if row["id"] not in counts:
                    ranked.append(row["id"])
            picked = [hits[i] for i in ranked[:3] if i in hits]
            picked_ids = {r["id"] for r in picked}
            for row in recent:            # 兜底：无命中也要有最近事实进上下文
                if len(picked) >= 3:
                    break
                if row["id"] not in picked_ids:
                    picked.append(row)
                    picked_ids.add(row["id"])
            return [{"role": "user", "content": r["fact"]} for r in picked]
        except Exception as exc:  # noqa: BLE001 - 记忆故障不影响回复主链路
            log.warning("recall 失败: %r", exc)
            return []

    async def _drive_device(self, result: dict) -> None:
        """emotion/action 下发；能力协商以设备 hello.caps 为准。"""
        emotion = result.get("emotion")
        if emotion and "emotion" in self._caps():
            await self._safe_send({"type": "emotion", "name": emotion})
        action = result.get("action")
        if action in ACTION_WHITELIST:     # cmd 属基础协议，恒可下发
            for i, (yaw, pitch) in enumerate(ACTION_POSES[action]):
                if i:
                    await asyncio.sleep(ACTION_FRAME_INTERVAL_S)   # 躲过 latest-wins 合并
                await self._safe_send({"type": "cmd", "id": f"v{self.turn}",
                                       "yaw": yaw, "pitch": pitch})

    def _remember_turn(self, user_text: str, result: dict) -> None:
        try:
            self.store.remember(f"用户说：{user_text[:120]}", tags=["对话"])
            self.store.remember(f"我回应（{result['emotion']}）：{result['text'][:120]}",
                                tags=["对话", result["emotion"]])
            # 好感养成（契约 §4.4）：只认非 neutral 情绪或**白名单内**的有效动作；
            # 被过滤的幻觉动作不得涨好感，纯兜底（neutral 且无动作）不涨。
            if result.get("emotion") != "neutral" or result.get("action") in ACTION_WHITELIST:
                self.store.add_affinity(0.5)
        except Exception as exc:  # noqa: BLE001
            log.warning("记忆写入失败: %r", exc)

    def _start_speak(self, text: str) -> None:
        task = asyncio.get_running_loop().create_task(self.pipeline.speak(text))
        self._speak_tasks.add(task)
        task.add_done_callback(self._speak_tasks.discard)

    async def _safe_send(self, obj: dict) -> None:
        try:
            await self._send(obj)
        except Exception as exc:  # noqa: BLE001 - 设备链路故障不影响语音本身
            log.warning("设备下发失败 %s: %r", obj.get("type"), exc)

    async def drain(self) -> None:
        """等全部后台播放收尾（测试/退出用）。"""
        while self._speak_tasks:
            await asyncio.gather(*list(self._speak_tasks), return_exceptions=True)

    def close(self) -> None:
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass
