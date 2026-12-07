"""P1/P2 全链路回归一键跑。

起一套本地三件套（模拟器 + 后台 + 静态网页）→ 桌面点击回归 → iPhone 触控点击回归
→ P1 体感/离线/反向检查 → 设备情绪联调 → 三张比对截图 → 收尾。
全部走真 Chrome（CDP），不依赖人工。

用法：
  py -3.12 tests/run_regression.py                 # 全跑
  py -3.12 tests/run_regression.py --skip p1,shots # 只跑点击回归
  py -3.12 tests/run_regression.py --python <py> --node <node>

端口默认 8799/8766/8765/8080；被占用时自动 +1 找空位，并在输出里写明实际端口。
退出码 0 = 全部 PASS；1 = 有 FAIL；2 = 环境没起来。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / "artifacts" / "logs"
# 每次运行独立的日志前缀：多套三件套/多用户并发跑回归时，固定名 reg-*.log 会互相
# 截断（曾导致排错时看到的是别人进程的日志）。带上启动时刻 + 本进程 PID 即可隔离。
RUN_TAG = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
DEFAULT_PORTS = {"sim_ws": 8799, "sim_serial": 8766, "backend": 8765, "web": 8080}

try:  # 统一 UTF-8，避免 Windows 控制台 cp936 把中文/度数符号写坏
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            return True
    except OSError:
        return False


def _pick_port(start: int, taken: set[int]) -> int:
    port = start
    while port in taken or _port_open(port):
        port += 1
        if port > start + 200:
            raise RuntimeError(f"从 {start} 起找不到空闲端口")
    taken.add(port)
    return port


def _spawn(python: str, args: list[str], cwd: Path, name: str) -> subprocess.Popen:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fh = open(LOG_DIR / f"reg-{RUN_TAG}-{name}.log", "w", encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    if name == "backend":
        env["STACKCHAN_LINK"] = f"tcp:127.0.0.1:{SERIAL_PORT}"
        # 确定性：固定为「白天」，关闭深夜间调度。否则在本地 23:00–07:00 跑回归时，
        # backend 的 night_schedule 会给设备下发 config night=True，设备进入夜间档
        # （降背光等），状态与截图会随跑的时刻漂移；idle→sleepy 已按 2026-12-07 裁决删除。
        # night 窗口逻辑本身由 tests/test_p2_night_schedule.py 单独覆盖，不受此处影响。
        env["STACKCHAN_NIGHT_START"] = "0"
        env["STACKCHAN_NIGHT_END"] = "0"
    proc = subprocess.Popen([python, *args], cwd=str(cwd), env=env,
                            stdout=fh, stderr=subprocess.STDOUT)
    proc._log_fh = fh  # type: ignore[attr-defined]
    proc._log_path = LOG_DIR / f"reg-{RUN_TAG}-{name}.log"  # type: ignore[attr-defined]
    return proc


def _http(url: str, timeout: float = 1.5) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return 200 <= r.status < 300, r.read(65536).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return False, ""


def _wait(pred, timeout: float, desc: str, procs: list[subprocess.Popen]) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for p in procs:
            if p.poll() is not None:
                raise RuntimeError(f"{desc}：子进程提前退出 code {p.returncode}（{p._log_path}）")  # type: ignore[attr-defined]
        if pred():
            return
        time.sleep(0.2)
    raise TimeoutError(f"{desc}：{timeout}s 内未就绪")


def _run_node(node: str, args: list[str], label: str) -> tuple[int, str]:
    print(f"\n===== {label} =====", flush=True)
    proc = subprocess.run([node, *args], cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=600)
    out = (proc.stdout or "") + (proc.stderr or "")
    print(out.rstrip(), flush=True)
    return proc.returncode, out


def _parse_summary(out: str) -> dict:
    found = SUMMARY_RE.findall(out)
    if not found:
        return {"total": 0, "failed": 1}
    try:
        return json.loads(found[-1])
    except Exception:  # noqa: BLE001
        return {"total": 0, "failed": 1}


SUMMARY_RE = re.compile(r'\{"total":\s*\d+,\s*"failed":\s*\d+[^}]*\}')


def main() -> int:
    global SERIAL_PORT
    ap = argparse.ArgumentParser(description="P1/P2 全链路回归一键跑")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--node", default="node")
    ap.add_argument("--skip", default="", help="逗号分隔：desktop,mobile,p1,emotion,voice,journey,aesthetic,fw-aesthetic,shots")
    ap.add_argument("--out", default="artifacts/shots")
    ap.add_argument("--sim-ws-port", type=int, default=DEFAULT_PORTS["sim_ws"])
    ap.add_argument("--sim-serial-port", type=int, default=DEFAULT_PORTS["sim_serial"])
    ap.add_argument("--backend-port", type=int, default=DEFAULT_PORTS["backend"])
    ap.add_argument("--web-port", type=int, default=DEFAULT_PORTS["web"])
    args = ap.parse_args()

    skip = {s.strip() for s in args.skip.split(",") if s.strip()}
    taken: set[int] = set()
    sim_ws = _pick_port(args.sim_ws_port, taken)
    SERIAL_PORT = _pick_port(args.sim_serial_port, taken)
    backend = _pick_port(args.backend_port, taken)
    web = _pick_port(args.web_port, taken)

    base = f"http://127.0.0.1:{web}"
    ws = f"ws://127.0.0.1:{backend}/ws"
    page_url = f"{base}/?test=1&ws={ws}"

    print(f"[ports] sim_ws={sim_ws} serial={SERIAL_PORT} backend={backend} web={web}")
    print(f"[url]   {page_url}")

    procs: list[subprocess.Popen] = []

    def stop_all() -> None:
        for p in reversed(procs):
            if p.poll() is None:
                p.terminate()
        for p in reversed(procs):
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
            try:
                p._log_fh.close()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass

    results: dict[str, dict] = {}
    try:
        sim = _spawn(args.python, [
            str(ROOT / "tests" / "simulator" / "stackchan_sim.py"),
            "--ws-port", str(sim_ws), "--serial-port", str(SERIAL_PORT),
        ], ROOT, "sim")
        procs.append(sim)
        _wait(lambda: _port_open(SERIAL_PORT), 20, "模拟器串口", procs)

        be = _spawn(args.python, [
            "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(backend),
        ], ROOT / "backend", "backend")
        procs.append(be)
        _wait(lambda: '"device_connected":true' in _http(f"http://127.0.0.1:{backend}/healthz")[1].replace(" ", ""),
              25, "后台健康检查", procs)

        wb = _spawn(args.python, [
            "-m", "http.server", str(web), "--bind", "127.0.0.1",
        ], ROOT / "web", "web")
        procs.append(wb)
        _wait(lambda: _http(base + "/")[0], 15, "静态网页", procs)
        print("[ready] 三件套已就绪")

        if "desktop" not in skip:
            code, out = _run_node(args.node, [
                # 设备侧断言（recordDevice）只有给了 --state 才跑；不给就等于把「UI 点了但设备
                # 没收到」整类问题放绿（2026-12-07 实证：7 条设备侧断言在自动回归里从未执行）。
                "tests/p1/click_regression.js", "--url", page_url, "--port", "9410",
                "--state", f"http://127.0.0.1:{backend}/state",
            ], "桌面点击回归")
            results["desktop"] = _parse_summary(out)

        if "mobile" not in skip:
            code, out = _run_node(args.node, [
                "tests/p1/click_regression.js", "--url", page_url, "--port", "9411", "--mobile",
                "--state", f"http://127.0.0.1:{backend}/state",
            ], "iPhone 390x844 触控点击回归")
            results["mobile"] = _parse_summary(out)

        if "p1" not in skip:
            # P1 检查的是摇杆，而摇杆只在操控视图存在（默认聊天视图没有摇杆，rect 宽高为 0、
            # canPreview() 恒假，拖拽一帧都发不出去）。2026-12-07 实证：用 page_url 直跑必红。
            p1_url = f"{base}/?test=1&view=control&ws={ws}"
            code, out = _run_node(args.node, [
                "tests/p1/run_p1.js", "--url", p1_url, "--port", "9412",
            ], "P1 体感 / 离线 / 反向")
            results["p1"] = _parse_summary(out)

        if "emotion" not in skip:
            # 设备侧 emotion 必须被前端同步且不抛异常；默认等满 45s 余量
            # （2026-12-07 老板裁决「不要睡眠功能」：空闲不再自动转 sleepy，本步不再等 sleepy）
            code, out = _run_node(args.node, [
                "tests/p1/check_emotion_sync.mjs", "--url", page_url,
                "--state", f"http://127.0.0.1:{backend}/state", "--port", "9414",
            ], "设备情绪联调")
            results["emotion"] = _parse_summary(out)

        # 端到端用户旅程：桌面 + iPhone 各跑一遍完整真实操作流
        for label, extra, port in (
            ("journey-desktop", [], "9415"),
            ("journey-mobile", ["--mobile"], "9416"),
        ):
            if label in skip or "journey" in skip:
                continue
            view_name = "iPhone 390x844" if extra else "桌面"
            code, out = _run_node(args.node, [
                "tests/p1/user_journey.js", "--url", page_url,
                "--sim-ws", f"ws://127.0.0.1:{sim_ws}",
                "--state", f"http://127.0.0.1:{backend}/state",
                "--port", port, *extra,
            ], f"端到端用户旅程 · {view_name}")
            results[label] = _parse_summary(out)

        if "aesthetic" not in skip:
            # 机身 320x240 屏审美三条红线：去状态栏 / 表情占比 / 锐利灵动
            code, out = _run_node(args.node, [
                "tests/p1/screen_audit.js", "--url", f"{base}/screen.html", "--port", "9417",
            ], "机身屏审美红线（去状态栏/占比/锐利）")
            results["aesthetic"] = _parse_summary(out)

        if "fw-aesthetic" not in skip and "aesthetic" not in skip:
            # 固件侧同三条红线的源码级门禁（render_face 不得常驻状态/双眼占比/无模糊）
            print("\n===== 固件屏审美红线（display.cpp 静态） =====", flush=True)
            proc = subprocess.run(
                [args.python, "tests/p1/fw_display_audit.py"], cwd=str(ROOT),
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
            )
            out = (proc.stdout or "") + (proc.stderr or "")
            print(out.rstrip(), flush=True)
            m = re.search(r"total=(\d+) pass=(\d+) fail=(\d+)", out)
            results["fw-aesthetic"] = (
                {"total": int(m.group(1)), "failed": int(m.group(3))} if m else {"total": 0, "failed": 1}
            )

        if "shots" not in skip:
            code, out = _run_node(args.node, [
                "tests/p1/capture.js", "--url", page_url, "--screen-url", f"{base}/screen.html",
                "--out", args.out, "--port", "9413",
            ], "截图留档")
            results["shots"] = {"total": 3, "failed": 0 if "count" in out else 1}

        if "voice" not in skip:
            # P3 语音回合真实 HTTP 接线：POST /voice_text 起回合 + 空白不触发。
            # 放最后：离线兜底 emotion=sleepy 会改设备状态，避免污染前面的旅程用例。
            print("\n===== 语音回合 HTTP 接线 =====", flush=True)
            proc = subprocess.run(
                [args.python, "tests/p1/voice_turn.py", "--base", f"http://127.0.0.1:{backend}"],
                cwd=str(ROOT), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=180,
            )
            out = (proc.stdout or "") + (proc.stderr or "")
            print(out.rstrip(), flush=True)
            results["voice"] = _parse_summary(out)

        print("\n===== 汇总 =====")
        bad = 0
        for name, r in results.items():
            failed = int(r.get("failed", 1))
            # SKIP/NOT_READY 不算通过：run_p1.js 会报 notReady，只数 failed 会把
            # 「页面没暴露契约」当成全绿放过去（2026-12-07 实证：死钩子就是这么藏住的）。
            not_ready = int(r.get("notReady", 0))
            bad += failed + not_ready
            print(f"{name:16s} total={r.get('total')} failed={failed} notReady={not_ready}")
        return 0 if bad == 0 else 1
    except Exception as exc:  # noqa: BLE001
        print(f"\n[FAIL] {exc}", flush=True)
        return 2
    finally:
        stop_all()


SERIAL_PORT = DEFAULT_PORTS["sim_serial"]

if __name__ == "__main__":
    sys.exit(main())