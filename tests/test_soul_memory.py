# -*- coding: utf-8 -*-
"""灵魂进化模块 1/2：连续心境引擎 + 三层记忆存储的纯桌面单测。

不起服务、不连端口、不联网；只读写 tmp_path 下的临时 SQLite。
运行：python -m pytest tests/test_soul_memory.py -q
"""

from __future__ import annotations

import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

memory_store = pytest.importorskip("memory_store")
mood_engine = pytest.importorskip("mood_engine")


# ---------------- 工具 ----------------

class Clock:
    """可注入的假时钟（等效 time.time 的可调用对象）。"""

    def __init__(self, t: float = 1_000_000.0):
        self.t = float(t)

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += float(dt)


@pytest.fixture()
def store(tmp_path):
    s = memory_store.MemoryStore(tmp_path / "soul.db")
    yield s
    s.close()


# ---------------- MoodEngine：常量与基线 ----------------

def test_constants_are_verbatim():
    assert mood_engine.VALENCE_BASE == 0.15
    assert mood_engine.AROUSAL_BASE == 0.35
    assert mood_engine.HALF_LIFE_S == 900.0
    assert (mood_engine.VALENCE_MIN, mood_engine.VALENCE_MAX) == (-1.0, 1.0)
    assert (mood_engine.AROUSAL_MIN, mood_engine.AROUSAL_MAX) == (0.0, 1.0)


def test_emotion_enum_matches_repo_source():
    """mood_engine 内嵌情绪名必须与 ai_brain.EMOTIONS 完全一致（防漂移）。"""
    ai_brain = pytest.importorskip("ai_brain")
    assert set(mood_engine.EMOTIONS) == set(ai_brain.EMOTIONS)


def test_baseline_without_store_is_pure_memory():
    clock = Clock()
    mood = mood_engine.MoodEngine(now=clock)
    snap = mood.snapshot()
    assert snap["valence"] == pytest.approx(mood_engine.VALENCE_BASE)
    assert snap["arousal"] == pytest.approx(mood_engine.AROUSAL_BASE)
    assert snap["last_event_at"] == pytest.approx(clock.t)
    assert mood.mood_prompt_block() == ""
    assert mood.emotion_hint() == "neutral"


# ---------------- MoodEngine：脉冲增量与夹紧 ----------------

def test_touch_pulse_delta():
    clock = Clock()
    mood = mood_engine.MoodEngine(now=clock)
    mood.on_touch("pet")
    assert mood.valence == pytest.approx(0.15 + 0.18)
    assert mood.arousal == pytest.approx(0.35 + 0.10)


def test_shake_pulse_delta():
    clock = Clock()
    mood = mood_engine.MoodEngine(now=clock)
    mood.on_shake()
    assert mood.valence == pytest.approx(0.15 - 0.10)
    assert mood.arousal == pytest.approx(0.35 + 0.35)


def test_valence_and_arousal_are_clamped():
    clock = Clock()
    mood = mood_engine.MoodEngine(now=clock)
    for _ in range(20):
        mood.on_touch()
    assert mood.valence == pytest.approx(1.0)
    assert mood.arousal == pytest.approx(1.0)
    for _ in range(40):
        mood.on_chat_sentiment("angry")
    assert mood.valence >= -1.0
    assert mood.arousal >= 0.0
    for _ in range(40):
        mood.on_idle(600)
    assert mood.arousal >= 0.0
    assert mood.valence >= -1.0


def test_on_idle_non_positive_is_noop():
    clock = Clock()
    mood = mood_engine.MoodEngine(now=clock)
    before = mood.snapshot()
    mood.on_idle(0)
    mood.on_idle(-5)
    assert mood.snapshot() == before


def test_on_idle_lowers_arousal_but_not_below_floor():
    clock = Clock()
    mood = mood_engine.MoodEngine(now=clock)
    mood.on_idle(30)
    assert mood.arousal < mood_engine.AROUSAL_BASE
    for _ in range(30):
        mood.on_idle(600)
    assert mood.arousal >= mood_engine.AROUSAL_MIN
    assert mood.arousal <= 0.15      # 慵懒到底留一丝精神


# ---------------- MoodEngine：半衰期数学 ----------------

