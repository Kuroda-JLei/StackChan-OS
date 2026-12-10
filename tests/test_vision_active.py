"""任务 4：AI 主动视觉——ensure_frame 取帧纪律 + need_vision 两段式接续。

不碰真机：链路用假 Hub，帧槽直接写内存；只验证「TCP 才请求抓拍」「拿不到帧
也必须回人话」「看清后的第二段是 proactive 冒泡」三条约定。
"""
import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import chat_service
import memory_store
import vision_api


@pytest.fixture(autouse=True)
def _clean_frames():
    for slot in vision_api._frames.values():
        slot.update(jpeg=b'', seq=-1, t=0.0, rx=0.0)
    yield


def _hub(kind, send, connected=True):
    return SimpleNamespace(link=SimpleNamespace(
        connected=lambda: connected, send=send, current={'kind': kind}))


async def test_ensure_frame_returns_fresh_device_frame_without_snap(monkeypatch):
    sent = []

    async def send(frame):
        sent.append(frame)

    monkeypatch.setattr(vision_api, '_hub', _hub('tcp', send))
    vision_api._put('device', b'fresh', {'seq': 1, 't': 1.0})
    jpeg, src = await vision_api.ensure_frame()
    assert (jpeg, src) == (b'fresh', 'device')
    assert sent == []


async def test_ensure_frame_serial_link_never_requests_snap(monkeypatch):
    sent = []

    async def send(frame):
        sent.append(frame)

    monkeypatch.setattr(vision_api, '_hub', _hub('serial', send))
    assert await vision_api.ensure_frame() == (b'', '')
    assert sent == []


async def test_ensure_frame_requests_snap_and_waits_for_device_frame(monkeypatch):
    sent = []

    async def send(frame):
        sent.append(frame)
        vision_api._put('device', b'snapped', {'seq': 7, 't': 2.0})

    monkeypatch.setattr(vision_api, '_hub', _hub('tcp', send))
    jpeg, src = await vision_api.ensure_frame(timeout=1.0)
    assert (jpeg, src) == (b'snapped', 'device')
    assert sent == [{'type': 'camera', 'cmd': 'snap', 'id': 'vision-snap'}]


async def test_ensure_frame_times_out_without_frame(monkeypatch):
    sent = []

    async def send(frame):
        sent.append(frame)

    monkeypatch.setattr(vision_api, '_hub', _hub('tcp', send))
    jpeg, src = await vision_api.ensure_frame(timeout=0.5)
    assert (jpeg, src) == (b'', '')
    assert sent and sent[0]['type'] == 'camera'


class VisionRig:
    def __init__(self):
        self.frames = []
        self.messages = []
        self.ws = object()
        self.hub = SimpleNamespace(
            controller=self.ws,
            device_hello={'caps': ['emotion'], 'fw': 'test-device'},
            last_state={'yaw': 0, 'pitch': 45, 'battery': 87},
            last_state_at=time.monotonic(),
            last_error=None, last_error_at=0.0,
            limits=lambda: {'yaw': [-128, 128], 'pitch': [3, 65]},
        )
        self.hub.link = SimpleNamespace(connected=lambda: True, send=self.send)
        self.session = chat_service.ChatSession(
            self.hub, self.ws, self.emit, settle_timeout=.05,
            store=memory_store.MemoryStore(':memory:'))

    async def send(self, frame):
        self.frames.append(frame)
        if frame.get('type') == 'cmd':
            self.hub.last_state.update(yaw=frame['yaw'], pitch=frame['pitch'])
            self.hub.last_state_at = time.monotonic()
        if frame.get('type') == 'motion':
            self.hub.last_state['motion'] = 'gesture'
            self.hub.last_state_at = time.monotonic()

    async def emit(self, frame):
        self.messages.append(frame)


@pytest.fixture(autouse=True)
def _offline_brain(monkeypatch):
    async def reply(text, **kwargs):
        return {'text': '好的。', 'emotion': 'happy', 'action': None, 'source': 'model'}

    monkeypatch.setattr('chat_service.ai_brain.reply', reply)


async def test_need_vision_reply_is_two_step(monkeypatch):
    rig = VisionRig()

    async def reply(text, **kwargs):
        return {'text': '等等，我凑近看看你…', 'emotion': 'curious',
                'action': 'curious_tilt', 'need_vision': True, 'source': 'model'}

    async def ensure_frame(timeout=3.0):
        return b'jpeg-of-user', 'device'

    async def vision_reply(question, image_jpeg=None, **kwargs):
        return {'text': '看到啦，你今天精神不错嘛。', 'emotion': 'happy',
                'action': 'nod', 'source': 'model'}

    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    monkeypatch.setattr('chat_service.ai_brain.vision_reply', vision_reply)
    monkeypatch.setattr('chat_service.vision_api.ensure_frame', ensure_frame)

    await rig.session.run({'id': 'v1', 'text': '你看我今天帅不帅'})
    await asyncio.gather(*list(rig.session._companion_tasks))

    results = [m for m in rig.messages if m.get('type') == 'chat_result']
    assert len(results) == 2
    first, second = results
    assert first['id'] == 'v1' and first['vision_status'] == 'pending'
    assert first['text'] == '等等，我凑近看看你…'
    assert second['id'] == 'v1-vision' and second['proactive'] is True
    assert second['vision_status'] == 'ok'
    assert second['source'] == 'vision:device'
    assert '看到啦' in second['text']


async def test_need_vision_without_frame_answers_honestly(monkeypatch):
    rig = VisionRig()

    async def reply(text, **kwargs):
        return {'text': '等等，我看看…', 'emotion': 'curious',
                'need_vision': True, 'source': 'model'}

    async def ensure_frame(timeout=3.0):
        return b'', ''

    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    monkeypatch.setattr('chat_service.vision_api.ensure_frame', ensure_frame)

    await rig.session.run({'id': 'v2', 'text': '猜猜我手里拿的什么'})
    await asyncio.gather(*list(rig.session._companion_tasks))

    results = [m for m in rig.messages if m.get('type') == 'chat_result']
    assert len(results) == 2
    second = results[1]
    assert second['vision_status'] == 'no_frame'
    assert '镜头' in second['text']
    assert second['emotion'] == 'shy'


async def test_need_vision_action_stays_inside_autonomous_set(monkeypatch):
    """第二段动作也必须过注册表与自主动作白名单，不许凭 VLM 一句话乱甩。"""
    rig = VisionRig()

    async def reply(text, **kwargs):
        return {'text': '我看看…', 'emotion': 'curious', 'need_vision': True, 'source': 'model'}

    async def ensure_frame(timeout=3.0):
        return b'jpeg', 'device'

    async def vision_reply(question, image_jpeg=None, **kwargs):
        return {'text': '嗯，看到了。', 'emotion': 'happy', 'action': 'dance', 'source': 'model'}

    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    monkeypatch.setattr('chat_service.ai_brain.vision_reply', vision_reply)
    monkeypatch.setattr('chat_service.vision_api.ensure_frame', ensure_frame)

    await rig.session.run({'id': 'v3', 'text': '你觉得我这个怎么样'})
    await asyncio.gather(*list(rig.session._companion_tasks))

    motion_frames = [f for f in rig.frames if f.get('type') == 'motion']
    assert motion_frames == []          # dance 不在自主动作集合，第二段不下发
