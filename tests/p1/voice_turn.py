"""P3 语音回合 HTTP 接线冒烟：真实 POST /voice_text 起一回合。

pytest 的 Rig 用的是假 sender，覆盖不到 app.py 的真实路由与生命周期。
本脚本对已启动的三件套直连后台 HTTP，验证：
  1. POST /voice_text {"text": ...} → 200 且 {ok:true, turn:int}
  2. 一回合后 turn 恰好 +1
  3. 空白文本不产生回合（turn 不变）
  4. 回合后设备仍在线（装配未破坏设备链路）

用法：py -3.12 tests/p1/voice_turn.py --base http://127.0.0.1:8765
退出码：0 全过；1 有 FAIL。
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

rows: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str) -> None:
    rows.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")


def post_json(url: str, obj: dict, timeout: float = 20.0) -> tuple[int, dict]:
    data = json.dumps(obj).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def get_json(url: str, timeout: float = 10.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    args = ap.parse_args()
    base = args.base.rstrip("/")

    try:
        status, d = post_json(f"{base}/voice_text", {"text": "你好呀，今天心情怎么样"})
    except urllib.error.HTTPError as exc:
        record("语音回合 HTTP 200", False, f"HTTP {exc.code}: {exc.read()[:200]!r}")
        print(f"\ntotal={len(rows)} pass=0 fail={len(rows)}")
        return 1
    record("语音回合 HTTP 200", status == 200, f"status={status}")
    record("返回 {ok, turn}", d.get("ok") is True and isinstance(d.get("turn"), int), str(d))
    turn1 = int(d.get("turn", 0) or 0)
    record("一回合 turn >= 1", turn1 >= 1, f"turn={turn1}")

    # 空白不产生回合
    status2, d2 = post_json(f"{base}/voice_text", {"text": "   \n\t  "})
    record("空白文本不产生回合", status2 == 200 and d2.get("turn") == turn1,
           f"status={status2} turn {turn1} -> {d2.get('turn')}")

    # 第二句真文本应再 +1
    status3, d3 = post_json(f"{base}/voice_text", {"text": "再说一句"})
    turn3 = int(d3.get("turn", 0) or 0)
    record("第二回合再 +1", status3 == 200 and turn3 == turn1 + 1,
           f"turn {turn1} -> {turn3}")

    # 装配未破坏设备链路
    st = get_json(f"{base}/state")
    record("回合后设备仍在线", st.get("mode") in ("online", "safe"),
           f"mode={st.get('mode')}")

    failed = [r for r in rows if not r[1]]
    print(f"\ntotal={len(rows)} pass={len(rows) - len(failed)} fail={len(failed)}")
    print('{"total": %d, "failed": %d}' % (len(rows), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())