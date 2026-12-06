import asyncio
import logging
import math
import os
import re
import time

import ai_brain
import memory_store as memory_store_mod
import vision_api

NEGATION = re.compile(r'不要|不用|不想|别|先不|停止')
VISION_ASK = re.compile(r'看到|看见|画面|面前|手里|镜头|看一看|看下我|看看我|前面有|这是什么')
ACTION_INTENT = re.compile(
    r'点头|点点头|点一下头|摇头|摇摇头|转头|转转头|向左|往左|向右|往右|左看|右看|'
    r'抬头|向上看|往上看|低头|向下看|往下看|回正|归中|回中|复位|看我|看向我|'
    r'打招呼|打个招呼|问好|问个好|招手|招招手|挥手|挥挥手|'
    r'跳舞|跳个舞|跳支舞|来段舞|唱歌|唱个歌|唱首歌|来首歌|'
    r'思考一下|想一想|打个盹|小睡|休息一下'
)
FALSE_ACTION_DONE = re.compile(r'已经.{0,4}(?:完成|做完|做好|跳完|唱完|点完|摇完|转完|回正|打完招呼)')
MOTIONS = (
    ('center', r'^(?:回正|归中|回中|复位|看我|看向我)$'),
    ('left', r'^(?:向|往)?左(?:边)?(?:转|看)(?:头|看|一下)?$'),
    ('right', r'^(?:向|往)?右(?:边)?(?:转|看)(?:头|看|一下)?$'),
    ('up', r'^(?:抬头|向上看|往上看)$'),
    ('down', r'^(?:低头|向下看|往下看)$'),
    ('nod', r'^(?:点一下头|点点头|点头)$'),
    ('shake', r'^(?:摇摇头|摇头|转转头)$'),
    ('greet', r'^(?:打招呼|问个好|招招手)$'),
    ('dance', r'^(?:跳个舞|跳舞|跳支舞|来段舞)$'),
    ('think', r'^(?:思考一下|想一想|思考)$'),
    ('nap', r'^(?:休息一下|打个盹|小睡一会|休息)$'),
    ('sing', r'^(?:唱个歌|唱歌|唱首歌|来首歌)$'),
)
LABELS = {'left': '向左转头', 'right': '向右转头', 'up': '抬头', 'down': '低头',
          'center': '回正', 'nod': '点头', 'shake': '转转头', 'greet': '打招呼',
          'dance': '跳舞', 'think': '思考', 'nap': '休息', 'sing': '唱歌'}
# W9：社交动作 -> 固件内置原语名（单帧 motion 指令；方向类 left/right/up/down/center
# 仍是连续控制，走 cmd 路径，P6 动作注册表统一）。
FW_GESTURES = {'nod': 'nod', 'shake': 'shake_head', 'greet': 'greet', 'dance': 'dance',
               'sing': 'sing', 'think': 'think', 'nap': 'snooze'}
REPLIES = {'left': '看看左边。', 'right': '看看右边。', 'up': '抬头看看。',
           'down': '低头看看。', 'center': '回到正中，看着你。',
           'nod': '嗯嗯，点个头。', 'shake': '左边看看，右边看看，再回来看你。',
           'greet': '你好呀，给你打个招呼。', 'dance': '看我跳一段舞。',
           'think': '嗯，让我想一想。', 'nap': '有点困了，眯一下。', 'sing': '啦啦啦，唱首歌给你听。'}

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


CONNECTORS = re.compile(r'然后|接着|随后|再来|再|，|、|；|,|和')
MAX_STEPS = 4


