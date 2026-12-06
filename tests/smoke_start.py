"""一键启动脚本（tests/dev_up.py）的冒烟测试。

拉起三合一启动脚本，确认模拟器 / 后台 / 网页三端在时限内就绪，再通过后台 WS
跑一次 P2 往返（rgb preset + emotion），最后优雅收尾。退出码 0 = PASS。

用法：python tests/smoke_start.py
      python tests/smoke_start.py --python python   # 指定带依赖的解释器
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "artifacts" / "logs" / "dev-up-smoke.log"
PORTS = {"sim_ws": 8811, "sim_serial": 8776, "backend": 8777, "web": 8091}


def _http_ok(url: str, timeout: float = 1.0) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return 200 <= r.status < 300, r.read(8192).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return False, ""


def _wait(pred, timeout: float, desc: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(0.2)
    raise TimeoutError(desc)


async def _recv(ws, pred, timeout):
    while True:
        raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
        msg = json.loads(raw)
        if pred(msg):
            return msg


async def _ws_p2_roundtrip(port: int) -> None:
    import websockets

    uri = f"ws://127.0.0.1:{port}/ws"
    async with websockets.connect(uri, open_timeout=5) as ws:
        hello = await _recv(ws, lambda m: m.get("type") == "hello", 5)
        assert hello["type"] == "hello", hello
        await ws.send(json.dumps({"type": "rgb", "preset": 3}))
        st = await _recv(ws, lambda m: m.get("type") == "state" and m.get("rgb_preset") == 3, 5)
        assert st["rgb_preset"] == 3 and st.get("rgb_mode") == "manual", st
        # 锁定后表情联动不得改动用户选择
        await ws.send(json.dumps({"type": "emotion", "name": "sad"}))
        st = await _recv(ws, lambda m: m.get("type") == "state" and m.get("emotion") == "sad", 5)
        assert st["rgb_preset"] == 3, st
        # 显式回跟随情绪后才恢复联动
        await ws.send(json.dumps({"type": "rgb", "mode": "follow"}))
        st = await _recv(ws, lambda m: m.get("type") == "state" and m.get("rgb_mode") == "follow", 5)
        assert st["rgb_preset"] == 4, st


def _stop_tree(proc: subprocess.Popen) -> None:
    try:
        if hasattr(signal, "CTRL_BREAK_EVENT"):
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.terminate()
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.wait(timeout=8)
        return
    except subprocess.TimeoutExpired:
        pass
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="一键启动脚本冒烟")
    ap.add_argument("--python", default=sys.executable, help="跑子服务所用的解释器")
    args = ap.parse_args()

    LOG.parent.mkdir(parents=True, exist_ok=True)
    log = open(LOG, "w", encoding="utf-8")
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen([
        sys.executable, str(ROOT / "tests" / "dev_up.py"),
        "--python", args.python,
        "--sim-ws-port", str(PORTS["sim_ws"]),
        "--sim-serial-port", str(PORTS["sim_serial"]),
        "--backend-port", str(PORTS["backend"]),
        "--web-port", str(PORTS["web"]),
        "--duration", "60",
    ], cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT, creationflags=creationflags,
        # 夜间档会把灯效强制到 preset 5（stackchan_sim.py 的 night 分支），本冒烟断言
        # sad→4 就会随挂钟时间随机变红；固定关闭夜间窗口，让门禁与时间无关。
        env={**os.environ, "STACKCHAN_NIGHT_DISABLE": "1"})

    checks: list[tuple[str, bool, str]] = []

    def record(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, ok, detail))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")

    try:
        try:
            _wait(lambda: _http_ok(f"http://127.0.0.1:{PORTS['backend']}/healthz")[0]
                  and '"device_connected":true' in _http_ok(f"http://127.0.0.1:{PORTS['backend']}/healthz")[1].replace(" ", ""),
                  25, "后台 /healthz 未就绪")
            record("后台就绪且设备已连", True)
        except Exception as exc:  # noqa: BLE001
            record("后台就绪且设备已连", False, str(exc))

        # dev_up 的启动顺序是 模拟器 → 后台 → 网页，网页最后才起来；这里必须等
        # 它就绪（后台健康不代表网页已在监听），否则会必现假失败。
        try:
            _wait(lambda: _http_ok(f"http://127.0.0.1:{PORTS['web']}/")[0]
                  and "StackChan" in _http_ok(f"http://127.0.0.1:{PORTS['web']}/")[1],
                  20, "静态网页未就绪")
            body = _http_ok(f"http://127.0.0.1:{PORTS['web']}/")[1]
            record("静态网页可访问", True, f"HTTP body {len(body)}B")
        except Exception as exc:  # noqa: BLE001
            record("静态网页可访问", False, str(exc))

        try:
            asyncio.run(_ws_p2_roundtrip(PORTS["backend"]))
            record("后台 WS P2 往返 (rgb+emotion)", True)
        except Exception as exc:  # noqa: BLE001
            record("后台 WS P2 往返 (rgb+emotion)", False, str(exc))
    finally:
        _stop_tree(proc)
        log.close()

    failed = [c for c in checks if not c[1]]
    print(json.dumps({"total": len(checks), "failed": len(failed), "log": str(LOG)}))
    if failed:
        print("--- dev_up log tail ---")
        try:
            print("\n".join(LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]))
        except Exception:  # noqa: BLE001
            pass
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())