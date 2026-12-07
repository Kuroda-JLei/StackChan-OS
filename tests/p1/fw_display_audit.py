"""机身屏审美红线（display.cpp 静态审计）。

口径 pet-v2（P3 起，唯一口径）：与 web/js/pet_renderer.js 同源的矢量表情脸——
近黑底、14 表情（8 基础 neutral/happy/thinking/speaking/sleepy/surprised/sad/dizzy
+ 6 拟人 shy/love/angry/curious/proud/focused，SDD-2026-12-07 §六-3）、
自然眨眼状态机、眼神随机游离+外部偏置、呼吸微浮、摸头腮红/爱心。
红线：无状态栏/电量文字、无在线点、无模糊光晕。
另外校验固件锚点/姿态表与网页参考脸一致。

用法：
  python tests/p1/fw_display_audit.py [--file firmware/main/display.cpp]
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
    ap.add_argument("--spec", default="pet-v2", choices=("pet-v2",))
    args = ap.parse_args()

    with open(args.file, encoding="utf-8", errors="replace") as f:
        src = f.read()

    body = extract_function(src, "Display::render_face(")
    if not body:
        record("render_face 可定位", False, f"{args.file} 中未找到 Display::render_face()")
        print_summary()
        return 1
    record("render_face 可定位", True, f"{args.file}（spec={args.spec}）")

    # ---- 14 表情齐备：emotion_index 覆盖全部名字 ----
    emo_fn = extract_function(src, "emotion_index(")
    missing = [e for e in ("neutral", "happy", "thinking", "speaking", "sleepy",
                           "surprised", "sad", "dizzy",
                           "shy", "love", "angry", "curious", "proud", "focused")
               if f'"{e}"' not in (emo_fn + body) and e != "neutral"]  # neutral 为默认回落
    record("14 表情齐备（emotion_index+kPoses）", not missing and "kPoses[14][7]" in src,
           "全覆盖" if not missing else f"缺 {missing}")

    # ---- 眨眼状态机：时长分档 + 惊讶跳过 ----
    blink_fn = extract_function(src, "blink_dur_for(")
    blink_ok = ("300000" in blink_fn and "180000" in blink_fn and "return 0" in blink_fn
                and "next_blink_us_" in body)
    record("自然眨眼（180/300ms 分档+惊讶跳过+调度）", blink_ok,
           "齐备" if blink_ok else f"blink_dur_for 内容异常: {blink_fn[:120]}")

    # ---- 眼神游离 + 外部偏置 ----
    gaze_ok = "next_gaze_us_" in body and "gaze_bx" in body and "followf(gaze_x_" in body
    record("眼神随机游离+舵机偏置（gaze 状态机）", gaze_ok, "有" if gaze_ok else "无")

    # ---- 呼吸微浮 ----
    breath_ok = re.search(r"breath\s*=\s*std::sin", body) is not None
    record("呼吸微浮（sin 周期纵向漂移）", breath_ok, "有" if breath_ok else "无")

    # ---- 摸头腮红/爱心 ----
    pet_ok = "petting" in body and "draw_heart" in body and "kBlush" in body
    record("摸头腮红+爱心装饰", pet_ok, "有" if pet_ok else "无")

    # ---- speaking 口型 ----
    speak_ok = "audio_lvl_" in body and "mouth_open" in body
    record("speaking 口型开合（audio_lvl）", speak_ok, "有" if speak_ok else "无")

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

    # ---- 几何：眼距锚点 ----
    mspan = re.search(r"kEyeSpan\s*=\s*(\d+)", body)
    my = re.search(r"kEyeY\s*=\s*(\d+)", body)
    mm = re.search(r"kMouthY\s*=\s*(\d+)", body)
    if not (mspan and my and mm):
        record("双眼几何可解析", False, "未找到 kEyeSpan/kEyeY/kMouthY 常量")
    else:
        span = int(mspan.group(1))
        rx = 13  # kPoses 最大 rx
        total = (160 + span + rx) - (160 - span - rx)
        ratio = total / SCREEN_W
        record("双眼横向占比 40%~55%", 0.40 <= ratio <= 0.55,
               f"跨度 {total}px = {ratio*100:.0f}%（kEyeSpan={span}）")

    # ---- 近黑底 ----
    bg = re.search(r"fill_rect\(0,\s*0,\s*width_,\s*height_,\s*rgb565\(\s*(\d+),\s*(\d+),\s*(\d+)\s*\)\)", body)
    near_black = bool(bg) and all(int(bg.group(i)) <= 16 for i in (1, 2, 3))
    record("近黑底（rgb565 各通道 <=16）", near_black,
           f"背景 rgb565({', '.join(bg.groups())})" if bg else "未找到整屏底色 rgb565(...)")

    # ---- 公共红线：无模糊/光晕 ----
    blur_hits = re.findall(r"\b(blur|shadow|glow|gaussian|alpha_blend|blend)\b", body, re.I)
    record("render_face 无模糊/光晕", not blur_hits, "无" if not blur_hits else f"命中 {blur_hits}")

    # ---- 跨层一致：固件姿态表 == 网页 POSES ----
    web = ROOT / "web" / "js" / "pet_renderer.js"
    if web.exists():
        js = web.read_text(encoding="utf-8", errors="replace")
        js_poses = dict(re.findall(r"(\w+):\s*\[([-\d.,\s]+)\]", js))
        fw_poses = dict(re.findall(r"/\*(\w+)\*/\s*\{([-\d.,\sf]+)\}", src))
        diffs = []
        for name in ("neutral", "happy", "thinking", "speaking", "sleepy", "surprised", "sad", "dizzy",
                     "shy", "love", "angry", "curious", "proud", "focused"):
            if name not in js_poses or name not in fw_poses:
                diffs.append(f"{name}:缺失(js={'Y' if name in js_poses else 'N'}/fw={'Y' if name in fw_poses else 'N'})")
                continue
            jv = [float(x) for x in js_poses[name].split(",")]
            fv = [float(x.replace("f", "")) for x in fw_poses[name].split(",")]
            if len(jv) != 7 or len(fv) != 7 or any(abs(a - b) > 0.01 for a, b in zip(jv, fv)):
                diffs.append(f"{name}:web={jv} fw={fv}")
        record("姿态表与网页 POSES 一致（7 参 ±0.01）", not diffs,
               "14/14 一致" if not diffs else "; ".join(diffs))
        # 锚点：网页眼基线 y=96、嘴 y=152、眼距 160±64
        js_ey = re.search(r"const\s+y\s*=\s*(\d+)\s*\+\s*gaze\.y\s*\+\s*gy", js)
        js_my = re.search(r"const\s+my\s*=\s*(\d+)\s*\+\s*gaze\.y", js)
        js_span = re.search(r"160\s*-\s*eyeSpan.*?160\s*\+\s*eyeSpan", js)
        anchor_off = []
        if my and js_ey and abs(int(my.group(1)) - int(js_ey.group(1))) > 8:
            anchor_off.append(f"eye_y fw={my.group(1)} web={js_ey.group(1)}")
        if mm and js_my and abs(int(mm.group(1)) - int(js_my.group(1))) > 8:
            anchor_off.append(f"mouth_y fw={mm.group(1)} web={js_my.group(1)}")
        if mspan and js_span and int(mspan.group(1)) != 64:
            anchor_off.append(f"eyeSpan fw={mspan.group(1)} web=64")
        record("固件锚点与网页参考脸一致（±8px）", not anchor_off and bool(js_ey and js_my and js_span),
               "全部一致" if not anchor_off else f"偏离 {anchor_off}")

    print_summary()
    return 1 if [r for r in rows if not r[1]] else 0


def print_summary() -> None:
    failed = [r for r in rows if not r[1]]
    print(f"\ntotal={len(rows)} pass={len(rows)-len(failed)} fail={len(failed)}")


if __name__ == "__main__":
    sys.exit(main())
