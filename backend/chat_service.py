import asyncio
import logging
import math
import os
import re
import time

import action_registry
import ai_brain
import intent_scheduler
import memory_store as memory_store_mod
import vision_api

NEGATION = action_registry.NEGATION   # 否决词唯一真源（N75，action_registry 定义）
VISION_ASK = re.compile(r'看到|看见|画面|面前|手里|镜头|看一看|看下我|看看我|前面有|这是什么')
def _intent_pattern(data=None):
    """「用户是否在明确要求动作」的词表，只由注册表派生（不维护第二份清单）。

    取 gesture 类动作的名字与全部别名，再加 ≥2 字的方向词；单字「上/下/左/右」
    会在「早上」「一下」里误命中，故排除。本表只决定「动作允不允许执行」，
    动作本身仍以注册表 canonical 名为准（N75）。
    """
    words = set()
    for name, act in action_registry.actions(data).items():
        if act.get("type") != "gesture":
            continue
        words.add(name)
        words.update(w for w in (act.get("aliases") or []) if isinstance(w, str) and w)
    for spec in action_registry.directions(data).values():
        words.update(w for w in (spec.get("words") or []) if isinstance(w, str) and len(w) >= 2)
    if not words:
        return re.compile(r'(?!)')      # 注册表缺失：任何词都不算明确请求
    return re.compile("|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)))


ACTION_INTENT = _intent_pattern()
FALSE_ACTION_DONE = re.compile(r'已经.{0,4}(?:完成|做完|做好|跳完|唱完|点完|摇完|转完|回正|打完招呼)')
# SDD §五-1/2：AI 自主伴随动作只放行「轻量陪伴动作」。这是策略白名单不是能力表——
# 动作本身仍以注册表 canonical 名为准，且仍要过 action_registry.is_action 与 NEGATION；
# 大动作（dance/sing/snooze/scan/stretch）与方向原语（look/nudge）必须用户明确指令才执行。
AUTONOMOUS_ACTIONS = ('nod', 'tilt', 'greet', 'think')
# 聊天回合进行中的接管保护窗口（秒）：回合内的动作帧直发设备、不刷新 hub.last_cmd_at，
# 必须单独标记，否则另一个页面随时能抢走控制权（独立复验 2026-12-07 中-4）。
CHAT_BUSY_S = 8.0
# BE-5：说话期伴随动作是 fire-and-forget，本轮回复发完时它可能还在走舵机；
# 给它留一段等效占用窗口（覆盖单步确认窗 max(2*duration_ms, 2000ms) 并留余量）。
COMPANION_BUSY_S = 3.0
# 动作表唯一真源：protocol/actions.v1.json（N65/N75）。别名正则、方向目标角、
# 程度副词档、通道归属与中文标签全部由 action_registry 派生，本模块不再手写动作清单。
LABELS = {}

# 逐动作话术（文案而非能力，不构成第二份动作表）；未登记动作按「标签。」兜底。
_REPLY_TEXT = {
    'look:left': '看看左边。', 'look:right': '看看右边。', 'look:up': '抬头看看。',
    'look:down': '低头看看。', 'look:center': '回到正中，看着你。',
    'nod': '嗯嗯，点个头。', 'shake_head': '左边看看，右边看看，再回来看你。',
    'greet': '你好呀，给你打个招呼。', 'dance': '看我跳一段舞。',
    'think': '嗯，让我想一想。', 'snooze': '有点困了，眯一下。',
    'sing': '啦啦啦，唱首歌给你听。', 'scan': '我看看周围有什么。',
}


def _label_of(action):
    """canonical 动作 -> 中文标签（注册表派生，带方向词与副词档）。"""
    if action not in LABELS:
        LABELS[action] = action_registry.label(action)
    return LABELS[action]


def _reply_of(action):
    """动作 -> 口语话术；未登记动作用标签兜底，永不 KeyError。"""
    return _REPLY_TEXT.get(action) or (_label_of(action) + '。')


def _emotion_hold_ms(text):
    """回复情绪在真机屏上的保持时长（ms）：按句长估读速，夹在 2s..30s。

    固件缺省只保持 4.5s，长回复说到一半屏就回落 neutral——「语音有、表情没变」
    有一半来自这里（PROTOCOL emotion.hold_ms 允许 200..30000）。
    """
    n = len(str(text or ''))
    return int(max(2000, min(30000, 2000 + n * 200)))


def _poses_for(action, yaw, pitch):
    """动作 -> 逐帧位姿序列（固件无 motion 能力时的手势回退 / look / nudge 共用）。

    relative 手势按当前位姿偏移，absolute（dance）按注册表绝对位姿；
    look 取注册表方向目标角（未定轴保持当前值），nudge 用方向向量×副词档。
    """
    parts = str(action).split(':')
    act = action_registry.actions().get(parts[0]) or {}
    if len(parts) == 2:
        ty, tp = action_registry.direction_target(parts[1])
        return [(yaw if ty is None else ty, pitch if tp is None else tp)]
    if len(parts) == 3:
        dy, dp = action_registry.nudge_offset(parts[1], parts[2])
        return [(yaw + dy, pitch + dp)]
    steps = act.get('steps') or []
    if not steps:
        return [(yaw, pitch)]
    if act.get('space') == 'absolute':
        return [(int(s[0]), int(s[1])) for s in steps]
    return [(yaw + int(s[0]), pitch + int(s[1])) for s in steps]

log = logging.getLogger('chat_service')

AFFINITY_STEP = 0.5

_default_store = None
_default_store_failed = False


def get_store():
    """进程级记忆库（契约 §5.5）：与 voice_assistant 同路径解析，语音/文本共用一库。

    建库失败（坏库等）降级为无记忆聊天，绝不让 WS 聊天崩掉。"""
    global _default_store, _default_store_failed
    if _default_store is None and not _default_store_failed:
        try:
            data_dir = os.environ.get('STACKCHAN_DATA_DIR', '') or \
                os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
            os.makedirs(data_dir, exist_ok=True)
            _default_store = memory_store_mod.MemoryStore(os.path.join(data_dir, 'memory.db'))
        except Exception as exc:  # noqa: BLE001
            log.warning('记忆库不可用，降级为无记忆聊天: %r', exc)
            _default_store_failed = True
    return _default_store


_mood_warned = False


def get_mood(store=None):
    """灵魂进化 模块 2：按记忆库取心境引擎（同一库一份，文本/语音共用一份心情）。

    引擎挂在 store 实例上——测试用临时库不会误触进程级记忆库；
    mood_engine 缺失或建不起来时返回 None，调用方降级为无心情，绝不拦住回合。
    """
    global _mood_warned
    target = store if store is not None else get_store()
    if target is None:
        return None
    engine = getattr(target, "_mood_engine", None)
    if engine is not None:
        return engine
    try:
        import mood_engine as mood_engine_mod
        engine = mood_engine_mod.MoodEngine(target)
    except Exception as exc:  # noqa: BLE001
        if not _mood_warned:
            log.warning("心境引擎不可用，降级为无心情: %r", exc)
            _mood_warned = True
        return None
    try:
        target._mood_engine = engine
    except Exception:  # noqa: BLE001
        pass
    return engine


# ---------- 灵魂进化 Phase 2：后台异步反思日记 ----------
DIARY_EVERY_TURNS = 6            # 累计满 6 轮才反思一次
DIARY_IDLE_S = 300.0             # 或空闲满 5 分钟（R3：不为每句闲聊多烧一次 LLM）
DIARY_PROMPT = (
    "你是她本人。读完下面这段刚发生的对话，用第一人称写一条 30~80 字的小心事："
    "只写你此刻真实的想法与心情；不要复述对话，不要列清单，不要解释你在做什么，"
    "绝不编造对话里没出现的事。只输出这段话本身。"
)


def diary_llm(transcript: str) -> str:
    """默认反思日记生成：与大脑同一个 LLM 端点，但不带人格 JSON 契约。"""
    return ai_brain._call_chat_completions(
        [{"role": "system", "content": DIARY_PROMPT},
         {"role": "user", "content": str(transcript)[:2000]}],
        max_tokens=160, temperature=0.7)


class SoulDiary:
    """后台异步反思日记（灵魂进化 模块 1 第三层）。

    节流：累计满 every_turns 轮或空闲满 idle_s 秒才触发一次汇总；全程 fire-and-forget，
    绝不阻塞主对话线程。llm 可注入（测试用），默认走 diary_llm。
    """

    def __init__(self, *, store=None, llm=None, every_turns=DIARY_EVERY_TURNS,
                 idle_s=DIARY_IDLE_S, clock=time.monotonic):
        self._store = store
        self._llm = llm or diary_llm
        self._every = max(1, int(every_turns))
        self._idle_s = float(idle_s)
        self._clock = clock
        self._turns = 0
        self._last_at = None
        self._tasks: set[asyncio.Task] = set()

    def note_turn(self) -> None:
        self._turns += 1
        self._last_at = self._clock()

    def due(self) -> bool:
        if self._turns >= self._every:
            return True
        if self._turns > 0 and self._last_at is not None:
            return (self._clock() - self._last_at) >= self._idle_s
        return False

    def fire(self, transcript, *, mood=None) -> bool:
        """到点就起后台任务写日记；不到点返回 False，不产生任何开销。"""
        if not self.due():
            return False
        self._turns = 0
        self._last_at = self._clock()
        task = asyncio.get_running_loop().create_task(self._reflect(transcript, mood or {}))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def _reflect(self, transcript, mood) -> None:
        store = self._store if self._store is not None else get_store()
        if store is None:
            return
        try:
            raw = await asyncio.to_thread(self._llm, str(transcript))
        except Exception as exc:  # noqa: BLE001 - 反思失败绝不影响主对话
            log.warning('反思日记生成失败: %r', exc)
            return
        text = str(raw or '').strip()
        if not text:
            return
        try:
            store.add_diary(text,
                            mood_valence=float(mood.get('valence', 0.0) or 0.0),
                            mood_arousal=float(mood.get('arousal', 0.0) or 0.0))
        except Exception as exc:  # noqa: BLE001
            log.warning('日记落库失败: %r', exc)

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)