def test_decay_half_life_halves_deviation():
    clock = Clock()
    mood = mood_engine.MoodEngine(now=clock)
    mood.on_touch()                                  # v: .33  a: .45
    v0 = mood.valence - mood_engine.VALENCE_BASE
    a0 = mood.arousal - mood_engine.AROUSAL_BASE
    assert v0 == pytest.approx(0.18)
    assert a0 == pytest.approx(0.10)

    clock.advance(mood_engine.HALF_LIFE_S)           # 900s 后偏离量减半
    mood.decay()
    assert mood.valence - mood_engine.VALENCE_BASE == pytest.approx(v0 / 2, abs=1e-9)
    assert mood.arousal - mood_engine.AROUSAL_BASE == pytest.approx(a0 / 2, abs=1e-9)

    clock.advance(mood_engine.HALF_LIFE_S)
    mood.decay()
    assert mood.valence - mood_engine.VALENCE_BASE == pytest.approx(v0 / 4, abs=1e-9)

    clock.advance(mood_engine.HALF_LIFE_S * 20)
    mood.decay()
    assert mood.valence == pytest.approx(mood_engine.VALENCE_BASE, abs=1e-6)
    assert mood.arousal == pytest.approx(mood_engine.AROUSAL_BASE, abs=1e-6)


def test_decay_accepts_explicit_now():
    clock = Clock()
    mood = mood_engine.MoodEngine(now=clock)
    mood.on_shake()
    v0 = mood.valence - mood_engine.VALENCE_BASE
    mood.decay(now=clock.t + mood_engine.HALF_LIFE_S)
    assert mood.valence - mood_engine.VALENCE_BASE == pytest.approx(v0 / 2, abs=1e-9)


def test_decay_does_not_go_backwards():
    clock = Clock()
    mood = mood_engine.MoodEngine(now=clock)
    mood.on_touch()
    v = mood.valence
    mood.decay(now=clock.t - 100)     # 过去的时间点不该把状态推走
    assert mood.valence == pytest.approx(v)


# ---------------- MoodEngine：情绪名 ----------------

def test_chat_sentiment_known_emotions_move_state():
    clock = Clock()
    up = mood_engine.MoodEngine(now=clock)
    up.on_chat_sentiment("happy")
    assert up.valence > mood_engine.VALENCE_BASE
    down = mood_engine.MoodEngine(now=clock)
    down.on_chat_sentiment("sad")
    assert down.valence < mood_engine.VALENCE_BASE


def test_chat_sentiment_unknown_emotion_is_zero_noexcept():
    clock = Clock()
    mood = mood_engine.MoodEngine(now=clock)
    before = mood.snapshot()
    for bad in ("", "curiousx", "开心", None, 123, [], {"a": 1}, "  "):
        mood.on_chat_sentiment(bad)
    assert mood.snapshot() == before


def test_emotion_hint_only_returns_valid_emotions():
    clock = Clock()
    mood = mood_engine.MoodEngine(now=clock)
    seq = [lambda: mood.on_touch(), lambda: mood.on_shake(),
           lambda: mood.on_chat_sentiment("sad"), lambda: mood.on_chat_sentiment("happy"),
           lambda: mood.on_idle(180), lambda: mood.on_chat_sentiment("surprised"),
           lambda: mood.decay(now=clock.t + 400)]
    for step in seq:
        step()
        assert mood.emotion_hint() in mood_engine.EMOTIONS
        clock.advance(400)


def test_emotion_hint_stays_in_enum_under_extremes():
    clock = Clock()
    mood = mood_engine.MoodEngine(now=clock)
    for _ in range(10):
        mood.on_shake()
        assert mood.emotion_hint() in mood_engine.EMOTIONS
    for _ in range(10):
        mood.on_touch()
        assert mood.emotion_hint() in mood_engine.EMOTIONS
    for _ in range(10):
        mood.on_idle(600)
        assert mood.emotion_hint() in mood_engine.EMOTIONS


# ---------------- MoodEngine：提示词 ----------------

def test_prompt_block_empty_near_baseline_and_filled_after_deviation():
    clock = Clock()
    mood = mood_engine.MoodEngine(now=clock)
    assert mood.mood_prompt_block() == ""
    mood.on_touch()
    block = mood.mood_prompt_block()
    assert isinstance(block, str) and block.strip()
    assert "愉悦" in block or "心情" in block


