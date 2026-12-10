# -*- coding: utf-8 -*-
"""policy_bandit — 策略层强化学习：在「怎么陪」上试错，而不是训练模型权重。

为什么不是 PPO/GRPO：个人桌宠每天几十句，样本量差三到四个数量级；权重级微调
还会把语言能力训崩，出问题也无法定位。这里做的是 Contextual Bandit（上下文
多臂老虎机）：大模型只管表达，具体用哪种「风格 + 活跃度」由本模块按历史得分挑。

数据复用现有 ``rl_policy_stats``（state, strategy, n, mean, locked），不新建表：
- 臂的 strategy 键统一为 ``arm:<key>``，与情绪+动作的旧键并存，互不覆盖；
- ``mean`` 直接作为 Q 值；``n`` 是样本数；``locked`` 只冻结分值，不强制选择。

两个防「学歪」的结构约束：
1. **层级回退**：当前情境样本不足时，先回退到跨情境的同臂均值，再回退到
   均匀随机——避免 30 个情境 × 6 个臂的稀疏网格把选择变成噪声。
2. **探索上限**：ε-greedy（默认 0.12），锁死的臂不参与随机探索；探索事件在
   流水里标记 ``explore``，面板上一眼能看出「这次是新尝试」。

本模块是纯函数 + 只读查表：不写库、不发帧、不碰设备，单测可直接喂假 rows。
"""
from __future__ import annotations

import random
from dataclasses import dataclass

ARM_PREFIX = 'arm:'
DEFAULT_EXPLORE_RATE = 0.12
COLD_START_N = 2          # 少于 2 个样本视为「还没数」，不参与利用


@dataclass(frozen=True)
class Arm:
    key: str
    label: str
    prompt: str
    activity: str        # none / small / big


# 六个互斥臂：风格与幅度绑在一起，避免「贴贴 + 不动」这种自相矛盾的组合。
# 先做少量臂而不是笛卡尔积——臂越多，每个臂分到的样本越少，学得越慢。
ARMS: dict[str, Arm] = {
    'playful': Arm(
        'playful', '俏皮吐槽·小幅',
        '这轮用损友劲：短句、带点俏皮吐槽或反问，别训人；动作幅度小。',
        'small'),
    'soothe': Arm(
        'soothe', '温柔共情·轻歪',
        '这轮先接住情绪：心疼、站他这边，别说教；轻轻歪头陪着。',
        'small'),
    'brief': Arm(
        'brief', '简短干脆·不动',
        '这轮只说一句就够，别铺陈、别追问；身体保持安静。',
        'none'),
    'clingy': Arm(
        'clingy', '撒娇黏人·贴贴',
        '这轮黏一点：撒娇、要关注，带点嘴硬心软；用点头或轻晃贴贴。',
        'small'),
    'quiet': Arm(
        'quiet', '安静陪伴·不动',
        '这轮少说：一句轻声的陪伴就够，不主动开新话题；身体别动。',
        'none'),
    'invite': Arm(
        'invite', '主动找话题·热情',
        '这轮主动一点：顺着他的话追问细节或起个轻松话题；晃动幅度大些。',
        'big'),
}

ARM_KEYS = tuple(ARMS)


def arm(key: str) -> Arm | None:
    return ARMS.get(key)


def strategy_of(key: str) -> str:
    return ARM_PREFIX + key


def key_of(strategy: str) -> str | None:
    """``arm:soothe`` -> ``soothe``；不是臂键返回 None。"""
    if not isinstance(strategy, str) or not strategy.startswith(ARM_PREFIX):
        return None
    key = strategy[len(ARM_PREFIX):]
    return key if key in ARMS else None


@dataclass(frozen=True)
class Choice:
    key: str
    explored: bool
    cold: bool
    mean: float | None
    n: int

    @property
    def label(self) -> str:
        return ARMS[self.key].label

    @property
    def prompt(self) -> str:
        return ARMS[self.key].prompt

    @property
    def strategy(self) -> str:
        return strategy_of(self.key)


