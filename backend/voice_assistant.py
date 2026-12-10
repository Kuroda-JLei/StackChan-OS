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
action 门禁两道：通道能力门 ACTION_WHITELIST（注册表派生：全部 gesture + look:<dir>）+
策略门 AUTONOMOUS_ACTIONS（AI 自主只放行 nod/tilt/greet/think）。

状态机：无内部状态；回合即发即忘的编排函数，并发回合共享同一管线
（speak 串行顶替由 voice_pipeline 保证）。
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Awaitable, Callable

import action_registry
import ai_brain
import daypart
import memory_store as memory_store_mod
import policy_bandit
import reward_tracker
from chat_service import (ACTION_INTENT, AUTONOMOUS_ACTIONS, BANDIT_ON, NEGATION,
                          _emotion_hold_ms, get_mood)
from voice_pipeline import VoicePipeline

log = logging.getLogger("voice_assistant")

# N75：语音通路动作白名单/位姿序列全部由注册表派生（原来那两份硬拷贝已删）。
# 白名单 = type=gesture 的动作名 + look:<dir> 方向原语。裸 look/nudge 不收：
# _frames_for 对它们返回 []，收进来等于静默 no-op 还照计好感（N75 门禁）。
ACTION_WHITELIST = tuple(
    name for name, act in action_registry.actions().items() if act.get("type") == "gesture"
) + tuple("look:" + d for d in action_registry.directions())


def _derived_poses():
    """注册表派生逐帧位姿：relative 手势按中心基线(0,45)偏移，absolute 用绝对位姿。

    无 state 的语音通路没有「当前位姿」，故 relative 一律以中心位姿为基线——
    这也是固件 motion 原语触发时的基线约定（PROTOCOL §动作注册表）。
    """
    poses = {}
    for name, act in action_registry.actions().items():
        steps = act.get("steps") or []
        if not steps:
            continue
        if act.get("space") == "absolute":
            poses[name] = [(int(s[0]), int(s[1])) for s in steps]
        else:
            poses[name] = [(int(s[0]), 45 + int(s[1])) for s in steps]
    return poses


ACTION_POSES = _derived_poses()


def _frames_for(action):
    """动作 -> 逐帧位姿（look 方向取注册表目标角，未定轴按中心基线补齐）。"""
    parts = str(action).split(":")
    if len(parts) == 2 and parts[0] == "look":
        ty, tp = action_registry.direction_target(parts[1])
        return [(0 if ty is None else ty, 45 if tp is None else tp)]
    return ACTION_POSES.get(parts[0]) or []