def parse_motions(text):
    """多步组合命令（契约 §6.1）：连接词切子句 → 每句按 MOTIONS 声明顺序取首个命中，
    保序保留（用户说两遍就做两遍），上限 MAX_STEPS 步；NEGATION 命中整体否决。"""
    if not isinstance(text, str) or NEGATION.search(text):
        return []
    steps = []
    for clause in CONNECTORS.split(text):
        hit = next((name for name, pattern in MOTIONS if re.search(pattern, clause)), None)
        if hit:
            steps.append(hit)
        if len(steps) >= MAX_STEPS:
            break
    return steps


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

    def on_event(self, msg, *, now=None):
        """event 帧 -> chat_result 帧；未命中或在冷却内返回 None（永不抛异常）。"""
        if not isinstance(msg, dict) or msg.get('type') != 'event':
            return None
        key = _sensor_key(msg)
        if key is None:
            return None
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
    def __init__(self, hub, ws, emit, *, settle_timeout=4, store=None):
        self.hub = hub
        self.ws = ws
        self.emit = emit
        self.history = []
        self.settle_timeout = settle_timeout
        self.store = store if store is not None else get_store()

    async def run(self, payload):
        message_id = payload.get('id')
        text = payload.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            await self.emit({'type': 'chat_error', 'id': message_id, 'text': '请发送 1–2000 字的消息。'})
            return
        text = text.strip()
        await self.emit({'type': 'chat_status', 'id': message_id, 'phase': 'thinking'})
        # P3 情绪矩阵：AI 思考期间真机屏切 thinking（回复到达由下行 emotion 帧接管，
        # 15s 兜底回落防 LLM 卡死时常挂）。
        if self.hub.controller is self.ws and self.hub.link.connected() and 'emotion' in self.hub.device_hello.get('caps', []):
            try:
                await self.hub.link.send({'type': 'emotion', 'name': 'thinking', 'hold_ms': 15000})
            except ConnectionError:
                pass
        actions = parse_motions(text)
        explicit_action_req = bool(actions) or (bool(ACTION_INTENT.search(text)) and not bool(NEGATION.search(text)))
        if actions:
            action = actions[-1]
            result = {'text': ''.join(REPLIES[a] for a in actions), 'emotion': 'happy',
                      'action': action, 'source': 'command'}
        else:
            _jpeg, _src = vision_api._pick() if VISION_ASK.search(text) else (None, '')
            if _jpeg:
                result = await ai_brain.vision_reply(text, image_jpeg=_jpeg)
                result['source'] = 'vision:' + _src
            else:
                result = await ai_brain.reply(text, context=self._context(text), include_status=True)
            candidate = result.get('action')
            action = candidate if explicit_action_req and candidate in LABELS else None
        rgb = result.get('rgb')
        if isinstance(rgb, int) and self.hub.controller is self.ws and self.hub.link.connected():
            try:
                await self.hub.link.send({'type': 'rgb', 'preset': rgb})
            except ConnectionError:
                pass
        steps = actions if actions else ([action] if action else [])
        status = 'none'
        failed_step = None
        for step in steps:
            await self.emit({'type': 'chat_status', 'id': message_id, 'phase': 'moving', 'action': step})
            status = await self._move(step, message_id)
            if status != 'confirmed':
                failed_step = step
                break
        emotion = result.get('emotion', 'neutral')
        if self.hub.controller is self.ws and self.hub.link.connected() and 'emotion' in self.hub.device_hello.get('caps', []):
            try:
                await self.hub.link.send({'type': 'emotion', 'name': emotion})
            except ConnectionError:
                pass
        reply_text = result['text']
        if failed_step and (explicit_action_req or FALSE_ACTION_DONE.search(str(reply_text))):
            reply_text = f'{LABELS[failed_step]}没做成——设备没连上或没接管，先回你话。'
        action_label = LABELS.get(action) if len(steps) <= 1 else ' → '.join(LABELS[s] for s in steps)
        reply = {'type': 'chat_result', 'id': message_id, 'text': reply_text,
                 'emotion': emotion, 'action': action, 'action_label': action_label,
                 'action_status': status, 'action_steps': steps if len(steps) > 1 else None,
                 'rgb': rgb, 'source': result.get('source', 'fallback')}
        self.history.extend([{'role': 'user', 'content': text}, {'role': 'assistant', 'content': result['text']}])
        self.history = self.history[-12:]
        await self.emit(reply)
        self._remember_turn(text, result, action)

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

    async def _move(self, action, message_id):
        hub = self.hub
        if not hub.link.connected():
            return 'offline'
        if hub.controller is not self.ws:
            return 'observer'
        if not hub.last_state or time.monotonic() - hub.last_state_at > 3:
            return 'unconfirmed'
        # W9：社交动作优先走固件内置原语（单帧 motion 指令，告别逐帧 cmd 卡顿）；
        # caps 缺 motion 时回退逐帧 cmd 路径。
        fw_gesture = FW_GESTURES.get(action)
        if fw_gesture and 'motion' in hub.device_hello.get('caps', []):
            try:
                await hub.link.send({'type': 'motion', 'cmd': fw_gesture})
            except ConnectionError:
                return 'offline'
            deadline = time.monotonic() + self.settle_timeout
            while time.monotonic() < deadline:
                if not hub.link.connected():
                    return 'offline'
                if hub.controller is not self.ws:
                    return 'observer'
                if (hub.last_state or {}).get('motion') in ('gesture', 'dance'):
                    return 'confirmed'
                await asyncio.sleep(0.05)
            return 'unconfirmed'
        state = hub.last_state
        yaw = _number(state.get('yaw'), 0)
        pitch = _number(state.get('pitch'), 45)
        poses = {
            'left': [(-30, pitch)], 'right': [(30, pitch)],
            'up': [(yaw, pitch + 16)], 'down': [(yaw, pitch - 16)],
            'center': [(0, 45)], 'nod': [(yaw, 60), (yaw, 33), (yaw, 45)],
            'shake': [(-28, 45), (28, 45), (0, 45)],
            'greet': [(-16, 52), (16, 54), (0, 45)],
            'dance': [(-25, 55), (25, 37), (-20, 52), (20, 42), (0, 45)],
            'sing': [(-18, 52), (18, 52), (0, 58), (-14, 48), (14, 48), (0, 45)],
            'think': [(22, 60)], 'nap': [(0, 25)],
        }[action]
        limits = hub.limits()
        ylo, yhi = max(-123, limits['yaw'][0] + 5), min(123, limits['yaw'][1] - 5)
        plo, phi = max(8, limits['pitch'][0] + 5), min(82, limits['pitch'][1] - 5)
        if _number(state.get('battery'), 100) < 15:
            ylo, yhi = max(ylo, -40), min(yhi, 40)
            plo, phi = max(plo, 25), min(phi, 65)
        if ylo > yhi or plo > phi:
            return 'unconfirmed'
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
            deadline = sent + self.settle_timeout
            while time.monotonic() < deadline:
                if not hub.link.connected():
                    return 'offline'
                if hub.controller is not self.ws:
                    return 'observer'
                actual = hub.last_state or {}
                if hub.last_state_at >= sent and abs(_number(actual.get('yaw'), 999) - y) < 2 and abs(_number(actual.get('pitch'), 999) - p) < 2:
                    break
                await asyncio.sleep(.025)
            else:
                return 'unconfirmed'
            if index < len(poses) - 1:
                await asyncio.sleep(.12)
        return 'confirmed'