MAX_STEPS = action_registry.MAX_STEPS   # N71：序列步数上限 6（唯一真源）
FAIL_STREAK_LIMIT = 2                   # N71：连续 2 步失败整条中止，不重试
NEUTRAL_YAW, NEUTRAL_PITCH = 0, 45      # N71：中止后回 neutral 位姿
CMD_FRAME_TIMEOUT_S = 4.0               # 逐帧 cmd 到位等待上限（无 motion 能力的回退路径）
MIN_STEP_TIMEOUT_MS = intent_scheduler.MIN_STEP_TIMEOUT_MS   # N71 契约定值 2000ms


def parse_motions(text):
    """多步组合命令（契约 §6.1 / N74 正则极速通道）：切子句 → 注册表别名整句匹配。

    产出注册表 canonical 名（gesture 名 / look:<dir> / nudge:<dir>:<degree>），
    保序保留（用户说两遍就做两遍），上限 MAX_STEPS（N71=6）；NEGATION 整体否决。
    """
    return action_registry.parse_steps(text)


def parse_motion(text):
    """单步口径 = 组合解析首元素（契约 §6.2），既有调用方语义不变。"""
    steps = parse_motions(text)
    return steps[0] if steps else None


def _number(value, default):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else default


# ---------- T7 传感器反向触发聊天（契约 P3 §7） ----------
# 只消费 PROTOCOL P2 既有的 touch / imu 事件：不新增 event name、不改固件。
SENSOR_BUBBLES = {
    ('touch', 'Press'): ('happy', '嘿嘿，摸头好舒服。'),
    ('touch', 'SwipeForward'): ('happy', '嗯……再顺一顺毛。'),
    ('touch', 'SwipeBackward'): ('happy', '呼噜呼噜，好痒呀。'),
    ('imu', 'shake'): ('surprised', '哎哟，别摇啦，我站不稳。'),
}
SENSOR_COOLDOWN_S = 60.0
REUNION_GAP_S = 3 * 3600          # 超过 3 小时没聊 = 久别重逢
LATE_NIGHT_GAP_S = 1800           # 深夜且半小时没动静 = 该催休息了
IDLE_BUBBLE_COOLDOWN_S = 1800     # 主动破冰自身冷却（防 R1 过度粘人）


