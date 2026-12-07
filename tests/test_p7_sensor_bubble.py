# -*- coding: utf-8 -*-
"""T7 传感器反向触发聊天（P3_CONTRACT §7）门禁。

钉死五件事：
  1. 只认 P2 既有事件：touch Press/Swipe* 与 imu shake 才冒泡，其余不冒泡；
  2. 全局冷却 ≥60s，冷却内事件照常广播但不再冒泡；
  3. 冒泡是 chat_result(proactive) + avatar_sync，不动原始 event 帧；
  4. 主动冒泡不加好感，只落记忆；
  5. PROTOCOL.md 的事件表保持 P2/T1 原样（不新增 event name）。

运行：python -m pytest tests/test_p7_sensor_bubble.py -q
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import app                              # noqa: E402
from chat_service import ProactiveChat, SENSOR_BUBBLES   # noqa: E402

PROTOCOL = Path(__file__).resolve().parent / 'PROTOCOL.md'


def event(name, **payload):
    return {'type': 'event', 'name': name, 't': 0.0, **payload}


class FakeStore:
    """记录落库与好感调用，证明主动冒泡不涨好感。"""

    def __init__(self):
        self.facts = []
        self.affinity_calls = 0

    def remember(self, text, tags=None):
        self.facts.append((text, list(tags or [])))

    def add_affinity(self, delta=0.0):
        self.affinity_calls += 1


class FakeWS:
    def __init__(self):
        self.sent = []

    async def send_json(self, msg):
        self.sent.append(msg)


class FakeLink:
    def connected(self):
        return True


def fresh(**kw):
    now = [1000.0]
    store = kw.pop('store', None) or FakeStore()
    pid = ProactiveChat(clock=lambda: now[0], store=store, **kw)
    return pid, now, store


# ---------------- 触发映射 ----------------

@pytest.mark.parametrize(('msg', 'word'), [
    (event('touch', gesture='Press'), '摸头'),
    (event('touch', gesture='SwipeForward'), '顺一顺'),
    (event('touch', gesture='SwipeBackward'), '呼噜'),
    (event('imu', event='shake'), '摇'),
])
def test_trigger_mapping(msg, word):
    pid, _now, _store = fresh()
    frame = pid.on_event(msg)
    assert frame is not None, f'应触发冒泡：{msg}'
    assert frame['type'] == 'chat_result'
    assert frame['proactive'] is True
    assert frame['source'] == f"sensor:{msg['name']}"
    assert word in frame['text']
    assert frame['action'] is None, '主动冒泡不得驱动设备动作'


def test_bubble_ids_are_unique():
    pid, _now, _store = fresh(cooldown=0)
    a = pid.on_event(event('touch', gesture='Press'))
    b = pid.on_event(event('imu', event='shake'))
    assert a['id'] != b['id'] and a['id'].startswith('sensor-') and b['id'].startswith('sensor-')


@pytest.mark.parametrize('msg', [
    event('touch', gesture='Release'),
    event('touch', gesture='SwipeLeft'),
    event('imu', event='tilt'),
    event('power', state='night_on'),   # 真实存在的 power 事件，同样不得冒泡
    event('wifi', state='connected'),
    {'type': 'event', 'name': 'touch'},
    {'type': 'state', 'yaw': 0},
    'not a frame',
    None,
    42,
])
def test_non_trigger_events_bubble_nothing(msg):
    pid, _now, _store = fresh()
    assert pid.on_event(msg) is None


# ---------------- 冷却 ----------------

def test_cooldown_blocks_for_60s_then_allows():
    pid, now, _store = fresh()
    assert pid.on_event(event('touch', gesture='Press')) is not None
    now[0] += 59.999
    assert pid.on_event(event('imu', event='shake')) is None, '60s 内不得再次冒泡'
    now[0] += 0.001                    # 正好 60s
    assert pid.on_event(event('imu', event='shake')) is not None, '满 60s 后放行'


def test_cooldown_is_global_not_per_gesture():
    pid, now, _store = fresh()
    assert pid.on_event(event('touch', gesture='Press')) is not None
    now[0] += 10
    assert pid.on_event(event('touch', gesture='SwipeForward')) is None


# ---------------- 好感与记忆 ----------------

def test_bubble_remembers_but_never_grows_affinity():
    pid, _now, store = fresh()
    assert pid.on_event(event('touch', gesture='Press')) is not None
    assert store.affinity_calls == 0, '主动冒泡不得调用 add_affinity'
    assert len(store.facts) == 1
    _text, tags = store.facts[0]
    assert '主动' in tags and '对话' in tags


def test_store_failure_does_not_break_bubble():
    class Boom(FakeStore):
        def remember(self, text, tags=None):
            raise RuntimeError('disk full')

    pid, _now, _store = fresh(store=Boom())
    assert pid.on_event(event('imu', event='shake')) is not None


# ---------------- Hub 集成 ----------------

async def test_hub_broadcasts_event_then_bubble():
    hub = app.Hub(FakeLink())
    hub.proactive = ProactiveChat(clock=lambda: 1000.0, store=FakeStore())
    ws1, ws2 = FakeWS(), FakeWS()
    hub.clients = {ws1, ws2}

    await hub.on_device_msg(event('touch', gesture='Press'))

    for ws in (ws1, ws2):
        kinds = [m['type'] for m in ws.sent]
        assert kinds.count('event') == 1, '原始事件必须广播给每个客户端'
        assert kinds.count('chat_result') == 1, '主动冒泡必须广播给每个客户端'
        assert kinds.count('avatar_sync') == 1
        raw = next(m for m in ws.sent if m['type'] == 'event')
        assert raw['name'] == 'touch' and raw['gesture'] == 'Press', '事件帧不得被改写'
        bubble = next(m for m in ws.sent if m['type'] == 'chat_result')
        assert bubble['proactive'] is True and bubble['source'] == 'sensor:touch'


async def test_hub_still_broadcasts_events_during_cooldown():
    hub = app.Hub(FakeLink())
    hub.proactive = ProactiveChat(clock=lambda: 1000.0, store=FakeStore())
    ws = FakeWS()
    hub.clients = {ws}

    await hub.on_device_msg(event('touch', gesture='Press'))
    ws.sent.clear()
    await hub.on_device_msg(event('imu', event='shake'))     # 冷却内

    kinds = [m['type'] for m in ws.sent]
    assert kinds == ['event'], '冷却内只广播原始事件，不再冒泡'


async def test_hub_power_event_never_bubbles():
    hub = app.Hub(FakeLink())
    hub.proactive = ProactiveChat(clock=lambda: 1000.0, store=FakeStore())
    ws = FakeWS()
    hub.clients = {ws}

    await hub.on_device_msg(event('power', state='battery_low'))
    assert [m['type'] for m in ws.sent] == ['event']


# ---------------- 契约面：不新增 event name ----------------

def test_protocol_event_table_unchanged():
    text = PROTOCOL.read_text(encoding='utf-8')
    section = text.split('## P2 事件帧', 1)[1].split('## P2 灯效与情绪契约', 1)[0]
    names = re.findall(r'`name=([a-z_]+)`', section)
    assert set(names) == {'touch', 'imu', 'power', 'wifi'}, f'事件表被改动：{names}'
    assert re.findall(r'`gesture` ∈ `([^`]+)`', section) == [
        'Press/Release/SwipeForward/SwipeBackward']


def test_bubbles_only_use_existing_event_names():
    assert {name for name, _gesture in SENSOR_BUBBLES} <= {'touch', 'imu'}
