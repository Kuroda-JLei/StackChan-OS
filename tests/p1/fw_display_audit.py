"""机身屏审美红线（display.cpp 静态审计）。

口径两套，用 --spec 选：
  video-ref（默认，老板参考视频风格）：近黑底、小白点眼、短横线嘴、眼距 20%~40%、静置微动
  classic（旧口径，保留可回归）：双眼横向跨 55%~65%
两套都必须满足：无状态栏/电量文字、无在线点、无模糊光晕。
另外校验固件锚点与网页参考脸（web/js/pet_renderer.js）一致。

用法：
  python tests/p1/fw_display_audit.py [--file firmware/main/display.cpp] [--spec video-ref|classic]
"""
import argparse
import re
import sys
from pathlib import Path

SCREEN_W = 320
ROOT = Path(__file__).resolve().parents[2]

rows: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str) -> None:
    rows.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")


def extract_function(src: str, signature: str) -> str:
    """粗粒度取函数体：从签名行到与之配对的下一个顶层 '}'（含）。"""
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
    ap.add_argument("--spec", default="video-ref", choices=("video-ref", "classic"))
    args = ap.parse_args()

    with open(args.file, encoding="utf-8", errors="replace") as f:
        src = f.read()

    body = extract_function(src, "Display::render_face(")
    if not body:
        record("render_face 可定位", False, f"{args.file} 中未找到 Display::render_face()")
        print_summary()
        return 1
    record("render_face 可定位", True, f"{args.file}（spec={args.spec}）")

    # ---- 公共红线：不得常驻电量/在线状态 ----
    status_text = re.findall(r'draw_text\([^;]*?"(?:[^"]*\b(?:BAT|BATT|ONLINE|OFFLINE|NET|WIFI|Wi-?Fi)\b[^"]*|[^"]*%[^"]*)"', body)
    has_pct = "%" in body and "snprintf" in body
    record(
        "render_face 无常驻电量/在线文本",
        not status_text and not has_pct,
        "无" if not (status_text or has_pct) else f"仍绘制状态文字 {status_text or 'snprintf+BAT%'}",
    )
    online_dot = bool(re.search(r'fill_rect\([^;]*online\s*\?', body))
    record("render_face 无在线状态点", not online_dot, "无" if not online_dot else "仍用 fill_rect(..., online ? ...) 画在线点")

    # ---- 几何 ----
    mcx = re.search(r"cxL\s*=\s*(\d+)", body)
    mcr = re.search(r"cxR\s*=\s*(\d+)", body)
    mr = re.search(r"const\s+int\s+r\s*=\s*[^;]*:\s*(\d+)", body)
    my = re.search(r"eye_y\s*=\s*(\d+)", body)
    mm = re.search(r"mouth_y\s*=\s*(\d+)", body)
    if not (mcx and mcr and mr):
        record("双眼几何可解析", False, "未找到 cxL/cxR/半径常量")
    else:
        cxL, cxR, r = int(mcx.group(1)), int(mcr.group(1)), int(mr.group(1))
        span = (cxR + r) - (cxL - r)
        ratio = span / SCREEN_W
        if args.spec == "classic":
            record("双眼横向占比 55%~65%", 0.55 <= ratio <= 0.65, f"跨度 {span}px = {ratio*100:.0f}%（目标 55%~65%）")
        else:
            record("点眼横向占比 20%~40%", 0.20 <= ratio <= 0.40, f"跨度 {span}px = {ratio*100:.0f}%（视频参考口径 20%~40%）")
            record("点眼直径 <=24px", r * 2 <= 24, f"直径 {r*2}px（半径常量 {r}）")

    # ---- 视频参考口径：近黑底 + 短嘴线 + 静置微动 ----
    if args.spec == "video-ref":
        bg = re.search(r"fill_rect\(0,\s*0,\s*width_,\s*height_,\s*rgb565\(\s*(\d+),\s*(\d+),\s*(\d+)\s*\)\)", body)
        near_black = bool(bg) and all(int(bg.group(i)) <= 32 for i in (1, 2, 3))
        record("近黑底（rgb565 各通道 <=32）", near_black,
               f"背景 rgb565({', '.join(bg.groups())})" if bg else "未找到整屏底色 rgb565(...)")
        bars = [(int(w), int(h)) for w, h in re.findall(r"draw_bar\([^;]*?,\s*(\d+),\s*(\d+),\s*ink\)", body)]
        mouth_ok = any(30 <= w <= 96 and h <= 6 for w, h in bars)
        record("短横线嘴（宽 30~96px、高 <=6px）", mouth_ok,
               f"候选横线 {bars}" if bars else "未找到 draw_bar(..., ink) 嘴线")
        moving = "esp_timer_get_time" in body and re.search(r"std::sin\(", body) is not None
        record("静置微动（esp_timer + sin 漂移）", bool(moving), "有" if moving else "无时间驱动，画面会死板")

    # ---- 公共红线：无模糊/光晕 ----
    blur_hits = re.findall(r"\b(blur|shadow|glow|gaussian|alpha_blend|blend)\b", body, re.I)
    record("render_face 无模糊/光晕", not blur_hits, "无" if not blur_hits else f"命中 {blur_hits}")

    # ---- 跨层一致：固件锚点 == 网页参考脸锚点 ----
    web = ROOT / "web" / "js" / "pet_renderer.js"
    if web.exists() and mcx and mcr and my and mm:
        js = web.read_text(encoding="utf-8", errors="replace")
        js_eyes = re.search(r"for\s*\(const\s+cx\s+of\s*\[(\d+),\s*(\d+)\]\)", js)
        js_y = re.search(r"y\s*=\s*(\d+)\s*\+\s*driftY", js)
        js_mouth = re.search(r"y\s*=\s*(\d+)\s*\+\s*Math\.sin", js)
        if js_eyes and js_y and js_mouth:
            pairs = [(int(mcx.group(1)), int(js_eyes.group(1))), (int(mcr.group(1)), int(js_eyes.group(2))),
                     (int(my.group(1)), int(js_y.group(1))), (int(mm.group(1)), int(js_mouth.group(1)))]
            off = [(a, b) for a, b in pairs if abs(a - b) > 8]
            record("固件锚点与网页参考脸一致（±8px）", not off,
                   "全部一致" if not off else f"偏离 {off}")

    print_summary()
    return 1 if [r for r in rows if not r[1]] else 0


def print_summary() -> None:
    failed = [r for r in rows if not r[1]]
    print(f"\ntotal={len(rows)} pass={len(rows)-len(failed)} fail={len(failed)}")


if __name__ == "__main__":
    sys.exit(main())