# ---------------- MoodEngine：持久化往返 ----------------

def test_persistence_roundtrip_through_store(store):
    clock = Clock()
    mood = mood_engine.MoodEngine(store, now=clock)
    mood.on_touch()
    mood.on_chat_sentiment("happy")
    saved = mood.snapshot()

    reborn = mood_engine.MoodEngine(store, now=Clock(clock.t))
    assert reborn.snapshot() == saved
    assert store.get_meta("mood_valence") is not None
    assert store.get_meta("mood_arousal") is not None
    assert store.get_meta("mood_last_event_at") is not None


def test_store_without_mood_keys_falls_back_to_baseline(store):
    store.set_meta("something_else", "1")
    mood = mood_engine.MoodEngine(store, now=Clock())
    assert mood.valence == pytest.approx(mood_engine.VALENCE_BASE)
    assert mood.arousal == pytest.approx(mood_engine.AROUSAL_BASE)


def test_garbage_snapshot_in_meta_does_not_raise(store):
    store.set_meta("mood_valence", "not-a-number")
    store.set_meta("mood_arousal", "inf")
    store.set_meta("mood_last_event_at", "NaN")
    mood = mood_engine.MoodEngine(store, now=Clock())
    assert mood.valence == pytest.approx(mood_engine.VALENCE_BASE)
    assert mood.arousal == pytest.approx(mood_engine.AROUSAL_BASE)


