# -*- coding: utf-8 -*-
"""memory_store — SQLite 长期记忆 + 好感度养成。

契约：tests/P3_CONTRACT.md §2（唯一真源；先改契约再改实现）。

设计要点（精而细）：
- 单连接 + ``threading.Lock``（``check_same_thread=False``）：所有写路径串行化，
  多线程并发 ``remember`` 不损坏；WAL 模式让读不被写阻塞。
- 构造时主动校验文件合法性：非 SQLite 文件立刻抛 ``ValueError``，
  绝不悄悄建空库覆盖用户数据。
- 好感度是单一浮点值，读写都夹紧在 [AFFINITY_MIN, AFFINITY_MAX]；
  越界累加钉在边界而不是拒绝。
- 空/纯空白事实拒绝写入（ValueError）；超长事实截断到 FACT_MAX_CHARS。

状态机：无（同步 CRUD，无内部异步状态）。
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading

AFFINITY_MIN = 0.0
AFFINITY_MAX = 100.0
AFFINITY_DEFAULT = 20.0         # 初次见面的基础好感
FACT_MAX_CHARS = 4000           # 超长事实截断上限
FACT_TRUNCATED = 3800           # 实际存截断到此长度，留标记余量
_TAG_SPLIT = re.compile(r"[，,、;；\s]+")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    fact       TEXT    NOT NULL,
    tags       TEXT    NOT NULL DEFAULT '',
    created_at REAL    NOT NULL DEFAULT (strftime('%s','now')),
    value      REAL    NOT NULL DEFAULT 1.0
);
CREATE INDEX IF NOT EXISTS idx_facts_fact ON facts(fact);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class MemoryStore:
    """长期记忆 + 好感度的最小实现。线程安全。"""

    def __init__(self, db_path: str | os.PathLike):
        self._path = str(db_path)
        exists = os.path.exists(self._path) and os.path.getsize(self._path) > 0
        try:
            self._db = sqlite3.connect(self._path, check_same_thread=False)
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            # 语音/文本两连接共用一库（契约 §5.5）：写-写冲突短暂等待而非立即报错
            self._db.execute("PRAGMA busy_timeout=3000")
            if exists:
                # 坏库不静默：非法文件在这里就会炸
                self._db.execute("SELECT count(*) FROM sqlite_master").fetchone()
            self._db.executescript(_SCHEMA)
            self._db.commit()
            # P6 记忆分层：旧库补 value 列（幂等，按 pragma 判定）。
            cols = {row[1] for row in self._db.execute("PRAGMA table_info(facts)").fetchall()}
            if "value" not in cols:
                self._db.execute(
                    "ALTER TABLE facts ADD COLUMN value REAL NOT NULL DEFAULT 1.0")
                self._db.commit()
        except sqlite3.DatabaseError as exc:
            try:
                self._db.close()
            except Exception:  # noqa: BLE001
                pass
            raise ValueError(f"不是合法的 SQLite 数据库文件: {self._path}") from exc
        self._lock = threading.RLock()   # 可重入：add_affinity 内会再读 get_affinity
        # 好感度基线：首次建库写入 AFFINITY_DEFAULT
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM meta WHERE key='affinity'").fetchone()
            if row is None:
                self._db.execute(
                    "INSERT INTO meta(key,value) VALUES('affinity',?)",
                    (str(AFFINITY_DEFAULT),))
                self._db.commit()

    # ---------- 事实 ----------

    def remember(self, fact: str, *, tags: list[str] | None = None, value: float = 1.0) -> int:
        """写入一条记忆，返回 id。空白拒绝，超长截断。

        value 是记忆价值权重（P6 记忆分层）：用户喜好/名字/约定/重要事实更高，
        召回时按 value → 命中数 → 新旧排序，一次性闲聊压根不落库（由调用方筛）。
        """
        if not isinstance(fact, str) or not fact.strip():
            raise ValueError("空事实不入库")
        text = fact.strip()
        if len(text) > FACT_MAX_CHARS:
            text = text[:FACT_TRUNCATED] + "…(截断)"
        tag_text = ",".join(
            t.strip() for t in (tags or []) if isinstance(t, str) and t.strip())
        with self._lock:
            weight = float(value) if isinstance(value, (int, float)) and value > 0 else 1.0
            cur = self._db.execute(
                "INSERT INTO facts(fact,tags,value) VALUES(?,?,?)", (text, tag_text, weight))
            self._db.commit()
            return int(cur.lastrowid)

    def recall(self, query: str | None = None, limit: int = 5) -> list[dict]:
        """最近记忆（可选关键词粗筛）：新→旧，每条含 fact/tags/created_at。"""
        limit = max(1, min(int(limit), 1000))
        with self._lock:
            if query and query.strip():
                # 关键词粗检：中文友好，无 FTS 依赖。用户词里的 %/_ 必须转义，
                # 否则 "100%" 这类查询会退化成通配符把不相干事实全捞出来（巡检 F4）。
                esc = (query.strip()[:80]
                       .replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_"))
                like = f"%{esc}%"
                rows = self._db.execute(
                    "SELECT id,fact,tags,created_at,value FROM facts"
                    " WHERE fact LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\'"
                    " ORDER BY id DESC LIMIT ?", (like, like, limit)).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT id,fact,tags,created_at,value FROM facts"
                    " ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{"id": r[0], "fact": r[1],
                 "tags": _TAG_SPLIT.split(r[2]) if r[2] else [],
                 "created_at": r[3], "value": r[4]} for r in rows]

    # ---------- 好感度 ----------

    def get_affinity(self) -> float:
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM meta WHERE key='affinity'").fetchone()
        return _clamp(float(row[0]) if row else AFFINITY_DEFAULT)

    def add_affinity(self, delta: float) -> float:
        """累加并夹紧到 [AFFINITY_MIN, AFFINITY_MAX]，返回新值。"""
        with self._lock:
            cur = self.get_affinity()
            new = _clamp(cur + float(delta))
            self._db.execute(
                "UPDATE meta SET value=? WHERE key='affinity'", (str(new),))
            self._db.commit()
        return new

    # ---------- 生命周期 ----------

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def __del__(self):  # 兜底释放（正常路径应显式 close）
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass


def _clamp(v: float) -> float:
    return max(AFFINITY_MIN, min(AFFINITY_MAX, v))


# ---------------------------------------------------------------------------
# 召回口径（契约 §4.3 方案 B / §5.1）：voice_assistant 与 chat_service 共用本实现，
# 任何模块不得再维护第二份切词/召回逻辑。
# ---------------------------------------------------------------------------

_KEYWORD_CAND_LIMIT = 24          # 滑窗候选上限（契约 §4.3 建议 ≤24）
_PUNCT_SPLIT = re.compile(r"[\W_]+", re.UNICODE)


def keywords(text: str) -> list[str]:
    """标点/空白切分 → 中文片段取 2、3 字滑窗；去重保序，上限 24 个候选。"""
    segments = [seg for seg in _PUNCT_SPLIT.split(text or "") if seg]
    seen: list[str] = []
    for seg in segments:
        for width in (2, 3):
            for i in range(len(seg) - width + 1):
                cand = seg[i:i + width]
                if cand not in seen:
                    seen.append(cand)
        if seg not in seen:
            seen.append(seg)
    return seen[:_KEYWORD_CAND_LIMIT]


def _weight(row: dict) -> float:
    """记忆价值权重（P6）：老库/未分级事实默认 1.0，排序行为与原来一致。"""
    v = row.get("value")
    return float(v) if isinstance(v, (int, float)) and v > 0 else 1.0


def recall_context(store: "MemoryStore", text: str, *, max_items: int = 3) -> list[dict]:
    """关键词命中（按命中数排序）优先 + 最近 3 条兜底，合并去重 ≤max_items。

    返回可直接进 ai_brain.reply 的 context 条目 [{"role","content"}...]。
    本函数不吞异常（保持可测）；降级由调用方按契约 §5.3 兜底。
    """
    hits: dict[int, dict] = {}
    counts: dict[int, int] = {}
    for cand in keywords(text):
        for row in store.recall(query=cand, limit=max_items):
            hits[row["id"]] = row
            counts[row["id"]] = counts.get(row["id"], 0) + 1
    # P6：价值高的先出（喜好/名字/约定 > 闲聊），再按命中数、再按新旧。
    # 全部为默认权重 1.0 时与旧排序完全等价。
    ranked = sorted(counts, key=lambda i: (-_weight(hits[i]), -counts[i], -i))
    recent = store.recall(limit=max_items)
    for row in recent:
        if row["id"] not in counts:
            ranked.append(row["id"])
    picked = [hits[i] for i in ranked[:max_items] if i in hits]
    picked_ids = {r["id"] for r in picked}
    for row in recent:                # 兜底：无命中也要有最近事实进上下文
        if len(picked) >= max_items:
            break
        if row["id"] not in picked_ids:
            picked.append(row)
            picked_ids.add(row["id"])
    return [{"role": "user", "content": r["fact"]} for r in picked]