def _sensor_key(msg):
    """事件帧 -> 冒泡键；非 P2 既有事件返回 None（契约 §7.1）。"""
    name = msg.get('name')
    if name == 'touch':
        gesture = msg.get('gesture')
        return ('touch', gesture) if gesture in ('Press', 'SwipeForward', 'SwipeBackward') else None
    if name == 'imu' and msg.get('event') == 'shake':
        return ('imu', 'shake')
    return None


class ProactiveChat:
    """传感器反向触发聊天：命中事件生成一条主动回复，全局冷却，不加好感。

    ChatSession 只管用户回合；本类只产出帧，由 Hub 广播（app.py）。
    """

    def __init__(self, *, cooldown=SENSOR_COOLDOWN_S, clock=time.monotonic, store=None):
        self.cooldown = float(cooldown)
        self._clock = clock
        self._store = store
        self._last_at = None
        self._seq = 0
        self._last_user_at = self._clock()     # 主动破冰的计时起点
        self._last_idle_at = None

    def on_event(self, msg, *, now=None):
        """event 帧 -> chat_result 帧；未命中或在冷却内返回 None（永不抛异常）。"""
        if not isinstance(msg, dict) or msg.get('type') != 'event':
            return None
        key = _sensor_key(msg)
        if key is None:
            return None
        self._pulse_mood(key)
        at = self._clock() if now is None else float(now)
        if self._last_at is not None and at - self._last_at < self.cooldown:
            return None                       # 冷却内只广播事件，不再冒泡
        self._last_at = at
        emotion, text = SENSOR_BUBBLES[key]
        self._seq += 1
        frame = {'type': 'chat_result', 'id': f'sensor-{self._seq}', 'text': text,
                 'emotion': emotion, 'source': f'sensor:{key[0]}', 'proactive': True,
                 'action': None, 'action_label': None, 'action_status': 'none'}
        self._remember(key, text)
        return frame

    def note_user_turn(self):
        """用户刚说过话——主动破冰的计时从这里重新起算。"""
        self._last_user_at = self._clock()

    def idle_bubble(self, *, now=None, hour=None):
        """灵魂进化 模块 5：久别重逢 / 深夜陪伴的主动破冰；不该说话时返回 None。"""
        at = self._clock() if now is None else float(now)
        if self._last_idle_at is not None and at - self._last_idle_at < IDLE_BUBBLE_COOLDOWN_S:
            return None
        gap = at - self._last_user_at
        h = time.localtime().tm_hour if hour is None else int(hour)
        late = h >= 23 or h < 5
        if gap >= REUNION_GAP_S:
            diary = self._latest_diary()
            text = '好一阵没理我了……' + (f'我还在惦记「{diary}」那件事。' if diary else '今天过得怎么样？')
            emotion = 'shy'
        elif late and gap >= LATE_NIGHT_GAP_S:
            text = '都这么晚了还没睡呀……要不要先歇一下？'
            emotion = 'sleepy'
        else:
            return None
        self._last_idle_at = at
        self._last_user_at = at          # 她已经开过口了，别马上又来一句
        self._seq += 1
        return {'type': 'chat_result', 'id': f'soul-{self._seq}', 'text': text,
                'emotion': emotion, 'source': 'soul:idle', 'proactive': True,
                'action': None, 'action_label': None, 'action_status': 'none'}

    def _latest_diary(self):
        store = self._store if self._store is not None else get_store()
        if store is None:
            return ''
        try:
            rows = store.recent_diary(1)
        except Exception as exc:  # noqa: BLE001
            log.warning('心事读取失败: %r', exc)
            return ''
        return str(rows[0].get('content', '')).strip()[:60] if rows else ''

    def _pulse_mood(self, key):
        """物理互动调制心境（灵魂进化 模块 2）：摸头愉悦+、摇晃唤醒+。

        冷却只挡冒泡，不挡心情——被摸头这件事本身每次都算数。
        """
        engine = get_mood(self._store)
        if engine is None:
            return
        try:
            if key[0] == "touch":
                engine.on_touch(key[1])
            else:
                engine.on_shake()
        except Exception as exc:  # noqa: BLE001
            log.warning("心境脉冲失败: %r", exc)

    def _remember(self, key, text):
        """只落记忆：主动冒泡绝不涨好感（契约 §7.4）。"""
        store = self._store if self._store is not None else get_store()
        if store is None:
            return
        try:
            store.remember(f'主动冒泡（{key[0]}:{key[1]}）：{text}', tags=['对话', '主动'])
        except Exception as exc:  # noqa: BLE001
            log.warning('主动冒泡落库失败: %r', exc)


