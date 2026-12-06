"""P6 人格四层地基：N52 阶段锚点与迟滞、N55 身体快照、提示词注入等价性。

契约见 docs/superpowers/specs/2026-12-06-sdd-04-persona-action.md §1/§2（30/70 锚点为
顾问裁决数值，禁止反推）。运行：python -m pytest tests/test_p6_persona.py -q
"""

from __future__ import annotations

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

ai_brain = pytest.importorskip("ai_brain")
memory_store = pytest.importorskip("memory_store")


# ---------------- N52 阶段划分 ----------------

@pytest.mark.parametrize("value,want", [
    (0.0, "陌生"), (29.9, "陌生"), (30.0, "熟悉"),
    (69.9, "熟悉"), (70.0, "亲密"), (100.0, "亲密"),
])
def test_stage_boundary_six_points(value, want):
    """N54 要求的阶段边界六点用例（29.9/30/69.9/70/0/100）。"""
    assert ai_brain.affinity_stage(value) == want


def test_default_affinity_falls_into_first_stage():
    """初值语义写死：默认 20.0 必须落「陌生」，不得判为未知阶段。"""
    assert memory_store.AFFINITY_DEFAULT == pytest.approx(20.0)
    assert ai_brain.affinity_stage(memory_store.AFFINITY_DEFAULT) == "陌生"


# ---------------- N52 迟滞防 flap ----------------

def test_upgrade_is_immediate():
    assert ai_brain.resolve_stage("陌生", 30.0) == ("熟悉", 0)


def test_upgrade_only_one_stage_per_turn():
    """N52 禁止同一轮内风格突变：陌生→75 一轮只升到熟悉，下一轮才入亲密。"""
    stage, _ = ai_brain.resolve_stage("陌生", 75.0)
    assert stage == "熟悉", "一轮不得跨两级"
    stage2, _ = ai_brain.resolve_stage(stage, 75.0)
    assert stage2 == "亲密", "下一轮才升到亲密"
    assert ai_brain.resolve_stage(None, 75.0) == ("亲密", 0), "无历史阶段时按瞬时判定"


def test_demote_needs_three_consecutive_low_turns():
    stage, streak = ai_brain.resolve_stage("熟悉", 20.0, 0)
    assert (stage, streak) == ("熟悉", 1), "第 1 轮不得降级"
    stage, streak = ai_brain.resolve_stage("熟悉", 20.0, streak)
    assert (stage, streak) == ("熟悉", 2), "第 2 轮不得降级"
    stage, streak = ai_brain.resolve_stage("熟悉", 20.0, streak)
    assert (stage, streak) == ("陌生", 0), "第 3 轮才降级并清计数"


def test_demote_blocked_until_below_five_point_margin():
    """熟悉下沿 30，需跌到 25 以下才计数；停在 25 不计数且清计数。"""
    assert ai_brain.resolve_stage("熟悉", 25.0, 1) == ("熟悉", 0)
    assert ai_brain.resolve_stage("熟悉", 24.9, 0) == ("熟悉", 1)


def test_demote_only_one_stage_per_turn():
    """亲密 → 0 分也只降一级到熟悉，不允许一轮跳两级。"""
    stage, _ = ai_brain.resolve_stage("亲密", 0.0, ai_brain.STAGE_DEMOTE_TURNS - 1)
    assert stage == "熟悉"


def test_unknown_prev_stage_starts_from_instant_judgement():
    assert ai_brain.resolve_stage(None, 75.0) == ("亲密", 0)
    assert ai_brain.resolve_stage("没这个阶段", 10.0) == ("陌生", 0)


# ---------------- N55 身体状态快照 ----------------

def test_period_now_four_bands(monkeypatch):
    """N55 时段四档：清晨/白天/傍晚/深夜；深夜沿用 night_now 单一来源。"""
    app_mod = pytest.importorskip("app")
    from time import struct_time

    def mk(hour):
        return struct_time((2026, 12, 7, hour, 0, 0, 0, 341, 0))

    monkeypatch.setattr(app_mod, "night_now", lambda ts=None: False)
    assert app_mod.period_now(mk(6)) == "清晨"
    assert app_mod.period_now(mk(12)) == "白天"
    assert app_mod.period_now(mk(19)) == "傍晚"
    monkeypatch.setattr(app_mod, "night_now", lambda ts=None: True)
    assert app_mod.period_now(mk(2)) == "深夜"


def test_body_line_renders_period_without_noise():
    """清晨/傍晚/深夜上句；白天是常态，不主动噪点（整行缺省）。"""
    assert "深夜" in ai_brain._body_line({"period": "深夜"})
    assert "清晨" in ai_brain._body_line({"period": "清晨"})
    assert "傍晚" in ai_brain._body_line({"period": "傍晚"})
    assert ai_brain._body_line({"period": "白天"}) == ""


