# -*- coding: utf-8 -*-
"""相处学习（奖励归因 + 观察面板）纯桌面单测。

不起服务、不连端口、不联网；只读写 tmp_path 下的临时 SQLite。
覆盖三件事：

  - 存取层：rl_events 流水 + rl_policy_stats 增量均值、夹紧、锁死、清零、老库补表；
  - 归因器：30s 窗口内的摸头/连聊/打断/关语音/吐槽结算成 (情境, 策略, 得分)，
    同一信号去重、结算幂等、窗口外动作不打点、沉默记 0 分而不是扣分；
  - 提示词与面板：偏好手感/相处法则的注入文本，/soul/panel 的读写与门禁。

运行：python -m pytest tests/test_reward_tracker.py -q
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

memory_store = pytest.importorskip("memory_store")
reward_tracker = pytest.importorskip("reward_tracker")

STATE = '深夜/情绪低落'
STRAT = 'sad+nod+reply'


class Clock:
    """可注入的假时钟（与 memory_store 的 time.time 无关，归因窗口只看它）。"""

    def __init__(self, t: float = 1_000.0):
        self.t = float(t)

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += float(dt)


@pytest.fixture()
def store(tmp_path):
    s = memory_store.MemoryStore(tmp_path / "rl.db")
    yield s
    s.close()


@pytest.fixture()
def clock():
    return Clock()


@pytest.fixture()
def tracker(store, clock):
    """显式关闭 autobind：绝不误触进程级记忆库。"""
    return reward_tracker.RewardTracker(store=store, clock=clock, autobind=False)


# ---------------------------------------------------------------- 存取层

def test_constants_are_verbatim():
    assert (memory_store.RL_REWARD_MIN, memory_store.RL_REWARD_MAX) == (-1.0, 1.0)
    assert memory_store.RL_KEY_MAX_CHARS == 80
    assert reward_tracker.OUTCOME_WINDOW_S == 30.0
    assert reward_tracker.CONTINUE_WINDOW_S == 10.0
    assert (reward_tracker.REWARD_TOUCH, reward_tracker.REWARD_CONTINUE) == (0.8, 0.5)
    assert (reward_tracker.REWARD_BARGE_IN, reward_tracker.REWARD_MUTE,
            reward_tracker.REWARD_COMPLAIN) == (-0.6, -0.8, -0.5)


def test_legacy_db_gets_rl_tables(tmp_path):
    """旧库只建了 facts/meta：打开后自动补两张 RL 表，旧数据不动。"""
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE facts (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " fact TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '',"
        " created_at REAL NOT NULL DEFAULT (strftime('%s','now')),"
        " value REAL NOT NULL DEFAULT 1.0);"
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
        "INSERT INTO facts(fact,tags,value) VALUES('旧事实','x',1.0);"
        "INSERT INTO meta(key,value) VALUES('affinity','33');")
    conn.commit()
    conn.close()

    s = memory_store.MemoryStore(path)
    try:
        assert s.get_affinity() == pytest.approx(33.0)
        assert [r["fact"] for r in s.recall(limit=5)] == ["旧事实"]
        assert s.record_rl(STATE, STRAT, 0.8, source="touch")["n"] == 1
        assert s.rl_stats(state_key=STATE)[0]["strategy"] == STRAT
    finally:
        s.close()


def test_record_rl_running_mean_and_clamp(store):
    a = store.record_rl(STATE, STRAT, 0.8, source="touch", detail="touch:+0.8")
    assert (a["n"], a["reward"]) == (1, pytest.approx(0.8))
    b = store.record_rl(STATE, STRAT, -0.6)
    assert b["n"] == 2 and b["mean"] == pytest.approx((0.8 - 0.6) / 2)
    c = store.record_rl(STATE, STRAT, -5.0)          # 越界夹到 -1
    assert c["reward"] == pytest.approx(-1.0) and c["n"] == 3
    assert c["mean"] == pytest.approx((0.8 - 0.6 - 1.0) / 3)
    assert len(store.rl_events(10)) == 3


@pytest.mark.parametrize("state,strategy,reward", [
    ('', STRAT, 0.5), ('   ', STRAT, 0.5), (None, STRAT, 0.5),
    (STATE, '', 0.5), (STATE, None, 0.5), (STATE, STRAT, 'oops'),
    (STATE, STRAT, None), (STATE, STRAT, float('nan')), (STATE, STRAT, float('inf')),
])
def test_record_rl_rejects_bad_input(store, state, strategy, reward):
    assert store.record_rl(state, strategy, reward) == {}
    assert store.rl_events(10) == [] and store.rl_stats() == []


def test_rl_keys_are_trimmed_and_truncated(store):
    long_state = '  深' + '夜' * 200 + '  '
    store.record_rl(long_state, STRAT, 0.2)
    row = store.rl_stats()[0]
    assert row["state"].startswith('深夜') and len(row["state"]) == memory_store.RL_KEY_MAX_CHARS


def test_locked_stat_freezes_mean_but_keeps_events(store):
    store.record_rl(STATE, STRAT, 0.8)
    assert store.set_rl_locked(STATE, STRAT, True) is True
    out = store.record_rl(STATE, STRAT, -1.0)
    assert out["locked"] is True
    assert (out["n"], out["mean"]) == (1, pytest.approx(0.8))
    assert len(store.rl_events(10)) == 2            # 流水照记，可回溯
    store.set_rl_locked(STATE, STRAT, False)
    out2 = store.record_rl(STATE, STRAT, 0.2)
    assert out2["locked"] is False and out2["n"] == 2


def test_lock_creates_placeholder_row(store):
    assert store.set_rl_locked(STATE, 'shy+tilt+reply', True) is True
    rows = store.rl_stats(state_key=STATE)
    assert len(rows) == 1 and rows[0]["n"] == 0 and rows[0]["locked"] is True
    assert store.set_rl_locked('', STRAT, True) is False


def test_reset_only_drops_stat(store):
    store.record_rl(STATE, STRAT, 0.8)
    store.record_rl(STATE, 'happy+greet+reply', 0.5)
    assert store.reset_rl_stat(STATE, STRAT) is True
    assert [r["strategy"] for r in store.rl_stats()] == ['happy+greet+reply']
    assert len(store.rl_events(10)) == 2            # 流水保留
    assert store.reset_rl_stat(STATE, STRAT) is False


def test_events_newest_first_and_state_filter(store):
    store.record_rl(STATE, 'a', 0.1)
    store.record_rl('白天/闲聊', 'b', 0.2)
    store.record_rl(STATE, 'c', 0.3)
    assert [e["strategy"] for e in store.rl_events(10)] == ['c', 'b', 'a']
    assert [e["strategy"] for e in store.rl_events(10, state_key=STATE)] == ['c', 'a']
    assert store.rl_events(0) != []                # 非法 limit 回落默认而不是抛


# ---------------------------------------------------------------- 情境与可读名

@pytest.mark.parametrize("text,scene", [
    ('今天被老板骂了，好累', '情绪低落'),
    ('你真可爱', '被夸'),
    ('你这个笨蛋', '挑逗'),
    ('我升职了，哈哈', '开心分享'),
    ('晚安啦', '道别'),
    ('今天吃啥', '闲聊'),
    ('', '闲聊'),
])
def test_scene_of(text, scene):
    assert reward_tracker.scene_of(text) == scene


def test_make_state_prefers_touch_context():
    assert reward_tracker.make_state('深夜', '好累', petted_s=5) == '刚摸头/情绪低落'
    assert reward_tracker.make_state('深夜', '好累', petted_s=31) == '深夜/情绪低落'
    assert reward_tracker.make_state('深夜', '好累', petted_s='x') == '深夜/情绪低落'
    assert reward_tracker.make_state(None, '好累') == '白天/情绪低落'
    assert reward_tracker.make_state('  ', '') == '白天/闲聊'


def test_readable_strategy():
    assert reward_tracker.readable_strategy('shy+curious_tilt+reply') == '害羞+curious_tilt+正常回应'
    assert reward_tracker.readable_strategy('') == ''
    assert reward_tracker.readable_strategy(None) == ''


# ---------------------------------------------------------------- 归因窗口

def test_touch_settles_positive(tracker, store, clock):
    tracker.begin(STATE, STRAT, now=clock.t)
    assert tracker.on_touch() is True
    clock.advance(31)
    assert tracker.settle_due() == 1
    ev = store.rl_events(1)[0]
    assert (ev["state"], ev["strategy"]) == (STATE, STRAT)
    assert ev["reward"] == pytest.approx(0.8)
    assert ev["source"] == 'touch' and 'touch:+0.8' in ev["detail"]
    assert store.rl_stats()[0]["mean"] == pytest.approx(0.8)


def test_touch_dedupes_repeated_frames(tracker, store, clock):
    tracker.begin(STATE, STRAT, now=clock.t)
    assert tracker.on_touch() is True
    clock.advance(0.2)
    assert tracker.on_touch() is False           # 同一次抚摸的后续帧不计第二次
    tracker.settle_all()
    assert store.rl_events(1)[0]["reward"] == pytest.approx(0.8)


def test_continue_within_ten_seconds(tracker, store, clock):
    tracker.begin(STATE, STRAT, now=clock.t)
    clock.advance(5)
    assert tracker.on_chat('那你陪我聊会儿') is True
    tracker.settle_all()
    assert store.rl_events(1)[0]["reward"] == pytest.approx(0.5)


def test_continue_after_ten_seconds_is_ignored(tracker, store, clock):
    tracker.begin(STATE, STRAT, now=clock.t)
    clock.advance(20)
    assert tracker.on_chat('还在吗') is False
    tracker.settle_all()
    ev = store.rl_events(1)[0]
    assert ev["source"] == 'none' and ev["reward"] == pytest.approx(0.0)


def test_complain_penalises_within_window(tracker, store, clock):
    tracker.begin(STATE, 'happy+greet+reply', now=clock.t)
    clock.advance(25)                            # 超过连聊窗，仍在下句话题窗内
    assert tracker.on_chat('烦死了，又被拉去开会') is True
    tracker.settle_all()
    ev = store.rl_events(1)[0]
    assert ev["reward"] == pytest.approx(-0.5) and ev["source"] == 'complain'


def test_barge_in_and_mute(tracker, store, clock):
    tracker.begin('白天/闲聊', 'happy+greet+reply', now=clock.t)
    clock.advance(2)
    assert tracker.on_barge_in() is True
    clock.advance(2)
    assert tracker.on_mute() is True
    tracker.settle_all()
    ev = store.rl_events(1)[0]
    assert ev["reward"] == pytest.approx(-1.0)   # -0.6 + -0.8 夹到 -1
    assert ev["source"] == 'barge_in+mute'


def test_signal_after_window_does_not_hit(tracker, store, clock):
    tracker.begin(STATE, STRAT, now=clock.t)
    clock.advance(40)
    assert tracker.on_touch() is False
    tracker.settle_due()
    ev = store.rl_events(1)[0]
    assert ev["reward"] == pytest.approx(0.0)    # 沉默不罚：中性 0 分
    assert ev["source"] == 'none' and ev["detail"] == '窗口内无反应'


def test_signal_without_pending_is_noop(tracker, store):
    assert tracker.on_touch() is False
    assert tracker.on_barge_in() is False
    assert tracker.on_mute() is False
    assert tracker.on_chat('嗨') is False
    assert tracker.settle_all() == 0
    assert store.rl_events(10) == []


def test_settle_is_idempotent(tracker, store, clock):
    tracker.begin(STATE, STRAT, now=clock.t)
    tracker.on_touch()
    clock.advance(31)
    assert tracker.settle_due() == 1
    assert tracker.settle_due() == 0
    assert tracker.settle_all() == 0
    assert len(store.rl_events(10)) == 1


def test_begin_rejects_bad_keys(store, clock):
    t = reward_tracker.RewardTracker(store=store, clock=clock, autobind=False)
    assert t.begin('', STRAT) is None
    assert t.begin(STATE, '   ') is None
    assert t.begin(None, None) is None
    assert t.snapshot()["pending"] == 0


def test_signal_only_hits_latest_turn(tracker, store, clock):
    tracker.begin('白天/闲聊', 'happy+greet+reply', now=clock.t)
    clock.advance(5)
    tracker.begin('白天/闲聊', 'shy+tilt+reply', now=clock.t)
    tracker.on_touch()
    tracker.settle_all()
    events = store.rl_events(10)
    assert len(events) == 2
    assert events[0]["strategy"] == 'shy+tilt+reply' and events[0]["reward"] == pytest.approx(0.8)
    assert events[1]["strategy"] == 'happy+greet+reply' and events[1]["reward"] == pytest.approx(0.0)


def test_pending_is_capped(store):
    c = Clock()
    t = reward_tracker.RewardTracker(store=store, clock=c, autobind=False)
    for i in range(reward_tracker.MAX_PENDING + 3):
        t.begin('白天/闲聊', f'e{i}+none+reply', now=c.t)
        c.advance(0.1)
    assert t.snapshot()["pending"] == reward_tracker.MAX_PENDING
    assert len(store.rl_events(50)) == 3          # 溢出的先结算（均 0 分）
    assert t.settle_all() == reward_tracker.MAX_PENDING


def test_store_failure_never_propagates(clock):
    class Broken:
        def record_rl(self, *_a, **_k):
            raise RuntimeError('disk gone')

    t = reward_tracker.RewardTracker(store=Broken(), clock=clock, autobind=False)
    t.begin(STATE, STRAT, now=clock.t)
    t.on_touch()
    clock.advance(31)
    assert t.settle_due() == 1                    # 落库炸了也只是日志


def test_no_store_is_silent(clock):
    t = reward_tracker.RewardTracker(store=None, clock=clock, autobind=False)
    t.begin(STATE, STRAT, now=clock.t)
    t.on_touch()
    clock.advance(31)
    assert t.settle_due() == 1
    assert t.policy_hint(STATE) == '' and t.state_hint() == ''


# ---------------------------------------------------------------- 注入提示词

def _seed(store, state, strategy, score, times):
    for _ in range(times):
        store.record_rl(state, strategy, score)


def test_policy_hint_needs_enough_samples(tracker, store):
    _seed(store, STATE, 'sad+nod+reply', 0.8, 1)
    assert tracker.policy_hint(STATE) == ''        # n=1 样本不足
    _seed(store, STATE, 'sad+nod+reply', 0.8, 1)
    hint = tracker.policy_hint(STATE)
    assert hint.startswith('【相处手感】') and '难过+nod+正常回应' in hint
    assert len(hint) <= 120 and hint.endswith('只作参考，别机械套用。')


def test_policy_hint_skips_negative_and_other_states(tracker, store):
    _seed(store, STATE, 'angry+shake_head+reply', -0.7, 3)
    _seed(store, '白天/闲聊', 'love+greet+reply', 0.9, 3)
    assert tracker.policy_hint(STATE) == ''
    assert '白天/闲聊' in tracker.policy_hint('白天/闲聊')


def test_policy_hint_caps_length(tracker, store):
    for i in range(5):
        _seed(store, STATE, f'emotion_with_long_name_{i}+action_{i}+reply', 0.5, 3)
    assert len(tracker.policy_hint(STATE, max_chars=40)) <= 40


def test_state_hint_picks_best_and_worst(tracker, store):
    _seed(store, STATE, 'sad+nod+reply', 0.7, 3)
    _seed(store, '白天/闲聊', 'angry+shake_head+reply', -0.6, 3)
    _seed(store, '白天/被夸', 'shy+tilt+reply', 0.3, 1)   # 样本不足不进法则
    law = tracker.state_hint(min_n=3)
    assert '最受用' in law and STATE in law
    assert '别再用' in law and '白天/闲聊' in law
    assert '白天/被夸' not in law
    assert len(law) <= 110


def test_state_hint_all_positive_has_no_warning(tracker, store):
    _seed(store, STATE, 'sad+nod+reply', 0.6, 3)
    law = tracker.state_hint(min_n=3)
    assert '最受用' in law and '别再用' not in law


# ---------------------------------------------------------------- 面板

@pytest.fixture()
def panel_client(monkeypatch, store, tracker):
    soul_panel = pytest.importorskip('soul_panel')
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    # 只装路由、不跑 lifespan：不碰设备链路、不建真实 memory.db
    monkeypatch.setattr(soul_panel, 'get_store', lambda: store)
    monkeypatch.setattr(soul_panel, 'get_reward', lambda: tracker)
    api = FastAPI()
    soul_panel.setup(api)
    return TestClient(api)


def test_panel_json_empty_ok(panel_client):
    data = panel_client.get('/soul/panel.json').json()
    assert data['ok'] is True
    assert data['stats'] == [] and data['recent'] == []
    assert data['reflection'] == '' and data['window_s'] == pytest.approx(30.0)


def test_panel_html_renders_rows(panel_client, store):
    store.record_rl(STATE, STRAT, 0.8, source='touch', detail='touch:+0.8')
    store.set_meta('rl_reflection', '深夜时「难过+nod」最受用。')
    html = panel_client.get('/soul/panel').text
    assert '情境' in html and STATE in html and STRAT in html
    assert 'touch:+0.8' in html and '最受用' in html


def test_panel_reset_form_redirects(panel_client, store):
    store.record_rl(STATE, STRAT, 0.8)
    r = panel_client.post('/soul/panel/reset',
                          data={'state': STATE, 'strategy': STRAT}, follow_redirects=False)
    assert r.status_code == 303 and r.headers['location'] == '/soul/panel'
    assert store.rl_stats() == []


def test_panel_lock_json(panel_client, store):
    store.record_rl(STATE, STRAT, 0.8)
    r = panel_client.post('/soul/panel/lock',
                          json={'state': STATE, 'strategy': STRAT, 'locked': True, 'format': 1})
    assert r.status_code == 200
    assert r.json()['ok'] is True and r.json()['locked'] is True
    assert store.rl_stats()[0]['locked'] is True


def test_panel_missing_key_is_400(panel_client):
    r = panel_client.post('/soul/panel/reset', json={'state': STATE})
    assert r.status_code == 400 and r.json()['ok'] is False
    r2 = panel_client.post('/soul/panel/lock', data={'state': STATE})
    assert r2.status_code == 400
    assert 'state/strategy required' in r2.text        # form 请求回 HTML 错误页


# ---------------------------------------------------------------- 接线

def test_hub_touch_feeds_tracker(tmp_path, monkeypatch, store):
    """app.py 接线：设备 event/touch 进来后追踪器拿到一条 touch 信号。"""
    app_module = pytest.importorskip('app')
    hub = app_module.Hub(FakeLink())
    tracker = reward_tracker.RewardTracker(store=store, autobind=False)
    hub.reward = tracker

    class QuietBubble:
        def on_event(self, _msg):
            return None

    hub.proactive = QuietBubble()
    tracker.begin(STATE, STRAT)
    asyncio.run(hub.on_device_msg({'type': 'event', 'name': 'touch', 'gesture': 'Press'}))
    tracker.settle_all()
    assert store.rl_events(1)[0]['source'] == 'touch'


class FakeLink:
    def connected(self) -> bool:
        return False

    async def send(self, _msg: dict) -> None:
        raise ConnectionError('link down')


def test_chat_session_attached_reward_records_turn(tmp_path, monkeypatch):
    """生产接线：ChatSession 挂上 reward 后，一轮对话必须落一条待结算 → 能结算。"""
    import time
    from types import SimpleNamespace

    chat_service = pytest.importorskip('chat_service')
    store = memory_store.MemoryStore(tmp_path / 'chat.db')
    tracker = reward_tracker.RewardTracker(store=store, autobind=False)

    sent = []

    async def emit(frame):
        sent.append(frame)

    async def fake_reply(text, **kwargs):
        return {'text': '抱抱，今天别硬扛了。', 'emotion': 'sad', 'action': 'nod', 'source': 'model'}

    monkeypatch.setattr('chat_service.ai_brain.reply', fake_reply)
    ws = object()
    hub = SimpleNamespace(
        controller=ws, device_hello={'caps': [], 'fw': 'test'}, chat_busy_until=0.0,
        last_state={'yaw': 0, 'pitch': 45}, last_state_at=time.monotonic(),
        last_error=None, last_error_at=0.0,
        limits=lambda: {'yaw': [-128, 128], 'pitch': [3, 65]},
        link=SimpleNamespace(connected=lambda: False, send=FakeLink().send),
    )
    session = chat_service.ChatSession(hub, ws, emit, body=lambda: None, store=store)
    session.reward = tracker

    asyncio.run(session.run({'id': 'c1', 'text': '今天好累'}))
    assert tracker.snapshot()['pending'] == 1, 'ChatSession 没有把策略登记进 reward_tracker'

    tracker.on_touch()
    tracker.settle_all()
    events = store.rl_events(1)
    assert events, '结算后必须有 rl_events 流水'
    assert events[0]['state'] == '白天/情绪低落'
    # 开了 Bandit 后学习键统一成 arm:xxx；旧的情绪+动作键仍走同一条结算通路。
    bandit = pytest.importorskip('policy_bandit')
    assert bandit.key_of(events[0]['strategy']) is not None, events[0]['strategy']
    assert events[0]['source'].startswith('touch')
    # 冷启动的第一次选择必然是「新尝试」，流水里必须标得出来。
    assert 'explore' in events[0]['source']
    store.close()
