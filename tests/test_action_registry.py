# -*- coding: utf-8 -*-
"""N65/N66/N71 动作注册表契约门禁（SDD-04 §5）。

protocol/actions.v1.json 是四端动作能力的唯一真源：后端读取 / AI prompt
生成（N68）/ 网页面板渲染（N69）同读一份；固件表由 tools/gen_action_registry.py
构建期生成 firmware/main/action_registry.h 并入库。本文件的 stale 门禁重新生成
逐字节比对，不一致即红——禁运行时两份（PROTOCOL §动作注册表与意图协议）。

覆盖：schema 自洽（名称/别名全局唯一、duration_ms==Σsteps、settle_ms>0、
相对步幅上限、look/nudge 方向引用闭环、程度副词档写死）、生成头不滞后、
固件接线（motion.cpp/control.cpp 必须走 action_registry::）、naming_map
三通路键集精确且映射目标闭环、PROTOCOL.md N65/N66/N71 条款落档。
"""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "protocol" / "actions.v1.json"
HEADER = ROOT / "firmware" / "main" / "action_registry.h"
PROTOCOL = ROOT / "tests" / "PROTOCOL.md"
MOTION_CPP = ROOT / "firmware" / "main" / "motion.cpp"
CONTROL_CPP = ROOT / "firmware" / "main" / "control.cpp"
GEN_SCRIPT = ROOT / "tools" / "gen_action_registry.py"

# 相对步幅安全上限（N66；与 PROTOCOL 同步，真机标定只改这里与注册表校验）。
MAX_DYAW = 60
MAX_DPITCH = 30

# 程度副词档（N66 写死）：稍微 ±8° / 正常 ±20° / 大幅 ±40°。
DEGREES_EXPECT = {"稍微": 8, "正常": 20, "大幅": 40}


def _load_gen():
    """以文件路径载入生成器模块（tools/ 非包，不走普通 import）。"""
    spec = importlib.util.spec_from_file_location("gen_action_registry", GEN_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_registry() -> dict:
    return json.loads(REGISTRY.read_text(encoding="utf-8"))


def test_registry_schema():
    data = _load_registry()
    actions = data["actions"]
    # name 唯一；别名全局唯一且不与任何 name/其他别名冲突
    names = [a["name"] for a in actions]
    assert len(names) == len(set(names)), "action name 重复"
    owner = {}
    for a in actions:
        for w in [a["name"], *a.get("aliases", [])]:
            assert w not in owner, "词 %r 被 %s 与 %s 重复占用" % (w, owner.get(w), a["name"])
            owner[w] = a["name"]
    # gesture：duration_ms==Σsteps、settle_ms>0、relative 步幅上限
    for a in actions:
        if a["type"] != "gesture":
            continue
        steps = a["steps"]
        assert a["duration_ms"] == sum(s[2] for s in steps), "%s duration_ms != sum(steps)" % a["name"]
        assert a["settle_ms"] > 0, "%s settle_ms 必须>0" % a["name"]
        if a.get("space") == "relative":
            for dyaw, dpitch, _ms in steps:
                assert abs(dyaw) <= MAX_DYAW, "%s dyaw 超限" % a["name"]
                assert abs(dpitch) <= MAX_DPITCH, "%s dpitch 超限" % a["name"]
    # look/nudge params.direction 引用必须已定义
    dirs = set(data["directions"])
    for a in actions:
        if a["type"] in ("look", "nudge"):
            for d in a["params"]["direction"]:
                assert d in dirs, "%s 引用未定义方向 %s" % (a["name"], d)
    # 程度副词档写死（N66 契约）
    assert data["degrees"] == DEGREES_EXPECT
    # 方向词表覆盖关键口语词
    words = {w for d in data["directions"].values() for w in d["words"]}
    assert {"天花板", "地上", "看我"} <= words


def test_header_not_stale():
    gen = _load_gen()
    rendered = gen.render(gen.load())
    current = HEADER.read_text(encoding="utf-8")
    norm = lambda s: s.replace("\r\n", "\n")
    assert norm(current) == norm(rendered), (
        "action_registry.h 滞后于 actions.v1.json；运行 py -3.12 tools/gen_action_registry.py"
    )


def test_firmware_wiring():
    motion = MOTION_CPP.read_text(encoding="utf-8")
    control = CONTROL_CPP.read_text(encoding="utf-8")
    assert "action_registry::kGestures" in motion
    assert "action_registry::kDance" in motion
    assert "kGreet" not in motion, "motion.cpp 残留手写关键帧表"
    assert "motion_names" in control
    assert "action_registry" in control


def test_naming_map():
    data = _load_registry()
    nm = data["naming_map"]
    names = {a["name"] for a in data["actions"]}
    assert set(nm["frontend_presets"]) == {"nod", "shake", "greet", "scan"}
    assert set(nm["voice_whitelist"]) == {"greet", "center", "dance", "think", "nap"}
    assert set(nm["ai_brain_actions"]) == {
        "nod", "shake", "left", "right", "up", "down",
        "center", "greet", "dance", "think", "nap", "sing",
    }
    for group in ("frontend_presets", "voice_whitelist", "ai_brain_actions"):
        for src, dst in nm[group].items():
            head = dst.split(":")[0]
            assert head in names, "%s.%s -> %s 目标不在注册表" % (group, src, dst)


def test_protocol_clauses():
    text = PROTOCOL.read_text(encoding="utf-8")
    for needle in ("motion_names", "scan", "最大步数 6", "±200ms", "±8°"):
        assert needle in text, "PROTOCOL.md 缺条款：%s" % needle
