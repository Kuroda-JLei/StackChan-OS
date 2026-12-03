"""机身屏（固件侧）审美红线静态审计。

固件 C++ 无法在主机上无头渲染，故对 firmware/main/display.cpp 的 render_face()
做源码级门禁，覆盖能被静态判定的红线：

1. 去常驻状态栏：render_face() 体内不得再画电量文本（含 "BAT" / "%"）或在线状态点，
   机身屏默认画面只允许表情。
2. 表情横向占比：双眼外沿跨度 / 屏宽 必须落在 55%~65%。
3. 锐利：render_face() 体内不得出现模糊/光晕类调用（blur/shadow/glow/alpha 渐变）。

说明：纵向占比（45%~55%）与「眨眼/眼神微动」依赖真实渲染，由像素级
tests/p1/screen_audit.js（网页端同一套渲染）兜底；本脚本只做固件源码侧可静态断言的项，
不做弱化。

用法：py -3.12 tests/p1/fw_display_audit.py [--file firmware/main/display.cpp]
退出码：0 全过；1 有 FAIL。
"""

from __future__ import annotations

import argparse
import re
import sys

SCREEN_W = 320

rows: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str) -> None:
    rows.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")


def extract_function(src: str, signature: str) -> str:
    """粗粒度取函数体：从签名行到下一个顶层 '}' 之后（含），按大括号配对。"""
    idx = src.find(signature)
    if idx < 0:
        return ""
    brace = src.find("{", idx)
    if brace < 0:
        return ""
    depth = 0
    for i in range(brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[brace : i + 1]
    return src[brace:]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default="firmware/main/display.cpp")
    args = ap.parse_args()

    with open(args.file, encoding="utf-8", errors="replace") as f:
        src = f.read()

    body = extract_function(src, "Display::render_face(")
    if not body:
        record("render_face 可定位", False, f"{args.file} 中未找到 Display::render_face()")
        return 1
    record("render_face 可定位", True, f"{args.file}")

    # ---- 红线 1：不得常驻电量/在线状态 ----
    status_text = re.findall(r'draw_text\([^;]*?"(?:[^"]*\b(?:BAT|BATT|ONLINE|OFFLINE|NET|WIFI|Wi-?Fi)\b[^"]*|[^"]*%[^"]*)"', body)
    has_pct = "%" in body and "snprintf" in body
    online_dot = bool(re.search(r'fill_rect\([^;]*online\s*\?', body))
    record(
        "render_face 无常驻电量/在线文本",
        not status_text and not has_pct,
        "无" if not (status_text or has_pct) else f"仍绘制状态文本 {status_text or 'snprintf+BAT%'}",
    )
    record(
        "render_face 无在线状态点",
        not online_dot,
        "无" if not online_dot else "仍用 fill_rect(..., online ? ...) 画在线点",
    )

    # ---- 红线 2：双眼横向跨度 55%~65% ----
    mcx = re.search(r"cxL\s*=\s*(\d+)", body)
    mcr = re.search(r"cxR\s*=\s*(\d+)", body)
    mr = re.search(r"const\s+int\s+r\s*=\s*[^;]*:\s*(\d+)", body)
    if not (mcx and mcr and mr):
        record("双眼几何可解析", False, "未找到 cxL/cxR/半径常量")
    else:
        cxL, cxR, r = int(mcx.group(1)), int(mcr.group(1)), int(mr.group(1))
        span = (cxR + r) - (cxL - r)
        ratio = span / SCREEN_W
        record(
            "双眼横向占比 55%~65%",
            0.55 <= ratio <= 0.65,
            f"跨度 {span}px = {ratio*100:.0f}%（目标 55%~65%）",
        )

    # ---- 红线 3：无模糊/光晕 ----
    blur_hits = re.findall(r"\b(blur|shadow|glow|gaussian|alpha_blend|blend)\b", body, re.I)
    record("render_face 无模糊/光晕", not blur_hits, "无" if not blur_hits else f"命中 {blur_hits}")

    failed = [r for r in rows if not r[1]]
    print(f"\ntotal={len(rows)} pass={len(rows)-len(failed)} fail={len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
