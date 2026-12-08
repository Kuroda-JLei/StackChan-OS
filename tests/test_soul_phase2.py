# -*- coding: utf-8 -*-
"""灵魂进化 Phase 2：灵魂上下文注入 + 异步反思日记（节流）+ 主动破冰 + 摸头调制心境。

对应 SDD：docs/superpowers/specs/2026-12-08-sdd-soul-evolution.md（模块 1/2/5）。
全程离线：日记 LLM 用注入桩，绝不触网。
运行：python -m pytest tests/test_soul_phase2.py -q
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import chat_service
import memory_store
from chat_service import ChatSession, ProactiveChat, SoulDiary


class Rig:
    """最小回合装置：设备离线（不发帧），只验证上下文/接线。"""

    def __init__(self):
        self.frames = []
        self.messages = []
        self.ws = object()
        self.hub = SimpleNamespace(
            controller=self.ws,
            device_hello={'caps': ['emotion'], 'fw': 'test-device'},
            last_state={'yaw': 0, 'pitch': 45, 'battery': 87},
            last_state_at=time.monotonic(),
            last_error=None,
            last_error_at=0.0,
            limits=lambda: {'yaw': [-128, 128], 'pitch': [3, 65]},
        )
        self.hub.link = SimpleNamespace(connected=lambda: False, send=self.send)
        self.store = memory_store.MemoryStore(':memory:')
        self.session = ChatSession(self.hub, self.ws, self.emit,
                                   settle_timeout=.08, store=self.store)

    async def send(self, frame):
        self.frames.append(frame)

    async def emit(self, msg):
        self.messages.append(msg)


async def test_soul_context_reaches_brain_without_duplicating_facts(monkeypatch):
    rig = Rig()
    rig.store.remember('用户喜欢蓝色的灯', tags=['偏好'])
    rig.store.upsert_profile('这周在赶项目', '很累', category='近况', ttl_days=7)
    rig.store.add_diary('今天他摸了我好几次头。', mood_valence=0.3, mood_arousal=0.4)
    captured = {}

    async def reply(text, **kwargs):
        captured.update(kwargs)
        return {'text': '嗯。', 'emotion': 'neutral', 'action': None, 'source': 'model'}

    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 's1', 'text': '我今天好累'})
    soul = captured.get('soul')
    assert soul, f'灵魂上下文未注入：{captured}'
    assert '这周在赶项目' in soul and '摸了我好几次头' in soul
    assert '【关于他】' not in soul, '事实已由 _context() 贴在话语尾部，灵魂段不得重复'
    ctx = captured['context']
    assert ctx and ctx[-1]['content'] == '用户喜欢蓝色的灯'


async def test_soul_block_absent_when_store_has_nothing(monkeypatch):
    rig = Rig()
    captured = {}

    async def reply(text, **kwargs):
        captured.update(kwargs)
        return {'text': '嗯。', 'emotion': 'neutral', 'action': None, 'source': 'model'}

    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 's2', 'text': '在吗'})
    assert captured.get('soul') is None


async def test_diary_throttles_to_every_n_turns():
    store = memory_store.MemoryStore(':memory:')
    calls = []

    def fake_llm(transcript):
        calls.append(transcript)
        return '他今天好像有点累。'

    diary = SoulDiary(store=store, llm=fake_llm, every_turns=3, idle_s=9999.0)
    for _ in range(2):
        diary.note_turn()
        assert diary.fire('对话内容') is False, '未满轮数不得触发反思'
    diary.note_turn()
    assert diary.fire('对话内容') is True
    await diary.drain()
    assert len(calls) == 1, '一次触发只烧一次 LLM'
    rows = store.recent_diary(1)
    assert rows and rows[0]['content'] == '他今天好像有点累。'


async def test_diary_fires_after_idle_window():
    clock = {'t': 0.0}
    diary = SoulDiary(store=memory_store.MemoryStore(':memory:'),
                      llm=lambda _t: '…', every_turns=99, idle_s=300.0,
                      clock=lambda: clock['t'])
    diary.note_turn()
    clock['t'] = 100.0
    assert diary.fire('x') is False
    clock['t'] = 400.0
    assert diary.fire('x') is True
    await diary.drain()


async def test_diary_llm_failure_never_breaks_turn():
    def boom(_t):
        raise RuntimeError('LLM 500')

    diary = SoulDiary(store=memory_store.MemoryStore(':memory:'), llm=boom,
                      every_turns=1, idle_s=9999.0)
    diary.note_turn()
    assert diary.fire('x') is True
    await diary.drain()          # 只记日志，不抛


async def test_turn_notifies_proactive_and_diary(monkeypatch):
    rig = Rig()
    seen = {'turns': 0, 'fires': 0}
    rig.hub.proactive = SimpleNamespace(
        note_user_turn=lambda: seen.__setitem__('turns', seen['turns'] + 1))
    rig.session.diary = SimpleNamespace(
        note_turn=lambda: None,
        fire=lambda *a, **k: seen.__setitem__('fires', seen['fires'] + 1))

    async def reply(text, **kwargs):
        return {'text': '嗯。', 'emotion': 'neutral', 'action': None, 'source': 'model'}

    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 's3', 'text': '在吗'})
    assert seen['turns'] == 1, '每轮必须重置主动破冰计时'
    assert seen['fires'] == 1, '每轮必须给反思日记记一次'


def test_idle_bubble_reunion_and_late_night():
    clock = {'t': 1000.0}
    store = memory_store.MemoryStore(':memory:')
    p = ProactiveChat(clock=lambda: clock['t'], store=store)
    store.add_diary('他昨天说今天要面试')
    p.note_user_turn()
    assert p.idle_bubble(now=clock['t'], hour=14) is None, '刚聊过不许冒泡'

    clock['t'] += 3 * 3600 + 10
    frame = p.idle_bubble(now=clock['t'], hour=14)
    assert frame and frame['proactive'] is True and frame['source'] == 'soul:idle'
    assert '面试' in frame['text'], '久别重逢要带上她自己的心事'

    clock['t'] += 60
    assert p.idle_bubble(now=clock['t'], hour=14) is None, '冷却内不重复冒泡'

    clock['t'] += 3600
    assert p.idle_bubble(now=clock['t'], hour=14) is None, '刚开过口，白天不再追一句'

    p.note_user_turn()
    clock['t'] += 1800 + 5
    late = p.idle_bubble(now=clock['t'], hour=23)
    assert late and late['emotion'] == 'sleepy'


def test_touch_event_pulses_mood_even_in_cooldown():
    store = memory_store.MemoryStore(':memory:')
    p = ProactiveChat(store=store, clock=lambda: 0.0)
    engine = chat_service.get_mood(store)
    assert engine is not None, '心境引擎应可用'
    before = engine.snapshot()
    frame = p.on_event({'type': 'event', 'name': 'touch', 'gesture': 'Press'}, now=0.0)
    after = engine.snapshot()
    assert frame is not None
    assert after['valence'] > before['valence'], '摸头必须让愉悦度上升'
    # 冷却内不再冒泡，但被摸这件事本身每次都算数
    assert p.on_event({'type': 'event', 'name': 'touch', 'gesture': 'Press'}, now=1.0) is None
    assert engine.snapshot()['valence'] > after['valence']


def test_shake_event_pulses_mood():
    store = memory_store.MemoryStore(':memory:')
    p = ProactiveChat(store=store, clock=lambda: 0.0)
    engine = chat_service.get_mood(store)
    before = engine.snapshot()
    p.on_event({'type': 'event', 'name': 'imu', 'event': 'shake'}, now=0.0)
    after = engine.snapshot()
    assert after['arousal'] > before['arousal'], '摇晃必须让唤醒度上升'
