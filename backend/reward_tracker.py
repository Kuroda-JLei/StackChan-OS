# -*- coding: utf-8 -*-
"""reward_tracker — 相处学习：把「她刚采用的策略」和「你接下来 30 秒的真实反应」对上账。

刻意不是强化学习框架：只做规则奖励 + 运行均值，不训练、不引入依赖。
- 可解释：每条分值的来源写进 ``rl_events.source``，面板能逐条核对；
- 可回滚：面板上单条清零 / 锁死，学歪一行不用删库；
- 无副作用：没有 store（测试里常见的裸 ChatSession）时全程静默，不落库。

归因窗口 30s：``begin()`` 之后 30 秒内的摸头/接着聊/打断/关语音/吐槽，都算这一句的
真实反馈；窗口结束结算成一条 ``(state, strategy, reward)``。

单线程假设：所有入口（ChatSession.run / Hub.on_device_msg / 后台 reward_loop）都在
同一个 asyncio 事件循环上，因此 ``_pending`` 不需要加锁；store 自带 RLock。
"""
from __future__ import annotations

import logging
import re
import time

log = logging.getLogger('stackchan.reward')

# ---- 归因窗口与奖励表（写死常量，便于单测与后续调参）----
OUTCOME_WINDOW_S = 30.0     # 她说完 30s 内的动作算作对这句话的反应
CONTINUE_WINDOW_S = 10.0    # 10s 内接着聊 = 还想听，而不是客套完就走
REWARD_TOUCH = 0.8          # 摸头：最强的正向信号
REWARD_CONTINUE = 0.5       # 立刻又说话了
REWARD_BARGE_IN = -0.6      # 打断播报：说太长了 / 不想听
REWARD_MUTE = -0.8          # 关掉语音：这次播报是负担
REWARD_COMPLAIN = -0.5      # 下一句在吐槽：不是冲她，但说明时机不对
MAX_PENDING = 8             # 极端并发下最多挂 8 条未结算

# 沉默不是负反馈：默认 0 分。罚沉默会把人格训成话痨，与「少噪点」相反。

# ---- 情境识别（只做便宜的规则切分，错了也只是样本噪声）----
_COMPLAIN = re.compile(r'烦|累死|累坏|好累|难受|生气|气死|讨厌|无语|崩溃|破防|加班|被骂|难过|委屈')
_PRAISE = re.compile(r'可爱|厉害|真棒|棒|喜欢你|真乖|好乖|聪明|好看|萌|贴心')
_TEASE = re.compile(r'傻|笨蛋|蠢|坏蛋|吃醋|嫉妒|不理你|嫌弃')
_HAPPY = re.compile(r'开心|高兴|太好了|爽|成功|过了|中了|升职|放假|哈哈')
_BYE = re.compile(r'晚安|睡了|先这样|再见|拜拜|下线|去忙|不聊了')

# 策略键里的机器词 -> 提示词里更自然的中文（只映射情绪与模式，动作名保留原样）
_PART_ZH = {
    'neutral': '平静', 'happy': '开心', 'shy': '害羞', 'sad': '难过',
    'angry': '生气', 'proud': '得意', 'love': '星星眼', 'surprised': '惊讶',
    'sleepy': '困倦', 'dizzy': '晕乎', 'curious': '好奇', 'focused': '专注',
    'thinking': '思考', 'reply': '正常回应', 'proactive': '主动开口',
    'silent': '安静陪着', 'none': '不动',
}


def scene_of(text) -> str:
    """把用户这句话粗分成 6 类场景；无法判断回落「闲聊」。"""
    t = text if isinstance(text, str) else ''
    if _COMPLAIN.search(t):
        return '情绪低落'
    if _PRAISE.search(t):
        return '被夸'
    if _TEASE.search(t):
        return '挑逗'
    if _HAPPY.search(t):
        return '开心分享'
    if _BYE.search(t):
        return '道别'
    return '闲聊'


def make_state(period, text, *, petted_s=None) -> str:
    """情境键：物理上下文优先（刚被摸头），否则「时段/场景」。"""
    scene = scene_of(text)
    try:
        petted = float(petted_s) if petted_s is not None else None
    except (TypeError, ValueError):
        petted = None
    if petted is not None and 0 <= petted <= 30:
        return f'刚摸头/{scene}'
    p = period if isinstance(period, str) and period.strip() else '白天'
    return f'{p.strip()}/{scene}'


