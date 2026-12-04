import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from chat_service import ChatSession, parse_motion


@pytest.mark.parametrize(('text', 'action'), [
    ('向左转头', 'left'), ('往右看看', 'right'), ('点点头', 'nod'),
    ('转转头', 'shake'), ('回正', 'center'), ('抬头', 'up'), ('低头', 'down'),
    ('你好', None), ('不要转头', None), ('别向左转头', None),
])
def test_motion_intents(text, action):
    assert parse_motion(text) == action


class Rig:
    def __init__(self, connected=True, controller=True, feedback=True):
        self.frames = []
        self.messages = []
        self.ws = object()
        self.connected = connected
        self.feedback = feedback
        self.hub = SimpleNamespace(
            controller=self.ws if controller else object(),
            device_hello={'caps': ['emotion'], 'fw': 'test-device'},
            last_state={'yaw': 0, 'pitch': 45, 'battery': 87},
            last_state_at=time.monotonic(),
            limits=lambda: {'yaw': [-128, 128], 'pitch': [3, 87]},
        )
        self.hub.link = SimpleNamespace(connected=lambda: self.connected, send=self.send)
        self.session = ChatSession(self.hub, self.ws, self.emit, settle_timeout=.08)

    async def send(self, frame):
        self.frames.append(frame)
        if frame['type'] == 'cmd' and self.feedback:
            self.hub.last_state.update(yaw=frame['yaw'], pitch=frame['pitch'])
            self.hub.last_state_at = time.monotonic()

    async def emit(self, frame):
        self.messages.append(frame)


async def test_direct_motion_sends_real_frames_and_waits_for_feedback():
    rig = Rig()
    await rig.session.run({'id': 'a', 'text': '转转头'})
    commands = [f for f in rig.frames if f['type'] == 'cmd']
    assert len(commands) == 3
    assert commands[0]['yaw'] < 0 < commands[1]['yaw']
    assert commands[-1]['yaw'] == 0
    assert rig.messages[-1]['action_status'] == 'confirmed'
    assert rig.messages[-1]['source'] == 'command'


@pytest.mark.parametrize(('connected', 'controller', 'status'), [
    (False, True, 'offline'), (True, False, 'observer'),
])
async def test_no_device_or_no_control_never_claims_action(connected, controller, status):
    rig = Rig(connected=connected, controller=controller)
    await rig.session.run({'id': 'a', 'text': '向左转头'})
    assert not rig.frames
    assert rig.messages[-1]['action_status'] == status


async def test_no_telemetry_is_unconfirmed():
    rig = Rig(feedback=False)
    await rig.session.run({'id': 'a', 'text': '向左转头'})
    assert rig.messages[-1]['action_status'] == 'unconfirmed'


async def test_low_battery_stays_inside_restricted_travel():
    rig = Rig()
    rig.hub.last_state['battery'] = 10
    rig.hub.last_state['pitch'] = 80
    await rig.session.run({'id': 'a', 'text': '抬头'})
    commands = [f for f in rig.frames if f['type'] == 'cmd']
    assert all(-40 <= f['yaw'] <= 40 and 25 <= f['pitch'] <= 65 for f in commands)


async def test_chat_uses_existing_brain_and_returns_reply(monkeypatch):
    rig = Rig(connected=False)
    async def reply(text, **kwargs):
        return {'text': '你好，我在这里。', 'emotion': 'happy', 'action': None, 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 'a', 'text': '你好'})
    assert rig.messages[-1]['text'] == '你好，我在这里。'
    assert rig.messages[-1]['source'] == 'model'
    assert not rig.frames


@pytest.mark.parametrize('text', ['', '   ', None, [], 'a' * 2001])
async def test_invalid_message_never_reaches_device(text):
    rig = Rig()
    await rig.session.run({'id': 'a', 'text': text})
    assert rig.messages[-1]['type'] == 'chat_error'
    assert not rig.frames


async def test_disconnect_mid_sequence_stops_remaining_frames():
    rig = Rig()
    original_send = rig.send
    async def send(frame):
        await original_send(frame)
        if frame['type'] == 'cmd':
            rig.connected = False
    rig.hub.link.send = send
    await rig.session.run({'id': 'a', 'text': '转转头'})
    assert len([f for f in rig.frames if f['type'] == 'cmd']) == 1
    assert rig.messages[-1]['action_status'] == 'offline'


async def test_model_cannot_claim_disconnected_action_completed(monkeypatch):
    rig = Rig(connected=False)
    async def reply(text, **kwargs):
        return {'text': '已经跳完啦。', 'emotion': 'happy', 'action': 'dance', 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 'a', 'text': '跳个舞吧'})
    assert rig.messages[-1]['action_status'] == 'offline'
    assert '已经跳完' not in rig.messages[-1]['text']


async def test_losing_control_while_waiting_stops_sequence():
    rig = Rig(feedback=False)
    original_send = rig.send
    async def send(frame):
        await original_send(frame)
        if frame['type'] == 'cmd':
            rig.hub.controller = object()
    rig.hub.link.send = send
    await rig.session.run({'id': 'a', 'text': '转转头'})
    assert rig.messages[-1]['action_status'] == 'observer'
    assert len([f for f in rig.frames if f['type'] == 'cmd']) == 1


async def test_cancel_stops_remaining_frames():
    rig = Rig(feedback=False)
    task = asyncio.create_task(rig.session.run({'id': 'a', 'text': '转转头'}))
    await asyncio.sleep(.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len([f for f in rig.frames if f['type'] == 'cmd']) == 1
