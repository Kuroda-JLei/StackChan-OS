import asyncio
import math
import re
import time

import ai_brain
import vision_api

NEGATION = re.compile(r'不要|不用|不想|别|先不|停止')
VISION_ASK = re.compile(r'看到|看见|画面|面前|手里|镜头|看一看|看下我|看看我|前面有|这是什么')
MOTIONS = (
    ('center', r'^(?:回正|归中|回中|复位|看我|看向我)$'),
    ('left', r'^(?:向|往)?左(?:边)?(?:转|看)(?:头|看|一下)?$'),
    ('right', r'^(?:向|往)?右(?:边)?(?:转|看)(?:头|看|一下)?$'),
    ('up', r'^(?:抬头|向上看|往上看)$'),
    ('down', r'^(?:低头|向下看|往下看)$'),
    ('nod', r'^(?:点一下头|点点头|点头)$'),
    ('shake', r'^(?:摇摇头|摇头|转转头)$'),
)
LABELS = {'left': '向左转头', 'right': '向右转头', 'up': '抬头', 'down': '低头',
          'center': '回正', 'nod': '点头', 'shake': '转转头', 'greet': '打招呼',
          'dance': '跳舞', 'think': '思考', 'nap': '休息', 'sing': '唱歌'}
REPLIES = {'left': '看看左边。', 'right': '看看右边。', 'up': '抬头看看。',
           'down': '低头看看。', 'center': '回到正中，看着你。',
           'nod': '嗯嗯，点个头。', 'shake': '左边看看，右边看看，再回来看你。'}


def parse_motion(text):
    if not isinstance(text, str) or NEGATION.search(text):
        return None
    return next((name for name, pattern in MOTIONS if re.search(pattern, text)), None)


def _number(value, default):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else default


class ChatSession:
    def __init__(self, hub, ws, emit, *, settle_timeout=4):
        self.hub = hub
        self.ws = ws
        self.emit = emit
        self.history = []
        self.settle_timeout = settle_timeout

    async def run(self, payload):
        message_id = payload.get('id')
        text = payload.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            await self.emit({'type': 'chat_error', 'id': message_id, 'text': '请发送 1–2000 字的消息。'})
            return
        text = text.strip()
        await self.emit({'type': 'chat_status', 'id': message_id, 'phase': 'thinking'})
        action = parse_motion(text)
        if action:
            result = {'text': REPLIES[action], 'emotion': 'happy', 'action': action, 'source': 'command'}
        elif VISION_ASK.search(text) and vision_api._latest_frame.get('jpeg'):
            result = await ai_brain.vision_reply(text, image_jpeg=vision_api._latest_frame['jpeg'])
            result['source'] = 'vision'
            action = result.get('action') if result.get('action') in LABELS and not NEGATION.search(text) else None
        else:
            result = await ai_brain.reply(text, context=self.history[-6:], include_status=True)
            action = result.get('action') if result.get('action') in LABELS and not NEGATION.search(text) else None
        rgb = result.get('rgb')
        if isinstance(rgb, int) and self.hub.controller is self.ws and self.hub.link.connected():
            try:
                await self.hub.link.send({'type': 'rgb', 'preset': rgb})
            except ConnectionError:
                pass
        status = 'none'
        if action:
            await self.emit({'type': 'chat_status', 'id': message_id, 'phase': 'moving', 'action': action})
            status = await self._move(action, message_id)
        emotion = result.get('emotion', 'neutral')
        if self.hub.controller is self.ws and self.hub.link.connected() and 'emotion' in self.hub.device_hello.get('caps', []):
            try:
                await self.hub.link.send({'type': 'emotion', 'name': emotion})
            except ConnectionError:
                pass
        reply_text = result['text']
        if action and status != 'confirmed':
            reply_text = f'{LABELS[action]}没做成——设备没连上或没接管，先回你话。'
        reply = {'type': 'chat_result', 'id': message_id, 'text': reply_text,
                 'emotion': emotion, 'action': action, 'action_label': LABELS.get(action),
                 'action_status': status, 'rgb': rgb, 'source': result.get('source', 'fallback')}
        self.history.extend([{'role': 'user', 'content': text}, {'role': 'assistant', 'content': result['text']}])
        self.history = self.history[-12:]
        await self.emit(reply)

    async def _move(self, action, message_id):
        hub = self.hub
        if not hub.link.connected():
            return 'offline'
        if hub.controller is not self.ws:
            return 'observer'
        if not hub.last_state or time.monotonic() - hub.last_state_at > 3:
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
