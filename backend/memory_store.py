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
import time

AFFINITY_MIN = 0.0
AFFINITY_MAX = 100.0
AFFINITY_DEFAULT = 20.0         # 初次见面的基础好感
FACT_MAX_CHARS = 4000           # 超长事实截断上限
FACT_TRUNCATED = 3800           # 实际存截断到此长度，留标记余量
DIARY_MAX_CHARS = 600            # 单条心事截断上限（SDD 要求约 600 字）
PROFILE_HALF_LIFE_DAYS = 30.0    # 画像时间衰减半衰期：一个月后权重减半
SOUL_CONTEXT_MAX_CHARS = 400     # recall_soul_context 总长上限（约 400 字）
RL_REWARD_MIN, RL_REWARD_MAX = -1.0, 1.0   # 单次奖励夹紧区间
RL_KEY_MAX_CHARS = 80            # 情境/策略键截断上限（防脏输入撑爆索引）
RL_EVENT_KEEP = 2000             # 流水只留最近 2000 条（老记录定期裁掉）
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
-- 灵魂进化（SDD 2026-12-08 模块 1）：三层记忆的第二/三层。
-- 老库打开靠 CREATE TABLE IF NOT EXISTS 自动补齐，不迁不改旧表。
CREATE TABLE IF NOT EXISTS user_profile (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    category   TEXT NOT NULL DEFAULT 'general',
    confidence REAL NOT NULL DEFAULT 1.0,
    updated_at REAL NOT NULL,
    ttl_days   REAL
);
CREATE INDEX IF NOT EXISTS idx_profile_category ON user_profile(category);
CREATE TABLE IF NOT EXISTS soul_diary (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    content      TEXT NOT NULL,
    mood_valence REAL NOT NULL DEFAULT 0.0,
    mood_arousal REAL NOT NULL DEFAULT 0.0,
    created_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_diary_created ON soul_diary(created_at);
-- 相处学习（RL 轻量版）：只做「策略 -> 真实反应」的规则奖励累计，不训练模型。
-- rl_events       原始打分流水（回合结束后可回溯「她为什么突然变乖/变闹」）
-- rl_policy_stats 每个情境下各策略的偏好分值（n + 运行均值 + 锁死位）
CREATE TABLE IF NOT EXISTS rl_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    state_key    TEXT    NOT NULL,
    strategy_key TEXT    NOT NULL,
    reward       REAL    NOT NULL,
    source       TEXT    NOT NULL DEFAULT '',
    detail       TEXT    NOT NULL DEFAULT '',
    created_at   REAL    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rl_events_state ON rl_events(state_key, id);
CREATE TABLE IF NOT EXISTS rl_policy_stats (
    state_key    TEXT    NOT NULL,
    strategy_key TEXT    NOT NULL,
    n            INTEGER NOT NULL DEFAULT 0,
    mean         REAL    NOT NULL DEFAULT 0.0,
    locked       INTEGER NOT NULL DEFAULT 0,
    updated_at   REAL    NOT NULL,
    PRIMARY KEY (state_key, strategy_key)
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

    # ---------- 元数据（键值；MoodEngine 快照等复用） ----------

    def set_meta(self, key: str, value: str) -> None:
        """写/覆盖一条 meta。键必须非空字符串，值按 str() 落库。"""
        if not isinstance(key, str) or not key.strip():
            raise ValueError("空 meta 键不入库")
        with self._lock:
            self._db.execute(
                "INSERT INTO meta(key,value) VALUES(?,?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key.strip(), "" if value is None else str(value)))
            self._db.commit()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        """读 meta；缺键/坏键返回 default，不抛异常。"""
        if not isinstance(key, str) or not key.strip():
            return default
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM meta WHERE key=?", (key.strip(),)).fetchone()
        return row[0] if row is not None else default

    # ---------- 第二层：结构化画像 / 动态近况 ----------

    def upsert_profile(self, key: str, value: str, *, category: str = "general",
                       confidence: float = 1.0, ttl_days: float | None = None) -> None:
        """写入/覆盖一条画像。空 key/value 抛 ValueError；超长按事实规则截断。

        ttl_days=None 表示永不过期；给出时从本次 updated_at 起算。
        confidence 夹紧到 [0, 1]，ttl_days 非正数视作立即过期（保留调用方语义）。
        """
        if not isinstance(key, str) or not key.strip():
            raise ValueError("空画像键不入库")
        if not isinstance(value, str) or not value.strip():
            raise ValueError("空画像值不入库")
        text = value.strip()
        if len(text) > FACT_MAX_CHARS:
            text = text[:FACT_TRUNCATED] + "…(截断)"
        cat = category.strip() if isinstance(category, str) and category.strip() else "general"
        conf = 1.0
        try:
            conf = max(0.0, min(1.0, float(confidence)))
        except (TypeError, ValueError):
            conf = 1.0
        if conf != conf:                 # NaN：min/max 的结果随参数顺序变，显式落回默认
            conf = 1.0
        ttl: float | None = None
        if ttl_days is not None:
            try:
                ttl = float(ttl_days)
            except (TypeError, ValueError):
                ttl = None
            if ttl is not None and ttl != ttl:      # NaN
                ttl = None
        with self._lock:
            self._db.execute(
                "INSERT INTO user_profile(key,value,category,confidence,updated_at,ttl_days)"
                " VALUES(?,?,?,?,?,?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
                " category=excluded.category, confidence=excluded.confidence,"
                " updated_at=excluded.updated_at, ttl_days=excluded.ttl_days",
                (key.strip(), text, cat, conf, time.time(), ttl))
            self._db.commit()

    def get_profile(self, key: str) -> dict | None:
        """读一条画像，返回行字典并带 expired 标记；不存在返回 None。"""
        if not isinstance(key, str) or not key.strip():
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT key,value,category,confidence,updated_at,ttl_days"
                " FROM user_profile WHERE key=?", (key.strip(),)).fetchone()
        if row is None:
            return None
        item = _profile_row(row)
        item["expired"] = _profile_expired(row, time.time())
        return item

    def list_profile(self, *, category: str | None = None,
                     include_expired: bool = False, limit: int = 20,
                     now: float | None = None) -> list[dict]:
        """按「confidence × 时间衰减」权重降序；默认剔除已过期条目。"""
        try:
            limit = max(1, min(int(limit), 500))
        except (TypeError, ValueError):
            limit = 20
        ts = time.time() if now is None else float(now)
        sql = ("SELECT key,value,category,confidence,updated_at,ttl_days FROM user_profile")
        args: list = []
        if isinstance(category, str) and category.strip():
            sql += " WHERE category=?"
            args.append(category.strip())
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        out: list[dict] = []
        for row in rows:
            expired = _profile_expired(row, ts)
            if expired and not include_expired:
                continue
            item = _profile_row(row)
            item["expired"] = expired
            item["weight"] = _profile_weight(item, ts)
            out.append(item)
        # 权重高→低；同权重时新→旧（稳定输出，测试可断言）
        out.sort(key=lambda r: (-r["weight"], -r["updated_at"]))
        return out[:limit]

    def delete_profile(self, key: str) -> bool:
        """删除一条画像；真的删到了返回 True。"""
        if not isinstance(key, str) or not key.strip():
            return False
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM user_profile WHERE key=?", (key.strip(),))
            self._db.commit()
            return cur.rowcount > 0

    # ---------- 第三层：心事日记 ----------

    def add_diary(self, content: str, *, mood_valence: float = 0.0,
                  mood_arousal: float = 0.0) -> int:
        """写一条第一人称心事，返回 id。空白抛 ValueError；内容截断到 600 字。"""
        if not isinstance(content, str) or not content.strip():
            raise ValueError("空心事不入库")
        text = content.strip()
        if len(text) > DIARY_MAX_CHARS:
            text = text[:DIARY_MAX_CHARS - 1] + "…"
        v = _safe_float(mood_valence, 0.0)
        a = _safe_float(mood_arousal, 0.0)
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO soul_diary(content,mood_valence,mood_arousal,created_at)"
                " VALUES(?,?,?,?)", (text, v, a, time.time()))
            self._db.commit()
            return int(cur.lastrowid)

    def recent_diary(self, limit: int = 2) -> list[dict]:
        """最近的心事，新→旧；每条含 id/content/mood_valence/mood_arousal/created_at。"""
        try:
            limit = max(1, min(int(limit), 200))
        except (TypeError, ValueError):
            limit = 2
        with self._lock:
            rows = self._db.execute(
                "SELECT id,content,mood_valence,mood_arousal,created_at"
                " FROM soul_diary ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{"id": r[0], "content": r[1], "mood_valence": r[2],
                 "mood_arousal": r[3], "created_at": r[4]} for r in rows]

    # ---------- 灵魂上下文拼装 ----------

    def recall_soul_context(self, user_text: str, *, limit_facts: int = 3,
                            limit_profile: int = 4, limit_diary: int = 2,
                            now: float | None = None) -> str:
        """高相关事实 + 未过期近况 + 最近 1~2 条心事，拼成 ≤~400 字中文段落。

        空库返回空串；任何奇怪输入（None/超长/含 % 和 _）都不抛异常。
        """
        sections: list[str] = []
        text = user_text if isinstance(user_text, str) else ""
        try:
            facts = recall_context(self, text, max_items=_limit(limit_facts, 3, 10))
            fact_lines = [str(f.get("content", "")).strip() for f in facts]
            fact_lines = [f for f in fact_lines if f]
            if fact_lines:
                sections.append("【关于他】" + "；".join(fact_lines))
        except Exception:  # noqa: BLE001 - 召回异常不能打断对话
            pass
        try:
            profile = self.list_profile(include_expired=False,
                                        limit=_limit(limit_profile, 4, 10), now=now)
            prof_lines = [f"{p['key']}：{p['value']}" for p in profile]
            if prof_lines:
                sections.append("【近况】" + "；".join(prof_lines))
        except Exception:  # noqa: BLE001
            pass
        try:
            diary = self.recent_diary(_limit(limit_diary, 2, 3))
            diary_lines = [str(d.get("content", "")).strip() for d in diary]
            diary_lines = [d for d in diary_lines if d]
            if diary_lines:
                sections.append("【她最近的心事】" + "；".join(diary_lines))
        except Exception:  # noqa: BLE001
            pass
        if not sections:
            return ""
        return _fit_budget("\n".join(sections), SOUL_CONTEXT_MAX_CHARS)

    # ---------- 相处学习：策略奖励流水 + 偏好统计 ----------

    def record_rl(self, state_key: str, strategy_key: str, reward: float, *,
                  source: str = "", detail: str = "") -> dict:
        """结算一条「情境-策略」奖励：流水落 rl_events，偏好落 rl_policy_stats。

        运行均值增量更新（n += 1; mean += (r - mean) / n），奖励夹紧 [-1, 1]。
        被锁死的策略只记流水、不改偏好——「锁死」= 面板上看到的分值不再被新样本拖走。
        非法键/非数值一律返回 {}，绝不把异常抛进对话线程。
        """
        state, strategy = _rl_key(state_key), _rl_key(strategy_key)
        if not state or not strategy:
            return {}
        try:
            r = float(reward)
        except (TypeError, ValueError):
            return {}
        if r != r or r in (float("inf"), float("-inf")):
            return {}
        r = max(RL_REWARD_MIN, min(RL_REWARD_MAX, r))
        now = time.time()
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO rl_events(state_key,strategy_key,reward,source,detail,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (state, strategy, r, str(source or "")[:40], str(detail or "")[:240], now))
            row = self._db.execute(
                "SELECT n,mean,locked FROM rl_policy_stats"
                " WHERE state_key=? AND strategy_key=?", (state, strategy)).fetchone()
            locked = bool(row[2]) if row else False
            if row is None:
                n, mean = 1, r
                self._db.execute(
                    "INSERT INTO rl_policy_stats(state_key,strategy_key,n,mean,locked,updated_at)"
                    " VALUES(?,?,?,?,0,?)", (state, strategy, n, mean, now))
            elif locked:
                n, mean = int(row[0]), float(row[1])
            else:
                n = int(row[0]) + 1
                mean = float(row[1]) + (r - float(row[1])) / n
                self._db.execute(
                    "UPDATE rl_policy_stats SET n=?,mean=?,updated_at=?"
                    " WHERE state_key=? AND strategy_key=?",
                    (n, mean, now, state, strategy))
            # 流水定期裁尾：每 200 条做一次，避免每次写都扫表。
            if int(cur.lastrowid) % 200 == 0:
                self._db.execute(
                    "DELETE FROM rl_events WHERE id <= (SELECT max(id) FROM rl_events) - ?",
                    (RL_EVENT_KEEP,))
            self._db.commit()
        return {"state": state, "strategy": strategy, "reward": r,
                "n": n, "mean": mean, "locked": locked}

    def rl_stats(self, *, state_key: str | None = None, limit: int = 200) -> list[dict]:
        """偏好榜单：按情境分组、组内均值降序（只读，面板/提示词用）。"""
        limit = _limit(limit, 200, 2000)
        sql = "SELECT state_key,strategy_key,n,mean,locked,updated_at FROM rl_policy_stats"
        args: list = []
        key = _rl_key(state_key)
        if key:
            sql += " WHERE state_key=?"
            args.append(key)
        sql += " ORDER BY state_key, mean DESC, n DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [{"state": r[0], "strategy": r[1], "n": int(r[2]), "mean": float(r[3]),
                 "locked": bool(r[4]), "updated_at": r[5]} for r in rows]

    def rl_events(self, limit: int = 50, *, state_key: str | None = None) -> list[dict]:
        """最近打分流水，新→旧；面板核对 Reward 规则用。"""
        limit = _limit(limit, 50, 500)
        sql = ("SELECT id,state_key,strategy_key,reward,source,detail,created_at"
               " FROM rl_events")
        args: list = []
        key = _rl_key(state_key)
        if key:
            sql += " WHERE state_key=?"
            args.append(key)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [{"id": r[0], "state": r[1], "strategy": r[2], "reward": float(r[3]),
                 "source": r[4], "detail": r[5], "created_at": r[6]} for r in rows]

    def set_rl_locked(self, state_key: str, strategy_key: str, locked: bool) -> bool:
        """锁死/解锁一条偏好。不存在的组合补一条 n=0 的空行，锁本身即生效。"""
        state, strategy = _rl_key(state_key), _rl_key(strategy_key)
        if not state or not strategy:
            return False
        val, now = (1 if locked else 0), time.time()
        with self._lock:
            row = self._db.execute(
                "SELECT n FROM rl_policy_stats WHERE state_key=? AND strategy_key=?",
                (state, strategy)).fetchone()
            if row is None:
                self._db.execute(
                    "INSERT INTO rl_policy_stats(state_key,strategy_key,n,mean,locked,updated_at)"
                    " VALUES(?,?,0,0.0,?,?)", (state, strategy, val, now))
            else:
                self._db.execute(
                    "UPDATE rl_policy_stats SET locked=?,updated_at=?"
                    " WHERE state_key=? AND strategy_key=?",
                    (val, now, state, strategy))
            self._db.commit()
        return True

    def reset_rl_stat(self, state_key: str, strategy_key: str) -> bool:
        """清掉一条偏好（流水保留，仍可回溯历史）；真删到返回 True。"""
        state, strategy = _rl_key(state_key), _rl_key(strategy_key)
        if not state or not strategy:
            return False
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM rl_policy_stats WHERE state_key=? AND strategy_key=?",
                (state, strategy))
            self._db.commit()
            return cur.rowcount > 0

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


