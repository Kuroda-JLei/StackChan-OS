# -*- coding: utf-8 -*-
"""N68/N72 ai_brain 动作注册表驱动门禁（SDD-04 §5）。

覆盖：SYSTEM_PROMPT 的 action 可选行与 protocol/actions.v1.json 的
naming_map.ai_brain_actions 键集/顺序同步（改 JSON 不改代码即红）、全部键映射、
未知或非法 action 丢弃为 None、畸形/截断回复安全兜底、注册表缺失时回退内嵌副本
且结果一致。全程离线：HTTP/LLM 客户端一律 monkeypatch，不碰网络与硬件。
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

ai_brain = pytest.importorskip("ai_brain")

REGISTRY = ROOT / "protocol" / "actions.v1.json"
EMOTIONS = {"neutral", "happy", "surprised", "sad", "sleepy", "dizzy",
            "shy", "love", "angry", "curious", "proud", "focused"}


def _registry() -> dict:
    return json.loads(REGISTRY.read_text(encoding="utf-8"))


def _naming() -> dict:
    return _registry()["naming_map"]["ai_brain_actions"]


def _labels(data: dict) -> dict:
    return {a["name"]: a["label"] for a in data["actions"]}


def _prompt_action_line() -> str:
    """截出 SYSTEM_PROMPT 里 action 可选值那一句（含前缀说明，不含收尾）。"""
    start = ai_brain.SYSTEM_PROMPT.index("action 可选值（")
    end = ai_brain.SYSTEM_PROMPT.index(" 或 null。", start)
    return ai_brain.SYSTEM_PROMPT[start:end]


def _prompt_pairs() -> list[tuple[str, str]]:
    return re.findall(r"([a-z_]+)\(([^)]*)\)", _prompt_action_line())


def patch_llm(monkeypatch, fn) -> None:
    monkeypatch.setattr(ai_brain, "llm_generate", fn)


def _parse(action_value: object = ..., *, drop: bool = False) -> dict:
    obj = {"text": "好", "emotion": "happy"}
    if not drop:
        obj["action"] = action_value
    return ai_brain.parse_reply(json.dumps(obj, ensure_ascii=False))


async def _reply(monkeypatch, raw, text: str = "在吗") -> dict:
    patch_llm(monkeypatch, lambda _p: raw)
    return await asyncio.wait_for(ai_brain.reply(text), timeout=10)


# ---------- N68：prompt 动作行由注册表生成 ----------

def test_prompt_action_line_synced_with_registry():
    """键集与顺序必须与 naming_map.ai_brain_actions 一致（改 JSON 不改代码即红）。"""
    naming = _naming()
    pairs = _prompt_pairs()
    assert [k for k, _ in pairs] == list(naming), (
        "SYSTEM_PROMPT 动作行与注册表键集不同步；注册表改了必须同步生成逻辑/内嵌副本"
    )
    assert len(pairs) == len(naming)


def test_prompt_action_labels_come_from_registry():
    """label 取注册表 actions[].label；参数型目标写成「label:dir」。"""
    data = _registry()
    labels = _labels(data)
    hints = dict(_prompt_pairs())
    for key, target in data["naming_map"]["ai_brain_actions"].items():
        base, _, param = target.partition(":")
        expect = f"{labels[base]}:{param}" if param else labels[base]
        assert hints[key] == expect, f"{key} -> {target} 的 prompt 提示应为 {expect}"
    # 抽查中文可读性与注册表一致（不是手抄的旧文案）
    assert hints["nod"] == "点头"
    assert hints["shake"] == "摇头"
    assert hints["nap"] == "打盹" and hints["sing"] == "唱歌"
    assert hints["center"] == "看向:center"


def test_system_prompt_equals_generated_from_json():
    """模块加载时的 SYSTEM_PROMPT 必须等于用当前 JSON 现场生成的结果。"""
    assert ai_brain.SYSTEM_PROMPT == ai_brain._system_prompt(_registry())


def test_prompt_generation_tracks_registry_edits():
    """增删注册表条目 → prompt 行同步变化（证明是生成而非手抄）。"""
    data = json.loads(json.dumps(_registry()))
    data["naming_map"]["ai_brain_actions"]["wave"] = "nod"   # 合成键：真注册表里没有
    generated = ai_brain._action_options_line(data)
    assert "wave(点头)" in generated
    assert ai_brain._action_options_line(_registry()).count("(") == len(_naming())
    assert "wave(" not in ai_brain.SYSTEM_PROMPT

    trimmed = json.loads(json.dumps(_registry()))
    trimmed["naming_map"]["ai_brain_actions"].pop("sing")
    assert "sing(" not in ai_brain._action_options_line(trimmed)


# ---------- N72：键全映射 ----------

def test_all_keys_map_to_registry_targets():
    naming = _naming()
    assert set(naming) == {"nod", "shake", "left", "right", "up", "down",
                           "center", "greet", "dance", "think", "nap", "sing", "tilt",
                           "curious_tilt"}
    for key, target in naming.items():
        assert _parse(key)["action"] == target, f"{key} 应映射为 {target}"


def test_key_mapping_spot_checks():
    """契约点名的四条关键映射。"""
    assert _parse("shake")["action"] == "shake_head"
    assert _parse("left")["action"] == "look:left"
    assert _parse("center")["action"] == "look:center"
    assert _parse("nap")["action"] == "snooze"


def test_action_case_and_space_tolerance():
    assert _parse("  SHAKE  ")["action"] == "shake_head"
    assert _parse("Left")["action"] == "look:left"
    assert _parse("Dance")["action"] == "dance"


def test_unknown_action_dropped_to_none():
    for bogus in ("wave", "backflip", "nodding", "dance!", "jump"):
        assert _parse(bogus)["action"] is None, f"未知动作 {bogus} 必须丢弃"


def test_registry_target_names_are_not_accepted_as_input():
    """未声明自主的规范目标名仍丢弃，杜绝绕过映射自行臆造。"""
    for raw in ("snooze", "look:center", "scan", "nudge"):
        assert _parse(raw)["action"] is None
    # 注册表声明 autonomous 的 canonical 名是模型合法输出（任务 2，2026-12-09）。
    for raw in ("shake_head", "curious_tilt", "look:left", "look:right", "stretch", "sing"):
        assert _parse(raw)["action"] == raw


def test_action_null_missing_non_string():
    assert _parse(None)["action"] is None
    assert _parse(drop=True)["action"] is None
    for bad in (5, 3.14, True, False, [], {"name": "nod"}, "", "   "):
        assert _parse(bad)["action"] is None, f"action={bad!r} 必须归一化为 None"


def test_output_contract_shape():
    out = _parse("nod")
    assert out == {"text": "好", "emotion": "happy", "action": "nod"}
    assert set(out) == {"text", "emotion", "action"}
    assert out["action"] is None or isinstance(out["action"], str)


def test_registry_emotions_still_normalized():
    # angry 已在 12 表情白名单内；用白名单外的值验证归一化仍然生效。
    raw = '{"text":"气死我了","emotion":"ECSTATIC","action":"nod"}'
    out = ai_brain.parse_reply(raw)
    assert out["emotion"] == "neutral" and out["action"] == "nod"


def test_new_emotions_pass_through():
    for name in ("shy", "love", "angry", "curious", "proud", "focused"):
        out = ai_brain.parse_reply('{"text":"好","emotion":"%s"}' % name)
        assert out["emotion"] == name


# ---------- 畸形回复：parse 抛 ValueError，reply 兜底不抛 ----------

@pytest.mark.parametrize("raw", [
    "完全不是 JSON 的一段话",
    '{"text":"被截断","emotion":"sa',
    '{"emotion":"happy","action":"nod"}',            # 缺 text
    '{"text":"","emotion":"happy","action":"nod"}',  # text 空
    '["text","emotion"]',                            # 数组而非对象
    "null",
    "<html><body>502 Bad Gateway</body></html>",
])
def test_parse_reply_rejects_malformed(raw):
    with pytest.raises(ValueError):
        ai_brain.parse_reply(raw)


@pytest.mark.parametrize("raw", [
    "完全不是 JSON 的一段话",
    '{"text":"被截断","emotion":"sa',
    '{"emotion":"happy","action":"nod"}',
    "null",
])
async def test_reply_falls_back_without_raising(monkeypatch, raw):
    out = await _reply(monkeypatch, raw)
    assert isinstance(out, dict) and out["text"].strip()
    assert out["emotion"] in EMOTIONS
    assert out["action"] is None


async def test_reply_llm_raises_falls_back(monkeypatch):
    def boom(_p):
        raise RuntimeError("LLM 服务 500")
    patch_llm(monkeypatch, boom)
    out = await asyncio.wait_for(ai_brain.reply("在吗"), timeout=10)
    assert out["action"] is None and out["emotion"] in EMOTIONS


async def test_reply_non_string_llm_output_falls_back(monkeypatch):
    patch_llm(monkeypatch, lambda _p: None)
    out = await asyncio.wait_for(ai_brain.reply("在吗"), timeout=10)
    assert out["action"] is None and isinstance(out["text"], str)


async def test_reply_maps_model_action_to_registry_target(monkeypatch):
    out = await _reply(monkeypatch, '{"text":"好的","emotion":"happy","action":"nap"}')
    assert out["action"] == "snooze"


# ---------- 注册表缺失：内嵌回退，结果一致 ----------

def test_embedded_copy_matches_json():
    """内嵌副本与 JSON 同值（改 JSON 不改内嵌副本即红）。"""
    real = _registry()
    embedded = ai_brain._EMBEDDED_REGISTRY
    assert embedded["naming_map"]["ai_brain_actions"] == real["naming_map"]["ai_brain_actions"]
    real_labels = _labels(real)
    for item in embedded["actions"]:
        assert real_labels[item["name"]] == item["label"], (
            f"内嵌副本 {item['name']} 的 label 滞后于注册表"
        )


def test_registry_missing_uses_embedded(monkeypatch, tmp_path):
    missing = tmp_path / "no-such-registry.json"
    assert not missing.exists()
    monkeypatch.setattr(ai_brain, "_REGISTRY_PATH", missing)

    data = ai_brain._load_action_registry()
    assert data is ai_brain._EMBEDDED_REGISTRY
    real = _registry()
    assert ai_brain._ai_brain_action_map(data) == real["naming_map"]["ai_brain_actions"]
    assert ai_brain._action_options_line(data) == ai_brain._action_options_line(real)
    assert ai_brain._system_prompt(data) == ai_brain.SYSTEM_PROMPT


def test_registry_broken_file_uses_embedded(monkeypatch, tmp_path):
    broken = tmp_path / "actions.v1.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(ai_brain, "_REGISTRY_PATH", broken)
    data = ai_brain._load_action_registry()
    assert data is ai_brain._EMBEDDED_REGISTRY
    assert ai_brain._system_prompt(data) == ai_brain.SYSTEM_PROMPT


def test_registry_incomplete_uses_embedded(monkeypatch, tmp_path):
    """字段不全（缺 label/目标悬空）也算不可用，回退而不是半残。"""
    partial = tmp_path / "actions.v1.json"
    partial.write_text(json.dumps({"naming_map": {"ai_brain_actions": {"nod": "nod"}}}),
                       encoding="utf-8")
    monkeypatch.setattr(ai_brain, "_REGISTRY_PATH", partial)
    assert ai_brain._load_action_registry() is ai_brain._EMBEDDED_REGISTRY


def test_embedded_fallback_mapping_matches_live_map(monkeypatch, tmp_path):
    """回退映射与原映射逐键一致（缺注册表时 parse_reply 行为不变）。"""
    monkeypatch.setattr(ai_brain, "_REGISTRY_PATH", tmp_path / "gone.json")
    fallback = ai_brain._ai_brain_action_map(ai_brain._load_action_registry())
    assert fallback == ai_brain._AI_BRAIN_ACTION_MAP

