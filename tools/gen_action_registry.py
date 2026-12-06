# -*- coding: utf-8 -*-
"""gen_action_registry — 从 protocol/actions.v1.json 生成固件动作注册表头文件。

唯一真源纪律（SDD-04 §5 N65）：固件侧动作表由本脚本构建期生成并入库，
禁运行时两份；tests/test_action_registry.py 的 stale 门禁重新生成比对，
不一致即红。新增/修改动作 = 改 JSON + 跑本脚本。

用法：py -3.12 tools/gen_action_registry.py [--check]
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "protocol" / "actions.v1.json"
HEADER = ROOT / "firmware" / "main" / "action_registry.h"

# motion 帧控制动词（PROTOCOL §P4 motion 契约既有 6 值，不属于 gesture 表）。
CONTROL_VERBS = ["teach_start", "teach_stop", "play", "dance", "clear", "stop"]


def load() -> dict:
    return json.loads(REGISTRY.read_text(encoding="utf-8"))


def render(data: dict) -> str:
    gestures = [a for a in data["actions"] if a["type"] == "gesture" and a.get("firmware")]
    out = [
        "// GENERATED from protocol/actions.v1.json",
        "//   registry version=%s intent_version=%s (%s)" % (data["version"], data["intent_version"], data["updated"]),
        "//   by tools/gen_action_registry.py -- do not edit by hand; stale gate: tests/test_action_registry.py",
        "#pragma once",
        "",
        "#include <cstdint>",
        "",
        "namespace action_registry {",
        "",
        "// MotionEngine::GStep alias target (motion.h uses using-alias):",
        "//   gesture (space=relative): {yaw offset deg, pitch offset deg, step ms} from baseline pose;",
        "//   dance   (space=absolute): {yaw deg, pitch deg, step ms} absolute poses.",
        "struct Step {",
        "    int8_t a;   // relative: dyaw / absolute: yaw",
        "    int8_t b;   // relative: dpitch / absolute: pitch",
        "    uint16_t ms;",
        "};",
        "",
        "struct Gesture {",
        "    const char* name;",
        "    const Step* steps;",
        "    uint8_t len;",
        "    uint16_t duration_ms;   // sum of step ms (N73 scheduler)",
        "    uint16_t settle_ms;     // tail settle window",
        "};",
        "",
    ]
    for g in gestures:
        steps = ", ".join("{%d,%d,%d}" % (a, b, ms) for a, b, ms in g["steps"])
        out.append("inline constexpr Step kSteps_%s[] = {%s};" % (g["name"], steps))
    out.append("")
    rel = [g for g in gestures if g.get("space") == "relative"]
    abs_ = [g for g in gestures if g.get("space") == "absolute"]
    if len(abs_) != 1 or abs_[0]["name"] != "dance":
        raise SystemExit("contract violation: exactly one space=absolute gesture (dance)")
    out.append("// ---- social gestures (space=relative, GESTURE mode, baseline-relative keyframes) ----")
    out.append("inline constexpr Gesture kGestures[] = {")
    for g in rel:
        out.append("    {\"%s\", kSteps_%s, %d, %d, %d}," % (g["name"], g["name"], len(g["steps"]), g["duration_ms"], g["settle_ms"]))
    out.append("};")
    out.append("inline constexpr int kGestureCount = sizeof(kGestures) / sizeof(kGestures[0]);")
    out.append("")
    d = abs_[0]
    out.append("// ---- dance (space=absolute, DANCE mode, absolute pose sequence) ----")
    out.append("inline constexpr const Step* kDance = kSteps_%s;" % d["name"])
    out.append("inline constexpr int kDanceLen = %d;" % len(d["steps"]))
    out.append("")
    motion_names = list(CONTROL_VERBS)
    for g in gestures:
        if g["name"] not in motion_names:
            motion_names.append(g["name"])
    names_lit = ",".join("\"%s\"" % n for n in motion_names)
    out.append("// ---- motion frame name set (hello.motion_names[], PROTOCOL P4) ----")
    out.append("inline constexpr const char* kMotionNames[] = {%s};" % names_lit)
    out.append("inline constexpr int kMotionNameCount = sizeof(kMotionNames) / sizeof(kMotionNames[0]);")
    out.append("")
    out.append("}  // namespace action_registry")
    out.append("")
    return "\r\n".join(out)


def main() -> int:
    data = load()
    text = render(data)
    if "--check" in sys.argv:
        current = HEADER.read_text(encoding="utf-8") if HEADER.exists() else ""
        if current.replace("\r\n", "\n") != text.replace("\r\n", "\n"):
            print("STALE: firmware/main/action_registry.h out of sync with protocol/actions.v1.json; run tools/gen_action_registry.py")
            return 1
        print("OK: action_registry.h in sync")
        return 0
    HEADER.write_text(text, encoding="utf-8", newline="")
    print("written %s (%d bytes)" % (HEADER, len(text)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