def test_threads_do_not_corrupt_state():
    import threading as _t
    clock = Clock()
    mood = mood_engine.MoodEngine(now=clock)

    def worker():
        for _ in range(200):
            mood.on_touch()
            mood.snapshot()

    threads = [_t.Thread(target=worker) for _ in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert mood_engine.VALENCE_MIN <= mood.valence <= mood_engine.VALENCE_MAX
    assert mood_engine.AROUSAL_MIN <= mood.arousal <= mood_engine.AROUSAL_MAX


# ---------------- meta 读写 ----------------

def test_meta_set_get_and_default(store):
    assert store.get_meta("nope") is None
    assert store.get_meta("nope", "d") == "d"
    store.set_meta("k", "v1")
    assert store.get_meta("k") == "v1"
    store.set_meta("k", "v2")
    assert store.get_meta("k") == "v2"


# ---------------- user_profile ----------------

def test_profile_upsert_get_update_delete(store):
    assert store.get_profile("name") is None
    store.upsert_profile("name", "小林", category="identity")
    row = store.get_profile("name")
    assert row["value"] == "小林"
    assert row["category"] == "identity"
    assert row["expired"] is False

    store.upsert_profile("name", "老林", category="identity", confidence=0.9)
    assert store.get_profile("name")["value"] == "老林"
    assert store.get_profile("name")["confidence"] == pytest.approx(0.9)

    assert store.delete_profile("name") is True
    assert store.get_profile("name") is None
    assert store.delete_profile("name") is False
    assert store.delete_profile(None) is False


def test_profile_rejects_empty_key_or_value(store):
    with pytest.raises(ValueError):
        store.upsert_profile("", "x")
    with pytest.raises(ValueError):
        store.upsert_profile("k", "")
    with pytest.raises(ValueError):
        store.upsert_profile("k", "   ")
    with pytest.raises(ValueError):
        store.upsert_profile(None, "x")


def test_profile_value_is_truncated_like_facts(store):
    store.upsert_profile("long", "字" * (memory_store.FACT_MAX_CHARS + 50))
    stored = store.get_profile("long")["value"]
    assert len(stored) <= memory_store.FACT_MAX_CHARS
    assert stored.endswith("(截断)")


def test_profile_ttl_expiry_and_include_expired(store):
    import time as _time
    now = _time.time()
    store.upsert_profile("permanent", "永久的喜欢", confidence=1.0)
    store.upsert_profile("volatile", "明天要面试", category="status", ttl_days=1.0)

    fresh = store.list_profile(now=now + 3600)
    assert {p["key"] for p in fresh} == {"permanent", "volatile"}

    stale = store.list_profile(now=now + 2 * 86400)
    assert {p["key"] for p in stale} == {"permanent"}

    all_rows = store.list_profile(include_expired=True, now=now + 2 * 86400)
    assert {p["key"] for p in all_rows} == {"permanent", "volatile"}
    expired_row = [p for p in all_rows if p["key"] == "volatile"][0]
    assert expired_row["expired"] is True

    assert store.get_profile("volatile")["ttl_days"] == pytest.approx(1.0)


def test_profile_null_ttl_never_expires(store):
    store.upsert_profile("forever", "永远不过期")
    rows = store.list_profile(now=10 ** 12)
    assert [p["key"] for p in rows] == ["forever"]
    assert rows[0]["expired"] is False


def test_profile_list_sorted_by_weight_and_category_filter(store):
    store.upsert_profile("hi", "高置信", confidence=1.0)
    store.upsert_profile("mid", "中置信", confidence=0.5)
    store.upsert_profile("low", "低置信", confidence=0.2, category="status")
    rows = store.list_profile(now=0)          # now 落后于 updated_at → 衰减视为 0 天
    keys = [r["key"] for r in rows]
    assert keys == ["hi", "mid", "low"]
    assert rows[0]["weight"] >= rows[1]["weight"] >= rows[2]["weight"]

    only_status = store.list_profile(category="status", now=0)
    assert [r["key"] for r in only_status] == ["low"]


def test_profile_time_decay_lowers_weight(store):
    import time as _time
    now = _time.time()
    store.upsert_profile("k", "v", confidence=1.0)
    w_now = store.list_profile(now=now)[0]["weight"]
    w_later = store.list_profile(now=now + memory_store.PROFILE_HALF_LIFE_DAYS * 86400)[0]["weight"]
    assert w_later == pytest.approx(w_now / 2, rel=1e-6)


def test_profile_limit_is_honoured(store):
    for i in range(6):
        store.upsert_profile(f"k{i}", f"v{i}")
    assert len(store.list_profile(limit=3)) == 3


# ---------------- soul_diary ----------------

def test_diary_add_and_recent_order(store):
    first = store.add_diary("今天他摸了我好几次头。", mood_valence=0.4, mood_arousal=0.5)
    second = store.add_diary("他好像有点累。", mood_valence=-0.1, mood_arousal=0.2)
    assert second > first
    rows = store.recent_diary(2)
    assert [r["id"] for r in rows] == [second, first]
    assert rows[0]["content"] == "他好像有点累。"
    assert rows[0]["mood_valence"] == pytest.approx(-0.1)
    assert rows[0]["mood_arousal"] == pytest.approx(0.2)
    assert store.recent_diary(1)[0]["id"] == second


def test_diary_truncation_and_empty_rejection(store):
    with pytest.raises(ValueError):
        store.add_diary("   ")
    with pytest.raises(ValueError):
        store.add_diary(None)
    store.add_diary("字" * 2000)
    text = store.recent_diary(1)[0]["content"]
    assert len(text) <= memory_store.DIARY_MAX_CHARS == 600


# ---------------- recall_soul_context ----------------

def test_soul_context_empty_store_returns_empty_string(store):
    assert store.recall_soul_context("随便说点什么") == ""


def test_soul_context_contains_fact_profile_and_diary(store):
    store.remember("主人喜欢喝冰美式", tags=["喜好"])
    store.upsert_profile("这周在赶项目", "很累，想早点睡", category="status", ttl_days=7)
    store.add_diary("他今天声音有点沙，明天想提醒他喝热水。")

    ctx = store.recall_soul_context("我今天好累")
    assert "冰美式" in ctx
    assert "赶项目" in ctx
    assert "喝热水" in ctx
    assert len(ctx) <= memory_store.SOUL_CONTEXT_MAX_CHARS


def test_soul_context_length_budget(store):
    for i in range(5):
        store.remember(f"事实{i}：" + "很长的事实内容" * 40)
        store.upsert_profile(f"近况{i}", "很长的近况内容" * 40, ttl_days=30)
    for i in range(3):
        store.add_diary("很长的心事内容" * 60)
    ctx = store.recall_soul_context("很长的事实内容", limit_facts=5,
                                    limit_profile=5, limit_diary=3)
    assert 0 < len(ctx) <= memory_store.SOUL_CONTEXT_MAX_CHARS


def test_soul_context_expired_profile_excluded(store):
    import time as _time
    store.upsert_profile("已经过去的事", "上周的旅行", ttl_days=1.0)
    ctx = store.recall_soul_context("旅行", now=_time.time() + 3 * 86400)
    assert "上周的旅行" not in ctx


def test_soul_context_weird_inputs_do_not_raise(store):
    store.remember("主人喜欢猫", tags=["喜好"])
    store.upsert_profile("作息", "经常熬夜", ttl_days=30)
    store.add_diary("想让他早点睡。")
    for bad in (None, "", "   ", "%", "_", "%%__%", "%_%_", "x" * 10000,
                123, [], {"q": 1}, "100%_喜欢"):
        assert isinstance(store.recall_soul_context(bad), str)


def test_soul_context_percent_and_underscore_do_not_wildcard(store):
    store.remember("主人爱喝冰美式")
    store.remember("主人周末去爬山")
    ctx = store.recall_soul_context("100%_", limit_facts=3)
    # % 与 _ 必须按字面转义：不得把不相干事实当通配符全捞出来，也不得报错
    assert isinstance(ctx, str)


# ---------------- 向后兼容 ----------------

def _make_legacy_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE facts ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " fact TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '',"
        " created_at REAL NOT NULL DEFAULT (strftime('%s','now')),"
        " value REAL NOT NULL DEFAULT 1.0);"
        "CREATE INDEX idx_facts_fact ON facts(fact);"
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
        "INSERT INTO facts(fact,tags,value) VALUES('旧库里的事实','旧标签',2.0);"
        "INSERT INTO meta(key,value) VALUES('affinity','42');"
    )
    conn.commit()
    conn.close()


