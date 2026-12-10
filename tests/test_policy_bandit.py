# -*- coding: utf-8 -*-
"""策略层 Bandit（灵魂 RL）纯函数单测：臂表、ε-greedy、层级回退、动作收放。

不建库、不起服务：直接喂 ``rl_policy_stats`` 形状的假 rows。
运行：python -m pytest tests/test_policy_bandit.py -q
"""

from __future__ import annotations

import os
import random
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

bandit = pytest.importorskip("policy_bandit")


def row(state, strategy, n, mean, locked=False):
    return {'state': state, 'strategy': strategy, 'n': n, 'mean': mean, 'locked': locked}


def test_arm_registry_is_small_and_complete():
    assert len(bandit.ARMS) == 6
    assert set(bandit.ARMS) == set(bandit.ARM_KEYS)
    for key, spec in bandit.ARMS.items():
        assert spec.key == key
        assert spec.label and spec.prompt
        assert spec.activity in ('none', 'small', 'big')


def test_strategy_key_round_trip():
    for key in bandit.ARM_KEYS:
        assert bandit.key_of(bandit.strategy_of(key)) == key
    assert bandit.key_of('sad+nod+reply') is None
    assert bandit.key_of('arm:unknown') is None
    assert bandit.key_of(None) is None


def test_cold_start_is_uniform_and_marked():
    choice = bandit.choose('深夜/闲聊', [], rng=random.Random(1), explore_rate=0.0)
    assert choice.key in bandit.ARMS
    assert choice.cold is True and choice.explored is True
    assert choice.mean is None


def test_greedy_exploits_best_known_arm():
    rows = [row('深夜/闲聊', 'arm:soothe', 5, 0.9),
            row('深夜/闲聊', 'arm:playful', 4, 0.1)]
    choice = bandit.choose('深夜/闲聊', rows, rng=random.Random(0), explore_rate=0.0)
    assert choice.key == 'soothe'
    assert choice.explored is False and choice.cold is False
    assert choice.n == 5 and choice.mean == pytest.approx(0.9)


def test_falls_back_to_cross_state_mean_when_local_is_sparse():
    rows = [row('白天/被夸', 'arm:clingy', 6, 0.8),
            row('深夜/闲聊', 'arm:clingy', 1, -1.0)]   # 本情境只有 1 个样本：不算数
    choice = bandit.choose('深夜/闲聊', rows, rng=random.Random(0), explore_rate=0.0)
    assert choice.key == 'clingy'
    assert choice.mean == pytest.approx(0.8)


def test_local_mean_beats_global_fallback():
    rows = [row('深夜/闲聊', 'arm:quiet', 3, 0.75),
            row('白天/闲聊', 'arm:invite', 20, 0.95)]
    choice = bandit.choose('深夜/闲聊', rows, rng=random.Random(0), explore_rate=0.0)
    assert choice.key == 'quiet'


def test_exploration_can_pick_non_greedy_arm():
    rows = [row('深夜/闲聊', 'arm:quiet', 5, 0.9)]
    picks = {bandit.choose('深夜/闲聊', rows, rng=random.Random(seed),
                           explore_rate=1.0).key for seed in range(30)}
    assert len(picks) > 1, f'探索率 1.0 仍然只选同一个臂：{picks}'
    assert picks <= set(bandit.ARMS)


def test_locked_arms_stay_out_of_exploration():
    rows = [row('深夜/闲聊', f'arm:{k}', 5, 0.5, locked=True)
            for k in bandit.ARM_KEYS if k != 'quiet']
    choice = bandit.choose('深夜/闲聊', rows, rng=random.Random(3), explore_rate=1.0)
    assert choice.key == 'quiet'


def test_force_returns_requested_arm():
    choice = bandit.choose('深夜/闲聊', [], force='brief')
    assert choice.key == 'brief' and choice.explored is False


def test_adjust_action_respects_activity():
    assert bandit.adjust_action('quiet', 'greet') is None
    assert bandit.adjust_action('brief', 'dance') is None
    # 不凭空补动作：模型没给就保持安静，避免每句话乱动/动作失败顶掉回复。
    assert bandit.adjust_action('invite', None) is None
    assert bandit.adjust_action('playful', 'dance') == 'tilt'
    assert bandit.adjust_action('soothe', 'nod') == 'nod'
    assert bandit.adjust_action('playful', 'dance', explicit=True) == 'dance'
    assert bandit.adjust_action('unknown', 'nod') == 'nod'
