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
        "center", "greet", "dance", "think", "nap", "sing", "tilt",
        "curious_tilt",
    }
    for group in ("frontend_presets", "voice_whitelist", "ai_brain_actions"):
        for src, dst in nm[group].items():
            head = dst.split(":")[0]
            assert head in names, "%s.%s -> %s 目标不在注册表" % (group, src, dst)


def test_protocol_clauses():
    text = PROTOCOL.read_text(encoding="utf-8")
    for needle in ("motion_names", "scan", "最大步数 6", "±200ms", "±8°"):
        assert needle in text, "PROTOCOL.md 缺条款：%s" % needle

def test_no_second_handwritten_table():
    """N75 四通路收口：文本/语音/网页/固件都从注册表派生，禁第二份手写清单。"""
    chat = (ROOT / "backend" / "chat_service.py").read_text(encoding="utf-8")
    voice = (ROOT / "backend" / "voice_assistant.py").read_text(encoding="utf-8")
    js = (ROOT / "web" / "js" / "chat.js").read_text(encoding="utf-8")
    app = (ROOT / "backend" / "app.py").read_text(encoding="utf-8")
    assert "action_registry" in chat and "FW_GESTURES" not in chat
    assert "MOTIONS = (" not in chat, "chat_service 仍手写动作正则表"
    assert "action_registry" in voice and '"greet": [(' not in voice
    assert "presetCommand" in js and "naming_map" in js, "前端预设未走注册表别名"
    assert '@app.get("/actions")' in app, "注册表未通过 /actions 暴露给网页"
    assert "kGestures" in HEADER.read_text(encoding="utf-8"), "固件表未由生成物承载"


def test_autonomous_actions_reachable_in_every_channel():
    """2026-12-07：AI 自主陪伴动作必须在「模型词表 / 语音能力门 / 注册表」三处都可达。

    回归现场：提示词两处邀请模型填 nod/tilt/greet/think，但 ai_brain.parse_reply 只认
    naming_map.ai_brain_actions 的键，tilt 不在键里 → 模型填的 tilt 被丢成 None，
    AUTONOMOUS_ACTIONS 里的 tilt 永远到不了执行层（只有 chat 侧系统伴随动作绕开 ai_brain）。
    """
    import re
    import sys
    sys.path.insert(0, str(ROOT / "backend"))
    import action_registry
    import ai_brain
    import chat_service
    import voice_assistant

    names = set(chat_service.AUTONOMOUS_ACTIONS)
    assert names, "自主陪伴白名单不能为空"
    assert all(ai_brain.accepts_action(n) for n in names), (
        "AUTONOMOUS_ACTIONS 里有模型填了会被 ai_brain 丢成 None 的名字: %s"
        % sorted(n for n in names if not ai_brain.accepts_action(n))
    )
    assert names <= set(voice_assistant.ACTION_WHITELIST), (
        "语音通道能力门不含这些动作: %s"
        % sorted(names - set(voice_assistant.ACTION_WHITELIST))
    )
    for name in names:
        assert action_registry.is_action(name), name
    # 提示词里手写的陪伴清单必须与策略白名单同值（防第三份副本漂移）。
    hit = re.search(r"闲聊想配个轻动作只填 ([^，]+)", ai_brain.SYSTEM_PROMPT)
    assert hit, "提示词缺少「闲聊想配个轻动作只填 …」这一行"
    assert set(hit.group(1).split("/")) == names, (
        "提示词手写陪伴清单与 AUTONOMOUS_ACTIONS 不同步: %s" % hit.group(1)
    )


def test_four_paths_resolve_same_entry():
    """同一句口令在四通路解析到同一条注册表条目（N75 验收）。"""
    import sys
    sys.path.insert(0, str(ROOT / "backend"))
    import action_registry
    import chat_service
    import voice_assistant

    for text, legacy in (("转转头", "shake"), ("回正", "center"), ("跳个舞", "dance")):
        # 旧键可能恰好与注册表同名（如 dance），这不影响收口：解析目标必须是 canonical。
        canonical = action_registry.naming_map("ai_brain_actions")[legacy]
        assert action_registry.is_action(canonical), canonical
        # 文本通路
        assert chat_service.parse_motion(text) == canonical, (text, canonical)
        # 语音通路白名单 = 注册表全集（含 look 方向原语）
        assert canonical in voice_assistant.ACTION_WHITELIST
        # 前端预设别名目标（四条预设是全集映射的子集，四通路必须指向同一 canonical 名）
        targets = set()
        for group in ("frontend_presets", "voice_whitelist", "ai_brain_actions"):
            targets |= set(action_registry.naming_map(group).values())
        assert canonical in targets, (text, canonical, sorted(targets))
        # 固件生成物（gesture 名进 kGestures；look 原语走 cmd 通道不进手势表）
        if action_registry.channel(canonical) == "motion":
            assert '"%s"' % canonical in HEADER.read_text(encoding="utf-8")


def test_nudge_direction_follows_own_params():
    """FE-3：方向按动作自身 params.direction 校验（nudge 只有 left/right/up/down）。"""
    import sys
    sys.path.insert(0, str(ROOT / "backend"))
    import action_registry

    assert action_registry.is_action("nudge:left:稍微")
    assert action_registry.is_action("nudge:right:正常")
    assert action_registry.is_action("nudge:up:大幅")
    assert not action_registry.is_action("nudge:center:稍微")
    assert not action_registry.is_action("nudge:ceiling:正常")
    assert not action_registry.is_action("nudge:floor:大幅")
    for d in ("left", "right", "up", "down", "ceiling", "floor", "center"):
        assert action_registry.is_action("look:%s" % d), d
    assert not action_registry.is_action("nod:left")


def test_match_clause_nudge_only_uses_nudge_directions():
    """FE-3：解析层不再生成 nudge:center/ceiling/floor 这类固件不受理的原语。"""
    import sys
    sys.path.insert(0, str(ROOT / "backend"))
    import action_registry

    assert action_registry.match_clause("稍微向左一点") == "nudge:left:稍微"
    assert action_registry.match_clause("大幅抬头") == "nudge:up:大幅"
    assert action_registry.match_clause("稍微看我") is None
    assert action_registry.match_clause("稍微看天花板") is None