class ChatSession:
    def __init__(self, hub, ws, emit, *, settle_timeout=None, store=None, body=None, diary=None):
        self.hub = hub
        self.ws = ws
        self.emit = emit
        self.history = []
        # P6/N55：身体快照由装配层（app.py）提供，chat_service 不反向 import 后端主模块。
        self.body = body
        # P6/N52：阶段过渡需要跨轮记忆（升级即时、一轮最多一级；只升不降）。
        self.stage: str | None = None
        # None = 按 N71 契约从注册表 duration_ms 推单步窗口；显式传值则作为上限（测试用）。
        self.settle_timeout = settle_timeout
        self.store = store if store is not None else get_store()
        self._early_sent = False
        self._last_companion = None
        # BE-5：fire-and-forget 任务必须留引用——事件循环只持弱引用，丢引用可能被 GC；
        # 同时用它判断「伴随动作是否还在跑」，供 chat_busy 窗口覆盖。
        self._companion_tasks: set[asyncio.Task] = set()
        # 灵魂进化：后台反思日记（app.py 装配；测试默认不传，绝不误触网络）
        self.diary = diary

    async def _emit_early(self, sentence, emotion):
        """SDD 4-1 阶段 A：流式凑齐首句就先发一帧 replying，前端立刻开口。

        每轮只发一次；emotion 尚未到齐时省略该字段（前端回落 neutral）。
        """
        if self._early_sent or not isinstance(sentence, str) or not sentence.strip():
            return
        self._early_sent = True
        frame = {'type': 'chat_status', 'id': self._msg_id, 'phase': 'replying',
                 'text': sentence}
        if emotion:
            frame['emotion'] = emotion
        await self.emit(frame)


    async def run(self, payload):
        message_id = payload.get('id')
        text = payload.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            await self.emit({'type': 'chat_error', 'id': message_id, 'text': '请发送 1–2000 字的消息。'})
            return
        text = text.strip()
        self._early_sent = False
        self._msg_id = message_id
        self._mark_chat_busy()
        await self.emit({'type': 'chat_status', 'id': message_id, 'phase': 'thinking'})
        # P3 情绪矩阵：AI 思考期间真机屏切 thinking（回复到达由下行 emotion 帧接管，
        # 15s 兜底回落防 LLM 卡死时常挂）。
        if self.hub.controller is self.ws and self.hub.link.connected() and 'emotion' in self.hub.device_hello.get('caps', []):
            try:
                await self.hub.link.send({'type': 'emotion', 'name': 'thinking', 'hold_ms': 15000})
            except ConnectionError:
                pass
        actions = parse_motions(text)
        negated = bool(NEGATION.search(text))
        explicit_action_req = bool(actions) or (bool(ACTION_INTENT.search(text)) and not negated)
        # SDD §五-4：用户明确指令的动作不等大模型——先起动作，文案并行生成。
        motion_task = asyncio.create_task(self._run_steps(actions, message_id)) if actions else None
        try:
            # SDD §五-3：动作词只提取执行指令，文案与情绪一律交给 AI 人格；
            # 大模型不可用（source=fallback）才回落逐动作话术，指令仍然有回应。
            affinity, stage, body = self._persona()
            mood = self._mood_block()
            soul = self._soul_block(text)
            _jpeg, _src = vision_api._pick() if VISION_ASK.search(text) else (None, '')
            if _jpeg:
                result = await ai_brain.vision_reply(text, image_jpeg=_jpeg,
                                                    affinity=affinity, stage=stage, body=body)
                result['source'] = 'vision:' + _src
            else:
                if ai_brain.reply is getattr(ai_brain, "_DEFAULT_REPLY", None):
                    result = await ai_brain.reply_stream(
                        text, context=self._context(text), include_status=True,
                        affinity=affinity, stage=stage, body=body, mood=mood, soul=soul,
                        on_sentence=self._emit_early)
                else:
                    # 测试/自定义实现替换了 reply：保持原调用口径，不走流式。
                    result = await ai_brain.reply(text, context=self._context(text), include_status=True,
                                                  affinity=affinity, stage=stage, body=body, mood=mood,
                                                  soul=soul)
            if actions and result.get('source') == 'fallback':
                result = {'text': ''.join(_reply_of(a) for a in actions), 'emotion': 'happy',
                          'action': actions[-1], 'source': 'command'}
            self._mood_after(result)
        except BaseException:
            if motion_task is not None:
                motion_task.cancel()
            raise
        # SDD §五-1：AI 自主伴随动作放行——注册表合法 + 用户没否定 + 属轻量陪伴动作。
        candidate = result.get('action')
        ai_action = candidate if (not negated and action_registry.is_action(candidate)
                                  and candidate in AUTONOMOUS_ACTIONS) else None
        # 用户明确指令优先：AI 的伴随动作不叠加在指令序列上。
        action = actions[-1] if actions else ai_action
        rgb = result.get('rgb')
        if isinstance(rgb, int) and self.hub.controller is self.ws and self.hub.link.connected():
            try:
                await self.hub.link.send({'type': 'rgb', 'preset': rgb})
            except ConnectionError:
                pass
        steps = actions if actions else ([ai_action] if ai_action else [])
        companion = None
        if not steps and not negated:
            # 本轮没有任何动作步时由系统补一个说话期伴随动作——语音播报时头必须有动静，
            # 不能指望模型每句都配（提示词本来还劝模型少配）。
            companion = self._companion_action()
        if companion:
            # fire-and-forget：系统伴随动作既不进 chat_result.action，也不等设备确认窗。
            # 放进 await 的 steps 会把每轮回复的尾句与尾语音拖后约 2s（_move 确认窗 =
            # max(2*duration_ms, 2000)），正好打在首句流式抢跑上（独立复验 2026-12-07 中-1）。
            task = asyncio.create_task(self._fire_companion(companion, message_id))
            self._companion_tasks.add(task)
            task.add_done_callback(self._companion_tasks.discard)
        emotion = result.get('emotion', 'neutral')
        if self.hub.controller is self.ws and self.hub.link.connected() and 'emotion' in self.hub.device_hello.get('caps', []):
            try:
                await self.hub.link.send({'type': 'emotion', 'name': emotion,
                                          'hold_ms': _emotion_hold_ms(result.get('text', ''))})
            except ConnectionError:
                pass
        # SDD §五-4：先出口再动——文字与语音不等舵机走完。
        if steps and not self._early_sent:
            await self.emit({'type': 'chat_status', 'id': message_id, 'phase': 'replying',
                             'text': result['text'], 'emotion': emotion})
        self._mark_chat_busy()
        if motion_task is not None:
            try:
                status, failed_step = await motion_task
            except BaseException:
                motion_task.cancel()
                raise
        elif steps:
            status, failed_step = await self._run_steps(steps, message_id)
        else:
            status, failed_step = 'none', None
        reply_text = result['text']
        if failed_step and (explicit_action_req or ai_action
                             or FALSE_ACTION_DONE.search(str(reply_text))):
            # D-2：归因必须真实——只有真的离线/无控制权才说没连上；设备在线却没回报到位
            # 是另一回事，不许硬套同一句。
            cause = '设备没连上或没接管' if status in ('offline', 'observer') else '设备没回报到位'
            reply_text = f'{_label_of(failed_step)}没做成——{cause}，先回你话。'
        action_label = _label_of(action) if len(steps) <= 1 else ' → '.join(_label_of(s) for s in steps)
        reply = {'type': 'chat_result', 'id': message_id, 'text': reply_text,
                 'emotion': emotion, 'action': action, 'action_label': action_label,
                 'action_status': status, 'action_steps': steps if len(steps) > 1 else None,
                 'rgb': rgb, 'source': result.get('source', 'fallback')}
        if result.get('fallback_reason'):
            # DEC-2：兜底必须可诊断——原因码随 chat_result 一起下去，前端与日志都能看到。
            reply['fallback_reason'] = result['fallback_reason']
        self.history.extend([{'role': 'user', 'content': text}, {'role': 'assistant', 'content': result['text']}])
        self.history = self.history[-12:]
        self._clear_chat_busy()
        await self.emit(reply)
        self._remember_turn(text, result, action)
        self._note_soul_turn()

    def _companion_action(self):
        """说话期系统级伴随动作。

        整条栈里原本没有「说话 → 头部动作」触发器：动作只来自用户明确指令或模型偶尔选的
        陪伴动作，而提示词还劝模型少选——表现就是「语音在播、头一动不动」。这里在「本轮
        没有任何动作步」时补一个轻量动作，nod/tilt 交替避免机械重复。

        不补的三种情况：设备离线 / 本页不是 controller / 设备正在回放其它动作（补了也会被
        固件 E_BAD_STATE 拒收）。用户明确否定时由调用方跳过。
        """
        hub = self.hub
        if not hub.link.connected() or hub.controller is not self.ws:
            return None
        if (hub.last_state or {}).get('motion') in ('gesture', 'dance'):
            return None
        pick = 'tilt' if self._last_companion == 'nod' else 'nod'
        self._last_companion = pick
        return pick

    def _mark_chat_busy(self):
        """标记本轮聊天进行中；Hub.claim() 在此期间拒绝别的页面接管。"""
        try:
            self.hub.chat_busy_until = time.monotonic() + CHAT_BUSY_S
        except Exception:  # noqa: BLE001 - 测试桩 hub 没有该字段时静默跳过
            pass

    def _clear_chat_busy(self):
        try:
            # BE-5：伴随动作还在跑时不能立刻放开门禁——否则别的页面会在它走到一半时
            # 抢走控制权，舵机被两个来源同时驱动。
            pending = [t for t in self._companion_tasks if not t.done()]
            self.hub.chat_busy_until = (time.monotonic() + COMPANION_BUSY_S) if pending else 0.0
        except Exception:  # noqa: BLE001
            pass

    async def _fire_companion(self, step, message_id):
        """说话期伴随动作：发了就不等；失败不改写文案、不出回执。"""
        try:
            await self._run_steps([step], message_id, announce=False)
        except Exception:  # noqa: BLE001 - 伴随动作是加分项，绝不影响回复
            log.warning('说话期伴随动作失败: %r', step)

    async def _run_steps(self, steps, message_id, *, announce=True):
        """按序执行动作步并汇总 (status, failed_step)。

        SDD §五-4：可与文案生成并行（用户指令场景先起动作），回复不阻塞在舵机步进上。

        announce=False 给 fire-and-forget 的系统伴随动作用：它可能跑到 chat_result 之后
        才发帧，再补一帧 chat_status(phase=moving) 会让已经结束的回合重新显示
        「正在等待设备回报」（中-1 改成 fire-and-forget 后带出的连带问题）。
        """
        status = 'none'
        failed_step = None
        fail_streak = 0
        for step in steps:
            if announce:
                await self.emit({'type': 'chat_status', 'id': message_id, 'phase': 'moving', 'action': step})
            status = await self._move(step, message_id)
            if status in ('offline', 'observer'):
                failed_step = step
                break                      # 链路/控制权没了：这不算步失败，立刻停下
            if status == 'confirmed':
                fail_streak = 0
                continue
            # N71：单步失败跳过继续；连续 2 步失败整条中止并回 neutral（不重试、不排队）。
            failed_step = step
            fail_streak += 1
            if fail_streak >= FAIL_STREAK_LIMIT:
                await self._recover_neutral()
                break
        return status, failed_step

    def _persona(self):
        """P6：好感阶段（N52 迟滞）+ 身体快照（N55）。任一环节失败都降级为空，不拦回合。"""
        affinity = stage = body = None
        try:
            if self.store is not None:
                affinity = float(self.store.get_affinity())
            if affinity is not None:
                self.stage = ai_brain.resolve_stage(self.stage, affinity)
                stage = self.stage
        except Exception as exc:  # noqa: BLE001 - 人格注入失败不得拦住对话
            log.warning('人格阶段计算失败: %r', exc)
            affinity = stage = None
        try:
            body = self.body() if self.body is not None else None
        except Exception as exc:  # noqa: BLE001 - 快照失败同样只降级
            log.warning('身体快照失败: %r', exc)
            body = None
        return affinity, stage, body

    def _soul_block(self, text):
        """灵魂进化 模块 1：近况 + 心事拼成一段；事实仍由 _context() 贴在话语尾部，不重复进提示词。"""
        if self.store is None:
            return None
        try:
            block = self.store.recall_soul_context(text, limit_facts=1,
                                                  limit_profile=4, limit_diary=2)
        except Exception as exc:  # noqa: BLE001
            log.warning('灵魂上下文召回失败: %r', exc)
            return None
        lines = [ln for ln in str(block).splitlines()
                 if ln.strip() and not ln.startswith('【关于他】')]
        return chr(10).join(lines) or None

    def _mood_snapshot(self):
        engine = get_mood(self.store)
        if engine is None:
            return {}
        try:
            return engine.snapshot()
        except Exception as exc:  # noqa: BLE001
            log.warning('心境快照失败: %r', exc)
            return {}

    def _transcript(self):
        return chr(10).join(
            f"{'他' if m.get('role') == 'user' else '我'}：{str(m.get('content', ''))[:120]}"
            for m in self.history[-12:])

    def _note_soul_turn(self):
        """回合收尾：告诉主动破冰「刚聊过」，并给反思日记记一轮。"""
        try:
            proactive = getattr(self.hub, 'proactive', None)
            if proactive is not None and hasattr(proactive, 'note_user_turn'):
                proactive.note_user_turn()
        except Exception as exc:  # noqa: BLE001
            log.warning('主动破冰计时更新失败: %r', exc)
        if self.diary is not None:
            try:
                self.diary.note_turn()
                self.diary.fire(self._transcript(), mood=self._mood_snapshot())
            except Exception as exc:  # noqa: BLE001
                log.warning('反思日记触发失败: %r', exc)

    def _mood_block(self):
        """灵魂进化 模块 2：当前心境 -> 一句自然语言（缺省 None，提示词逐字节不变）。"""
        engine = get_mood(self.store)
        if engine is None:
            return None
        try:
            engine.decay()
            return engine.mood_prompt_block() or None
        except Exception as exc:  # noqa: BLE001
            log.warning('心境读取失败: %r', exc)
            return None

    def _mood_after(self, result):
        """本轮回复的情绪回灌心境（对话本身也在调制心情）。"""
        engine = get_mood(self.store)
        if engine is None:
            return
        try:
            engine.on_chat_sentiment(str(result.get('emotion', 'neutral')))
        except Exception as exc:  # noqa: BLE001
            log.warning('心境更新失败: %r', exc)

    def _context(self, text):
        """契约 §5.2：短期历史(≤3) + 记忆召回(≤3)，记忆排在尾部紧邻当前话语
        （ai_brain 只渲染 context 末 6 条，记忆必须落在窗口内）；召回失败只降级。"""
        recalled = []
        if self.store is not None:
            try:
                recalled = memory_store_mod.recall_context(self.store, text)
            except Exception as exc:  # noqa: BLE001
                log.warning('recall 失败: %r', exc)
        return self.history[-3:] + recalled

    def _remember_turn(self, text, result, action):
        """契约 §5.4：每回合落「用户说」「我回应」两条；好感只认非 neutral 情绪或
        过滤后的有效 action（幻觉动作已被 LABELS/NEGATION 过滤，不得涨好感）。"""
        if self.store is None:
            return
        try:
            emotion = result.get('emotion', 'neutral')
            self.store.remember(f'用户说：{text[:120]}', tags=['对话'])
            self.store.remember(f"我回应（{emotion}）：{str(result.get('text', ''))[:120]}",
                                tags=['对话', emotion])
            if emotion != 'neutral' or action is not None:
                self.store.add_affinity(AFFINITY_STEP)
        except Exception as exc:  # noqa: BLE001
            log.warning('记忆写入失败: %r', exc)

    async def _recover_neutral(self):
        """N71：连续 2 步失败后回 neutral(0°, 45°)；不重试、不排队（人类优先）。

        center:true 是必须的：否则 control.cpp 把这次下发当手动定位而置 manual_hold_，
        机器人反而卡在 (0,45) 不动、待机生命感永久让位（PROTOCOL §P4 手动保持）。"""
        hub = self.hub
        if not hub.link.connected() or hub.controller is not self.ws:
            return
        try:
            await hub.link.send({'type': 'cmd', 'id': 'neutral',
                                 'yaw': NEUTRAL_YAW, 'pitch': NEUTRAL_PITCH,
                                 'center': True})
        except ConnectionError:
            log.warning('neutral 回正下发失败')

    async def _move(self, action, message_id):
        hub = self.hub
        if not hub.link.connected():
            return 'offline'
        if hub.controller is not self.ws:
            return 'observer'
        if not hub.last_state or time.monotonic() - hub.last_state_at > 3:
            return 'unconfirmed'
        # N75：通道判定唯一取自注册表——channel=motion 的 gesture 直发一帧 motion{cmd}；
        # 无 motion 能力时手势回退逐帧 cmd；look（绝对方向，到位保持）/ nudge（相对偏移）
        # 天然是 cmd 单帧。
        motion_cmd = action if action_registry.channel(action) == 'motion' else None
        if motion_cmd and 'motion' in hub.device_hello.get('caps', []):
            sent = time.monotonic()
            try:
                await hub.link.send({'type': 'motion', 'cmd': motion_cmd})
            except ConnectionError:
                return 'offline'
            # N71：单步窗口 max(2×duration_ms, 2000ms)；state 报 motion 即提前确认，
            # 超时按 unconfirmed 交回序列层（连续 2 步才中止），不谎报成功。
            window = max(2 * action_registry.duration_ms(action), MIN_STEP_TIMEOUT_MS) / 1000.0
            if self.settle_timeout is not None:
                window = min(window, self.settle_timeout)
            deadline = time.monotonic() + window
            while time.monotonic() < deadline:
                if not hub.link.connected():
                    return 'offline'
                if hub.controller is not self.ws:
                    return 'observer'
                # P1-1：设备忙时回 error 帧（E_BAD_STATE），此时 state.motion 仍是上一步
                # 的 gesture，而固件 state_task 20Hz 常推让 last_state_at 恒新——只靠新鲜度
                # 会谎报到位，所以必须认显式拒收。
                if getattr(hub, 'last_error_at', 0.0) >= sent:
                    return 'unconfirmed'
                if hub.last_state_at >= sent and (hub.last_state or {}).get('motion') in ('gesture', 'dance'):
                    return 'confirmed'
                await asyncio.sleep(0.05)
            return 'unconfirmed'
        state = hub.last_state
        yaw = _number(state.get('yaw'), 0)
        pitch = _number(state.get('pitch'), 45)
        poses = _poses_for(action, yaw, pitch)
        limits = hub.limits()
        ylo, yhi = max(-123, limits['yaw'][0] + 5), min(123, limits['yaw'][1] - 5)
        plo, phi = max(8, limits['pitch'][0] + 5), min(82, limits['pitch'][1] - 5)
        if _number(state.get('battery'), 100) < 15:
            ylo, yhi = max(ylo, -40), min(yhi, 40)
            plo, phi = max(plo, 25), min(phi, 65)
        if ylo > yhi or plo > phi:
            return 'unconfirmed'
        # N71/D3：单帧 cmd（look/nudge，duration_ms=0）用契约窗口 2000ms；多帧手势
        # 回退（设备无 motion 能力）逐帧仍用 CMD_FRAME_TIMEOUT_S。
        step_window = max(2 * action_registry.duration_ms(action), MIN_STEP_TIMEOUT_MS) / 1000.0
        if self.settle_timeout is not None:
            step_window = min(step_window, self.settle_timeout)
        frame_window = (self.settle_timeout if self.settle_timeout is not None
                        else (step_window if len(poses) == 1 else CMD_FRAME_TIMEOUT_S))
        for index, (y, p) in enumerate(poses):
            if not hub.link.connected():
                return 'offline'
            if hub.controller is not self.ws:
                return 'observer'
            y, p = min(yhi, max(ylo, y)), min(phi, max(plo, p))
            sent = time.monotonic()
            try:
                await hub.link.send({'type': 'cmd', 'id': f'chat-{message_id}-{index}', 'yaw': y, 'pitch': p})
            except ConnectionError:
                return 'offline'
            deadline = sent + frame_window
            while time.monotonic() < deadline:
                if not hub.link.connected():
                    return 'offline'
                if hub.controller is not self.ws:
                    return 'observer'
                # BE-5：与 motion 分支同口径——设备忙时回 E_BAD_STATE 是显式拒收，
                # 必须立刻判失败，否则会空等完整个 frame_window。
                if getattr(hub, 'last_error_at', 0.0) >= sent:
                    return 'unconfirmed'
                actual = hub.last_state or {}
                if hub.last_state_at >= sent and abs(_number(actual.get('yaw'), 999) - y) < 2 and abs(_number(actual.get('pitch'), 999) - p) < 2:
                    break
                await asyncio.sleep(.025)
            else:
                return 'unconfirmed'
            if index < len(poses) - 1:
                await asyncio.sleep(.12)
        return 'confirmed'