def readable_strategy(key: str) -> str:
    """`shy+curious_tilt+reply` -> `害羞+curious_tilt+正常回应`（提示词/面板都用它）。"""
    if not isinstance(key, str) or not key:
        return ''
    if key.startswith('arm:'):
        try:
            import policy_bandit
            spec = policy_bandit.arm(key[4:])
            if spec is not None:
                return spec.label
        except Exception:  # noqa: BLE001 - 映射失败就显示原键
            pass
    return '+'.join(_PART_ZH.get(part, part) for part in key.split('+') if part)


class PendingTurn:
    """一句回复的待结算上下文。"""

    __slots__ = ('state', 'strategy', 'message_id', 'at', 'signals', 'settled', 'explored')

    def __init__(self, state: str, strategy: str, message_id: str, at: float,
                 explored: bool = False):
        self.state = state
        self.strategy = strategy
        self.message_id = message_id
        self.at = at
        self.explored = bool(explored)
        self.signals: list[tuple[str, float]] = []
        self.settled = False

    def total(self) -> float:
        return sum(r for _s, r in self.signals)


class RewardTracker:
    def __init__(self, *, store=None, clock=time.monotonic,
                 window_s: float = OUTCOME_WINDOW_S, continue_s: float = CONTINUE_WINDOW_S,
                 autobind: bool = True):
        self._store = store
        self._autobind = bool(autobind)
        self._clock = clock
        self._window = float(window_s)
        self._continue = float(continue_s)
        self._pending: list[PendingTurn] = []

    # ---------- 开一条待结算 ----------

    def begin(self, state: str, strategy: str, *, message_id: str = '',
              now: float | None = None, explored: bool = False) -> PendingTurn | None:
        """登记「她刚用了这个策略」；窗口内没有 store 也能工作（只不落库）。"""
        if not isinstance(state, str) or not state.strip():
            return None
        if not isinstance(strategy, str) or not strategy.strip():
            return None
        at = self._clock() if now is None else float(now)
        self.settle_due(at)                      # 顺手把过窗的结掉，防止积压
        turn = PendingTurn(state.strip(), strategy.strip(), str(message_id or ''), at,
                           explored=explored)
        self._pending.append(turn)
        while len(self._pending) > MAX_PENDING:
            self._settle(self._pending.pop(0))
        return turn

    # ---------- 真实反应打点 ----------

    def _apply(self, source: str, reward: float, now: float, *, within: float) -> bool:
        """只记在「最近一条未结算且还在窗口内」的回合上——反应属于她最后说的那句。"""
        for turn in reversed(self._pending):
            if turn.settled:
                continue
            if now - turn.at > within:
                return False
            if any(s == source for s, _r in turn.signals):
                return False       # 一次抚摸会来好几帧 Press/Swipe：同一信号只记一次
            turn.signals.append((source, reward))
            return True
        return False

    def on_touch(self, *, now: float | None = None) -> bool:
        return self._apply('touch', REWARD_TOUCH, self._now(now), within=self._window)

    def on_barge_in(self, *, now: float | None = None) -> bool:
        return self._apply('barge_in', REWARD_BARGE_IN, self._now(now), within=self._window)

    def on_mute(self, *, now: float | None = None) -> bool:
        return self._apply('mute', REWARD_MUTE, self._now(now), within=self._window)

    def on_chat(self, text: str = '', *, now: float | None = None) -> bool:
        """用户又说话了：10s 内 = 还想聊；内容在吐槽 = 上一句时机不对。"""
        at = self._now(now)
        hit = self._apply('continue', REWARD_CONTINUE, at, within=self._continue)
        if isinstance(text, str) and _COMPLAIN.search(text):
            hit = self._apply('complain', REWARD_COMPLAIN, at, within=self._window) or hit
        return hit

    def _now(self, now):
        return self._clock() if now is None else float(now)

    # ---------- 结算 ----------

    def settle_due(self, now: float | None = None) -> int:
        """结算所有已过窗的回合，返回条数。幂等：结算过的立即出队。"""
        at = self._now(now)
        due = [t for t in self._pending if not t.settled and at - t.at >= self._window]
        for turn in due:
            self._publish(turn)
        self._pending = [t for t in self._pending if not t.settled]
        return len(due)

    def settle_all(self) -> int:
        """退出/测试用：不等窗口，立刻把在挂的回合全部结算。"""
        n = 0
        for turn in list(self._pending):
            if not turn.settled:
                self._publish(turn)
                n += 1
        self._pending = [t for t in self._pending if not t.settled]
        return n

    def _settle(self, turn: PendingTurn) -> None:
        if not turn.settled:
            self._publish(turn)

    def _publish(self, turn: PendingTurn) -> None:
        turn.settled = True
        reward = max(-1.0, min(1.0, turn.total()))
        source = '+'.join(s for s, _r in turn.signals) or 'none'
        if turn.explored:
            source += '+explore'      # 面板据此区分「学到的」与「这次是试的」
        detail = ';'.join(f'{s}:{r:+.1f}' for s, r in turn.signals) or '窗口内无反应'
        store = self._db()
        if store is None:
            return
        try:
            store.record_rl(turn.state, turn.strategy, reward,
                            source=source, detail=detail)
        except Exception as exc:  # noqa: BLE001 - 学习是加分项，绝不回灌对话
            log.warning('奖励落库失败: %r', exc)

    def _db(self):
        if self._store is not None:
            return self._store
        if not self._autobind:          # 单测显式关闭：绝不误触进程级记忆库
            return None
        try:
            from chat_service import get_store
            self._store = get_store()
        except Exception as exc:  # noqa: BLE001
            log.warning('奖励统计拿不到记忆库: %r', exc)
            return None
        return self._store

    # ---------- 给提示词/面板用 ----------

    def policy_hint(self, state: str, *, top: int = 3, min_n: int = 2,
                    max_chars: int = 120) -> str:
        """当前情境下「最近学到的相处手感」，≤120 字；样本不足返回空串。"""
        store = self._db()
        if store is None or not isinstance(state, str) or not state.strip():
            return ''
        try:
            rows = [r for r in store.rl_stats(state_key=state, limit=12)
                    if r['n'] >= min_n and r['n'] > 0]
        except Exception as exc:  # noqa: BLE001
            log.warning('偏好读取失败: %r', exc)
            return ''
        rows.sort(key=lambda r: (-r['mean'], -r['n']))
        picks = [r for r in rows[:max(1, int(top))] if r['mean'] > 0]
        if not picks:
            return ''
        bits = '；'.join(f'{readable_strategy(r["strategy"])} {r["mean"]:+.2f}（{r["n"]}次）'
                        for r in picks)
        text = f'【相处手感】{state}：{bits}。只作参考，别机械套用。'
        if len(text) > max_chars:
            text = text[:max_chars - 1] + '…'
        return text

    def state_hint(self, *, min_n: int = 3, max_chars: int = 110) -> str:
        """跨情境的「相处法则」模板（后台反思用）：整体最好用/最不该用的各一条。"""
        store = self._db()
        if store is None:
            return ''
        try:
            rows = [r for r in store.rl_stats(limit=200) if r['n'] >= min_n]
        except Exception as exc:  # noqa: BLE001
            log.warning('法则读取失败: %r', exc)
            return ''
        if not rows:
            return ''
        best = max(rows, key=lambda r: (r['mean'], r['n']))
        worst = min(rows, key=lambda r: (r['mean'], -r['n']))
        parts = [f'{best["state"]}时「{readable_strategy(best["strategy"])}」最受用'
                 f'（{best["mean"]:+.2f}）']
        if worst is not best and worst['mean'] < 0:
            parts.append(f'「{worst["state"]}」下别再用'
                         f'「{readable_strategy(worst["strategy"])}」'
                         f'（{worst["mean"]:+.2f}）')
        text = '；'.join(parts) + '。'
        return text[:max_chars - 1] + '…' if len(text) > max_chars else text

    def snapshot(self) -> dict:
        return {'pending': len([t for t in self._pending if not t.settled]),
                'window_s': self._window}


_default: RewardTracker | None = None


def get_reward() -> RewardTracker:
    """进程级追踪器（与 get_store / get_mood 同口径）：聊天、语音打断、设备事件共用一份。"""
    global _default
    if _default is None:
        _default = RewardTracker()
    return _default