def _rl_key(value) -> str:
    """情境/策略键归一：非字符串返回空串，去空白并截断（防脏输入撑爆索引）。"""
    if not isinstance(value, str):
        return ""
    return value.strip()[:RL_KEY_MAX_CHARS]


# ---------------------------------------------------------------------------
# 灵魂进化（SDD 2026-08 模块 1）画像/心事的内部小工具
# ---------------------------------------------------------------------------

def _safe_float(v, default: float = 0.0) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f or f in (float("inf"), float("-inf")):
        return default
    return f


def _limit(v, default: int, cap: int) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(1, min(n, cap))


def _profile_row(row) -> dict:
    return {"key": row[0], "value": row[1], "category": row[2],
            "confidence": row[3], "updated_at": row[4], "ttl_days": row[5]}


def _profile_expired(row, now: float) -> bool:
    """ttl_days 为 NULL = 永不过期；否则 updated_at + ttl*86400 < now 即过期。"""
    ttl = row[5]
    if ttl is None:
        return False
    ttl = _safe_float(ttl, 0.0)
    updated = _safe_float(row[4], 0.0)
    return updated + ttl * 86400.0 < float(now)


def _profile_weight(item: dict, now: float) -> float:
    """confidence × 时间衰减；已过期条目权重归 0（排序垫底但可列出）。"""
    if item.get("expired"):
        return 0.0
    conf = _safe_float(item.get("confidence"), 1.0)
    age_days = max(0.0, (float(now) - _safe_float(item.get("updated_at"), 0.0)) / 86400.0)
    return conf * 0.5 ** (age_days / PROFILE_HALF_LIFE_DAYS)


def _fit_budget(text: str, budget: int) -> str:
    """超预算就按行/分号逐段丢尾，避免半句截断崩结构。"""
    if len(text) <= budget:
        return text
    for sep in ("\n", "；"):
        parts = text.split(sep)
        while len(parts) > 1 and len(sep.join(parts)) > budget:
            parts.pop()
        text = sep.join(parts)
        if len(text) <= budget:
            return text
    return text[:max(1, budget - 1)] + "…"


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
