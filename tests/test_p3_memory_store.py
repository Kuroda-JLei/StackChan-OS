"""P3 memory_store：SQLite 记忆持久化 + 好感度夹紧 + 并发/坏库边界。

契约见 tests/P3_CONTRACT.md §2。模块缺失时整文件 skip。
运行：python -m pytest tests/test_p3_memory_store.py -q
"""

from __future__ import annotations

import os
import re
import sys
import threading

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

memory_store = pytest.importorskip("memory_store")

MemoryStore = getattr(memory_store, "MemoryStore", None) or getattr(memory_store, "Memory", None)
if MemoryStore is None:  # pragma: no cover - 契约缺失
    pytest.skip("memory_store 未提供 MemoryStore/Memory 类", allow_module_level=True)

AFFINITY_MIN = float(getattr(memory_store, "AFFINITY_MIN", 0.0))
AFFINITY_MAX = float(getattr(memory_store, "AFFINITY_MAX", 100.0))


def _require(obj, *names):
    for n in names:
        if hasattr(obj, n):
            return n
    pytest.fail(f"{type(obj).__name__} 缺少契约方法：{names}")


def _remember(store, fact, **kw):
    name = _require(store, "remember", "add")
    return getattr(store, name)(fact, **kw)


def _facts(store, limit=100):
    name = _require(store, "recall", "search", "list")
    rows = getattr(store, name)(limit=limit)
    out = []
    for r in rows:
        if isinstance(r, dict):
            out.append(str(r.get("fact", r.get("text", ""))))
        else:
            out.append(str(r))
    return out


def _affinity(store):
    if hasattr(store, "get_affinity"):
        return float(store.get_affinity())
    if hasattr(store, "affinity"):
        a = store.affinity
        return float(a() if callable(a) else a)
    pytest.fail("MemoryStore 缺少 get_affinity() 或 affinity 属性")


def _add_affinity(store, delta):
    if hasattr(store, "add_affinity"):
        return float(store.add_affinity(delta))
    if hasattr(store, "set_affinity"):
        return float(store.set_affinity(_affinity(store) + delta))
    pytest.fail("MemoryStore 缺少 add_affinity()/set_affinity()")


def test_persist_across_reopen(tmp_path):
    db = tmp_path / "mem.db"
    s = MemoryStore(db)
    _remember(s, "用户喜欢喝冰美式")
    s.close()

    s2 = MemoryStore(db)
    try:
        assert any("冰美式" in f for f in _facts(s2)), "重开 DB 后记忆丢失"
    finally:
        s2.close()


def test_affinity_clamped_high(tmp_path):
    s = MemoryStore(tmp_path / "a.db")
    try:
        _add_affinity(s, 1e9)
        assert _affinity(s) <= AFFINITY_MAX + 1e-6, f"好感度上溢：{_affinity(s)} > {AFFINITY_MAX}"
    finally:
        s.close()


def test_affinity_clamped_low(tmp_path):
    s = MemoryStore(tmp_path / "b.db")
    try:
        _add_affinity(s, -1e9)
        assert _affinity(s) >= AFFINITY_MIN - 1e-6, f"好感度下溢：{_affinity(s)} < {AFFINITY_MIN}"
    finally:
        s.close()


def test_concurrent_writes_do_not_corrupt(tmp_path):
    db = tmp_path / "c.db"
    s = MemoryStore(db)
    n_threads, per = 6, 20

    def worker(tid):
        for i in range(per):
            try:
                _remember(s, f"线程{tid}-记忆{i}")
            except Exception:  # noqa: BLE001 - 并发实现细节不同，只要不损坏即可
                pass

    try:
        threads = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)
        s.close()
    finally:
        try:
            s.close()
        except Exception:  # noqa: BLE001
            pass

    s2 = MemoryStore(db)
    try:
        facts = _facts(s2, limit=1000)
        assert len(facts) >= 1, "并发写入后 DB 为空或损坏"
    finally:
        s2.close()


def test_bad_db_file_raises(tmp_path):
    db = tmp_path / "not_a_db.db"
    db.write_bytes(b"this is definitely not a sqlite database\x00\x01\x02" * 10)
    with pytest.raises(Exception):
        s = MemoryStore(db)
        # 若构造没报错，任何一次真实读写也应报错
        _remember(s, "一条记忆")
        s.close()


def test_empty_fact_rejected_or_ignored(tmp_path):
    s = MemoryStore(tmp_path / "e.db")
    try:
        try:
            _remember(s, "")
        except ValueError:
            pass
        facts = _facts(s)
        assert "" not in [f.strip() for f in facts], "空事实不应被写入"
    finally:
        s.close()


def test_long_fact_no_crash(tmp_path):
    s = MemoryStore(tmp_path / "f.db")
    try:
        _remember(s, "长" * 100000)
        assert len(_facts(s)) >= 1
    finally:
        s.close()


@pytest.mark.slow
@pytest.mark.skipif(
    not os.environ.get("STACKCHAN_STRESS"),
    reason="压测用例，设 STACKCHAN_STRESS=1 开启",
)
def test_read_write_stress_under_budget(tmp_path):
    """SQLite 读写压测：500 写 + 200 读，预算 10s 内完成且数据不丢。"""
    import time

    db = tmp_path / "stress.db"
    s = MemoryStore(db)
    t0 = time.monotonic()
    try:
        for i in range(500):
            _remember(s, f"压测记忆-{i}")
        for _ in range(200):
            _facts(s, limit=10)
    finally:
        s.close()
    dt = time.monotonic() - t0

    s2 = MemoryStore(db)
    try:
        total = len(_facts(s2, limit=1000))
    finally:
        s2.close()
    assert total >= 500, f"压测后只读到 {total} 条，数据丢失"
    assert dt < 10.0, f"读写压测超预算：{dt:.2f}s > 10s"