def _arm_stats(rows) -> tuple[dict[str, tuple[int, float, bool]], dict[str, tuple[int, float]]]:
    """把 rl_stats 行拆成「本情境」与「跨情境聚合」两张臂表。"""
    local: dict[str, tuple[int, float, bool]] = {}
    total_n: dict[str, int] = {}
    total_sum: dict[str, float] = {}
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        key = key_of(row.get('strategy'))
        if key is None:
            continue
        try:
            n = max(0, int(row.get('n', 0)))
            mean = float(row.get('mean', 0.0))
        except (TypeError, ValueError):
            continue
        if row.get('state_key') == '__local__':
            local[key] = (n, mean, bool(row.get('locked')))
        total_n[key] = total_n.get(key, 0) + n
        total_sum[key] = total_sum.get(key, 0.0) + mean * n
    global_stats = {k: (total_n[k], total_sum[k] / total_n[k])
                    for k in total_n if total_n[k] > 0}
    return local, global_stats


def choose(state: str, rows, *, rng=None, explore_rate: float = DEFAULT_EXPLORE_RATE,
           force: str | None = None) -> Choice:
    """按 ε-greedy 选一个臂。

    :param state: 当前情境键（只用于筛选本情境的行；调用方已把 state 写进 rows）
    :param rows: ``MemoryStore.rl_stats()`` 的行；本模块不查库
    :param rng: ``random.Random`` 兼容对象（测试注入固定种子）
    :param explore_rate: 探索率，0 = 纯利用，1 = 纯随机
    :param force: 指定臂（调试/单测），仍返回 Choice
    """
    rng = rng or random
    rows = list(rows or ())
    local_rows = [dict(r, state_key='__local__') for r in rows
                  if isinstance(r, dict) and r.get('state') == state]
    other_rows = [r for r in rows if isinstance(r, dict) and r.get('state') != state]
    local, _ = _arm_stats(local_rows)
    # 跨情境回退：这个情境还没数时，先看她在别的情境里用这个臂的平均手感。
    # 回退刻意排除本情境——本情境哪怕只有 1 个样本也还没资格下判断。
    _, global_stats = _arm_stats(other_rows)

    # 两级可信度：本情境够数就先只信本情境；全都不够再退到跨情境均值。
    local_known = {k: (n, mean) for k, (n, mean, _lock) in local.items()
                   if n >= COLD_START_N}
    global_known = {k: v for k, v in global_stats.items() if v[0] >= COLD_START_N}
    known = local_known or global_known
    locked = {k for k, (_n, _m, lock) in local.items() if lock}
    cold = not known

    if force in ARMS:
        n, mean = known.get(force, (0, 0.0))
        return Choice(force, explored=False, cold=n == 0, mean=mean if n else None, n=n)

    if known:
        best = max(known, key=lambda k: (known[k][1], known[k][0]))
    else:
        best = None

    # 冷启动：所有臂都一样新，均匀抽（仍然标记 explored，面板显示“新尝试”）。
    if cold:
        key = rng.choice(ARM_KEYS)
        return Choice(key, explored=True, cold=True, mean=None, n=0)

    if rng.random() < max(0.0, min(1.0, float(explore_rate))):
        pool = [k for k in ARM_KEYS if k not in locked] or list(ARM_KEYS)
        key = rng.choice(pool)
        n, mean = known.get(key, (0, 0.0))
        return Choice(key, explored=True, cold=False, mean=mean if key in known else None,
                      n=n if key in known else 0)

    n, mean = known[best]
    return Choice(best, explored=False, cold=False, mean=mean, n=n)


def adjust_action(key: str, action: str | None, *, explicit: bool = False) -> str | None:
    """按臂的活跃度收放动作；用户明确点动作时一律不动（explicit=True）。

    只收放模型已经给出的动作，**绝不凭空补动作**：无动作的回合补一个轻动作，
    既会让每句话乱动，也会在设备没连上时把「动作失败」提示顶掉正常回复。
    """
    if explicit:
        return action
    spec = ARMS.get(key)
    if spec is None:
        return action
    if spec.activity == 'none':
        return None
    if spec.activity == 'big':
        return action or None
    # small：保留模型给的轻动作；给了大动作就换成轻的歪头。
    if action in (None, '', 'nod', 'tilt'):
        return action or None
    return 'tilt'