def test_body_snapshot_never_invents_fields():
    assert "我的此刻状态" not in ai_brain.persona_block()
    assert "我的此刻状态" not in ai_brain.persona_block(body={})
    assert "我的此刻状态" not in ai_brain.persona_block(body={"unknown_key": 1})


def test_body_snapshot_reports_only_given_fields():
    line = ai_brain._body_line({"battery": 15})
    assert "电量只剩 15%" in line
    assert "深夜" not in line and "摸过" not in line and "正在充电" not in line


def test_body_snapshot_full_line():
    block = ai_brain.persona_block(body={
        "battery": 80, "charging": True, "night": True, "petted_s": 10,
        "shaken_s": 20, "yaw": 30.0, "pitch": 60.0, "emotion": "happy"})
    for frag in ("电量 80%", "正在充电", "深夜", "刚刚被摸过头", "刚刚被晃过",
                 "偏左", "仰头", "happy"):
        assert frag in block, f"缺片段 {frag}：{block}"


def test_body_snapshot_reads_charging_from_state():
    """N55 充电态接线：真从 device state 帧读 charging，而非测试直插 body。"""
    app_mod = pytest.importorskip("app")
    from types import SimpleNamespace
    hub = SimpleNamespace(last_state={"battery": 42, "charging": True},
                          last_touch_at=0.0, last_imu_at=0.0)
    snap = app_mod._body_snapshot(hub)
    assert snap.get("charging") is True
    assert snap.get("period") in ("清晨", "白天", "傍晚", "深夜")
    assert "正在充电" in ai_brain.persona_block(body=snap)
    # 设备没上报 charging 时不凭空造字段
    hub2 = SimpleNamespace(last_state={"battery": 42}, last_touch_at=0.0, last_imu_at=0.0)
    assert "charging" not in app_mod._body_snapshot(hub2)


def test_body_snapshot_decay_window():
    """N55 三档：≤30s 刚刚 / 30–300s 刚才 / >300s 不提。"""
    assert "刚刚被摸过头" in ai_brain.persona_block(body={"petted_s": 30})
    mid = ai_brain.persona_block(body={"petted_s": 120})
    assert "刚才被摸过头" in mid and "刚刚" not in mid
    assert "摸过" not in ai_brain.persona_block(body={"petted_s": 301})


# ---------------- 提示词注入 ----------------

def test_persona_block_stage_line():
    line = ai_brain.persona_block(affinity=70.0)
    assert "当前关系阶段【亲密】" in line and "70/100" in line
    assert "当前关系阶段" not in ai_brain.persona_block()


def test_persona_block_accepts_resolved_stage():
    """迟滞算好的阶段可直接覆盖瞬时判定（本轮不突变风格）。"""
    line = ai_brain.persona_block(affinity=10.0, stage="熟悉")
    assert "当前关系阶段【熟悉】" in line and "10/100" in line


def test_vision_reply_injects_persona_and_keeps_default_body(monkeypatch):
    """N56：视觉回合同样聚合人格/身体块；不传参时提示词逐字节不变。

    顺带证明 llm_generate 注入点在视觉路径真的生效（旧实现 `gen is llm_generate`
    在 monkeypatch 后恒为真，else 分支不可达）。"""
    seen = []

    def fake_gen(prompt):
        seen.append(prompt)
        return '{"text":"看到了","emotion":"happy","action":null}'

    monkeypatch.setattr(ai_brain, "llm_generate", fake_gen)
    img = b"\xff\xd8\xff\xd9"
    asyncio.run(ai_brain.vision_reply("看到啥", image_jpeg=img))
    plain = seen[-1]
    asyncio.run(ai_brain.vision_reply("看到啥", image_jpeg=img, affinity=70.0, body={"battery": 15}))
    enriched = seen[-1]
    assert "当前关系阶段" not in plain and "我的此刻状态" not in plain
    assert "当前关系阶段【亲密】" in enriched and "电量只剩 15%" in enriched
    assert enriched.endswith(plain), "人格块只前置，观察任务段逐字节不变"
    assert len(seen) == 2, "注入点必须真的被调用两次"


def test_reply_prompt_unchanged_without_persona_args(monkeypatch):
    """不传新参数时提示词逐字节不变；传了才前置人格块。"""
    seen = []

    async def fake_gen(prompt):
        seen.append(prompt)
        return '{"text":"嗯。","emotion":"neutral","action":null}'

    monkeypatch.setattr(ai_brain, "llm_generate", fake_gen)
    asyncio.run(ai_brain.reply("你好"))
    plain = seen[-1]
    asyncio.run(ai_brain.reply("你好", affinity=70.0, body={"battery": 15}))
    enriched = seen[-1]
    assert "当前关系阶段" not in plain and "我的此刻状态" not in plain
    assert enriched.startswith(ai_brain._SERVICE_TONE_BAN)
    assert "当前关系阶段【亲密】" in enriched and "电量只剩 15%" in enriched
    assert enriched.endswith(plain), "人格块只能前置，不得改动原 prompt 本体"