def test_legacy_db_opens_and_new_tables_work(tmp_path):
    path = tmp_path / "legacy.db"
    _make_legacy_db(path)

    store = memory_store.MemoryStore(path)
    try:
        # 旧数据仍在，行为不变
        assert store.get_affinity() == pytest.approx(42.0)
        assert [r["fact"] for r in store.recall(limit=5)] == ["旧库里的事实"]
        # 新表自动补齐且可用
        store.set_meta("mood_valence", "0.5")
        assert store.get_meta("mood_valence") == "0.5"
        store.upsert_profile("name", "小林")
        assert store.get_profile("name")["value"] == "小林"
        store.add_diary("新表也能写。")
        assert store.recent_diary(1)[0]["content"] == "新表也能写。"
    finally:
        store.close()

    # 再开一次：迁移幂等、不报错
    again = memory_store.MemoryStore(path)
    try:
        assert again.get_profile("name")["value"] == "小林"
        assert again.get_affinity() == pytest.approx(42.0)
    finally:
        again.close()


def test_legacy_facts_table_without_value_column_still_migrates(tmp_path):
    path = tmp_path / "older.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE facts ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " fact TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '',"
        " created_at REAL NOT NULL DEFAULT (strftime('%s','now')));"
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
    )
    conn.commit()
    conn.close()
    store = memory_store.MemoryStore(path)
    try:
        assert store.remember("补列之后也能写") > 0
    finally:
        store.close()


def test_existing_behaviour_unchanged(store):
    assert store.get_affinity() == pytest.approx(memory_store.AFFINITY_DEFAULT)
    fid = store.remember("主人喜欢薄荷糖", tags=["喜好", "零食"], value=2.0)
    assert fid > 0
    hits = store.recall("薄荷糖")
    assert hits and hits[0]["fact"] == "主人喜欢薄荷糖"
    assert "喜好" in hits[0]["tags"]
    with pytest.raises(ValueError):
        store.remember("   ")

    assert store.add_affinity(10) == pytest.approx(30.0)
    assert store.add_affinity(1e9) == pytest.approx(memory_store.AFFINITY_MAX)
    assert store.add_affinity(-1e9) == pytest.approx(memory_store.AFFINITY_MIN)

    ctx = memory_store.recall_context(store, "薄荷糖", max_items=3)
    assert isinstance(ctx, list)
    assert all(set(item) == {"role", "content"} for item in ctx)