# 召回口径唯一真源在 memory_store（契约 §5.1）：keywords/recall_context 由其实现，
# 本模块与 chat_service 一律委托，不再各自维护第二份切词/召回逻辑。
# 动作位姿逐帧节流：多帧动作一次性连发时，吞帧发生在设备 submit 的
# latest-wins/队列深度 1（不是 backend CMD_MERGE_HZ——动作 cmd 经 link.send 直发），
# 只落末帧等于不动作。间隔 ≥25ms > 设备物理步进 10ms（sim PHYSICS_TICK_HZ=100），
# 各中间位姿进入独立 tick 生效，动作真实可见。
ACTION_FRAME_INTERVAL_S = 0.025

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
        self.stage: str | None = None   # BE-6：P6 好感阶段（只升不降，见 ai_brain.resolve_stage）
        self._arm = None                # 本轮策略臂（BANDIT_ON 时由 _pick_arm 选出）
        self._speak_tasks: set[asyncio.Task] = set()   # 持引用防 GC，完成自清
        pipeline.set_on_text(self._on_text)

    # ---------- 回合主流程 ----------

    async def _on_text(self, text: str) -> None:
        # BE-6：回合号用局部变量——await 期间可能有并发回合进来，先自增 self.turn 再读
        # 会串号（日志与 cmd id 都会指到别的回合上）。
        self.turn += 1
        turn_id = self.turn
        # 相处学习：先给上一轮结账（10s 内连聊加分/吐槽扣分），再开本轮。
        self._learn_user_text(text)
        self._arm = self._pick_arm(text)
        soul = self._arm_soul()
        context = self._build_context(text)
        affinity, stage, body = self._persona()
        mood = self._mood_block()
        box = {"early": None, "rest": None, "ready": asyncio.Event()}
        if ai_brain.reply is getattr(ai_brain, "_DEFAULT_REPLY", None):
            # 灵魂进化 模块 3：语音端也走流式——首句凑齐就先播，不等整段 JSON。
            result = await ai_brain.reply_stream(
                text, context=context, include_status=True,
                affinity=affinity, stage=stage, body=body, mood=mood, soul=soul,
                on_sentence=lambda s, _e: self._on_first_sentence(s, box))
        else:
            # 测试/自定义实现替换了 reply：保持原调用口径，不走流式。
            result = await ai_brain.reply(text, context=context, include_status=True,
                                          affinity=affinity, stage=stage, body=body,
                                          mood=mood, soul=soul)
        log.info("voice turn %d: emotion=%s action=%s source=%s text=%.40s",
                 turn_id, result["emotion"], result["action"],
                 result.get("source", "?"), result["text"])

        # 相处学习：在开口前登记策略，播报期间的打断/摸头才落得到这条窗口上。
        self._learn_reply(text, result)

        # SDD §五-2：先开口，动作并行下发——不让舵机步进挡住 TTS。
        self._speak_result(result, box)
        action = await self._drive_device(result, text, turn_id=turn_id)
        self._remember_turn(text, result, action)

    def _mood_block(self):
        """灵魂进化 模块 2：当前心境 -> 一句自然语言注入提示词；不可用时降级 None。"""
        try:
            engine = get_mood(self.store)
            if engine is None:
                return None
            engine.decay()
            return engine.mood_prompt_block() or None
        except Exception as exc:  # noqa: BLE001 - 心境故障不影响语音回合
            log.warning("心境读取失败: %r", exc)
            return None

    async def _on_first_sentence(self, sentence, box) -> None:
        """流式首句抢跑：首句一到就开播，不等整段。"""
        if box["early"] is not None or not isinstance(sentence, str) or not sentence.strip():
            return
        box["early"] = sentence
        task = asyncio.get_running_loop().create_task(self._speak_chain(sentence, box))
        self._speak_tasks.add(task)
        task.add_done_callback(self._speak_tasks.discard)

    async def _speak_chain(self, sentence, box) -> None:
        """首句播完再播余下部分——两段必须串行：voice_pipeline 的后一次 speak 会顶掉
        前一次，并发播会把首句掐掉。ready 等 30s 兜底，避免回合异常时永久挂住。"""
        try:
            await self.pipeline.speak(sentence)
            await asyncio.wait_for(box["ready"].wait(), timeout=30)
            rest = box.get("rest")
            if rest:
                await self.pipeline.speak(rest)
        except Exception as exc:  # noqa: BLE001
            log.warning("语音播放失败: %r", exc)

    def _speak_result(self, result, box) -> None:
        """整段到齐：首句已在播就只补余下部分，否则整段播。"""
        full = str(result.get("text", ""))
        early = box["early"]
        if early is None:
            self._start_speak(full)
            return
        idx = full.find(early)
        box["rest"] = full[idx + len(early):].strip() if idx >= 0 else ""
        box["ready"].set()

    def _build_context(self, user_text: str) -> list[dict]:
        """契约 §4.3 方案 B / §5.1：委托 memory_store.recall_context（唯一召回口径）。
        召回失败只降级为空上下文，不中断回合。"""
        try:
            return memory_store_mod.recall_context(self.store, user_text)
        except Exception as exc:  # noqa: BLE001 - 记忆故障不影响回复主链路
            log.warning("recall 失败: %r", exc)
            return []

    def _persona(self):
        """BE-6：与 chat_service._persona 同口径——好感阶段（P6/N52）；任一环节失败只降级。

        body（身体快照）本通路没有 provider（语音侧无 hub 状态源），按契约显式传 None，
        不编造快照。
        """
        affinity = stage = body = None
        try:
            if self.store is not None:
                affinity = float(self.store.get_affinity())
            if affinity is not None:
                self.stage = ai_brain.resolve_stage(self.stage, affinity)
                stage = self.stage
        except Exception as exc:  # noqa: BLE001 - 人格注入失败不得拦住语音回合
            log.warning("人格阶段计算失败: %r", exc)
            affinity = stage = None
        return affinity, stage, body

    async def _drive_device(self, result: dict, user_text: str = "", *, turn_id: int | None = None):
        """emotion/action 下发；能力协商以设备 hello.caps 为准。返回实际执行的动作。

        动作门禁（与 chat_service 同口径）：用户明确指令（ACTION_INTENT）或 AI 自主的
        轻量陪伴动作（AUTONOMOUS_ACTIONS）才放行；命中 NEGATION 一律不下发；
        再过白名单 + 注册表合法性两道门禁拦幻觉名。
        """
        emotion = result.get("emotion")
        if emotion and "emotion" in self._caps():
            # BE-6：补 hold_ms——与 chat_service 同一口径（按句长估读速）。固件缺省只保持
            # 4.5s，长回复说到一半屏就回落 neutral，正是「语音有、表情没变」的一半成因。
            await self._safe_send({"type": "emotion", "name": emotion,
                                   "hold_ms": _emotion_hold_ms(result.get("text", ""))})
        candidate = result.get("action")
        negated = bool(NEGATION.search(user_text))
        explicit = bool(ACTION_INTENT.search(user_text)) and not negated
        # SDD §五-2：闲聊里 AI 的轻量陪伴动作同样放行；用户明确否定时一律不下发。
        allowed = explicit or (not negated and candidate in AUTONOMOUS_ACTIONS)
        # 双重门禁：白名单 + 注册表合法性（拦 gesture 带参数、未知方向等幻觉名）。
        action = candidate if (allowed and candidate in ACTION_WHITELIST
                               and action_registry.is_action(candidate)) else None
        if action:
            # 固件支持 motion 原语时一帧到位（手势合成在固件侧）；否则逐帧回落。
            gesture = action_registry.channel(action) == "motion"
            if gesture and "motion" in self._caps():
                await self._safe_send({"type": "motion", "cmd": action})
                return action
            frames = _frames_for(action)
            if not frames:
                # 没有可下发位姿：不下发、也不当「已执行」（否则白涨好感）。
                log.warning("动作 %s 无可下发位姿帧，跳过", action)
                return None
            for i, (yaw, pitch) in enumerate(frames):
                if i:
                    await asyncio.sleep(ACTION_FRAME_INTERVAL_S)   # 躲过 latest-wins 合并
                await self._safe_send({"type": "cmd",
                                       "id": f"v{turn_id if turn_id is not None else self.turn}",
                                       "yaw": yaw, "pitch": pitch})
        return action

        # ---------- 相处学习（RewardTracker 由 app.py 挂属性注入） ----------

    def _reward(self):
        return getattr(self, "reward", None)

    def _state_of(self, text: str) -> str:
        fn = getattr(self, "period_now", None)
        try:
            period = fn() if callable(fn) else daypart.period_now()
        except Exception:  # noqa: BLE001 - 时段拿不到就按白天算
            period = "白天"
        return reward_tracker.make_state(period, text)

    def _pick_arm(self, text: str):
        """按情境挑一个策略臂；关闭/无库/异常都返回 None（回落旧行为）。"""
        if not BANDIT_ON or self.store is None:
            return None
        try:
            return policy_bandit.choose(self._state_of(text),
                                        self.store.rl_stats(limit=500))
        except Exception as exc:  # noqa: BLE001 - 选臂失败不拦语音回合
            log.warning("策略臂选择失败(voice): %r", exc)
            return None

    def _arm_soul(self) -> str | None:
        arm = self._arm
        if arm is None or arm.cold:
            return None          # 冷启动只记录不干预，和网页聊天同一口径
        return f"【本轮表现】{arm.prompt}"

    def _learn_user_text(self, text: str) -> None:
        tracker = self._reward()
        if tracker is None:
            return
        try:
            tracker.on_chat(text)
        except Exception as exc:  # noqa: BLE001 - 学习绝不能拦住语音回合
            log.warning("奖励打点失败(voice on_chat): %r", exc)

    def _learn_reply(self, text: str, result: dict) -> None:
        tracker = self._reward()
        if tracker is None:
            return
        try:
            state = self._state_of(text)
            arm = getattr(self, "_arm", None)
            if arm is not None:
                tracker.begin(state, arm.strategy, message_id=f"voice-{self.turn}",
                              explored=arm.explored)
            else:
                emotion = str(result.get("emotion") or "neutral")
                segments = result.get("segments") or []
                act = segments[0].get("action") if segments else result.get("action")
                tracker.begin(state, f"{emotion}+{act or 'none'}+reply",
                              message_id=f"voice-{self.turn}")
        except Exception as exc:  # noqa: BLE001
            log.warning("奖励策略登记失败(voice): %r", exc)

    def _remember_turn(self, user_text: str, result: dict, action=None) -> None:
        try:
            self.store.remember(f"用户说：{user_text[:120]}", tags=["对话"])
            self.store.remember(f"我回应（{result['emotion']}）：{result['text'][:120]}",
                                tags=["对话", result["emotion"]])
            # 好感养成（契约 §4.4）：只认非 neutral 情绪或**过滤后实际执行**的动作；
            # 被 ACTION_INTENT/NEGATION 拦下的幻觉动作不得涨好感。
            if result.get("emotion") != "neutral" or action is not None:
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
