"""StackChan 本地全链路一键启动：模拟器 + 本地后台 + 静态网页。

一条命令起齐 P0/P1/P2 回归所需的三个服务，端口与 README 一致：
  模拟器 WS 8799 / 串口 8766   <- 后台经 TCP 串口链路连它
  本地后台        127.0.0.1:8765
  静态网页        127.0.0.1:8080

用法：
  python tests/dev_up.py                    # 常驻，Ctrl-C 收尾
  python tests/dev_up.py --duration 30      # 30s 后自动收尾（给冒烟测试用）
  python tests/dev_up.py --python python    # 指定带 fastapi/uvicorn/websockets 的解释器

任一步起不来会打印原因并以非 0 退出码结束，不会留下半套服务。
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PORTS = {"sim_ws": 8799, "sim_serial": 8766, "backend": 8765, "web": 8080}


def _port_open(host: str, port: int) -> bool:
    import socket

    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def _wait_port(host: str, port: int, timeout: float, proc: subprocess.Popen) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"子进程提前退出（code {proc.returncode}）")
        if _port_open(host, port):
            return
        time.sleep(0.15)
    raise TimeoutError(f"{host}:{port} 在 {timeout}s 内未就绪")


def _http_ok(url: str, timeout: float = 1.0) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return 200 <= r.status < 300, r.read(4096).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return False, ""


def _wait_health(url: str, timeout: float, proc: subprocess.Popen) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"后台提前退出（code {proc.returncode}）")
        ok, body = _http_ok(url)
        if ok and '"device_connected":true' in body.replace(" ", ""):
            return
        time.sleep(0.2)
    raise TimeoutError(f"{url} 在 {timeout}s 内未就绪（device_connected=true 未达成）")


LOG_DIR = ROOT / "artifacts" / "logs"


def _spawn(python: str, args: list[str], *, cwd: Path, env: dict | None = None,
           name: str = "child") -> subprocess.Popen:
    """启动子服务，输出落到 artifacts/logs/<name>.log，便于定位"子进程意外退出"。"""
    full_env = os.environ.copy()
    full_env["PYTHONUNBUFFERED"] = "1"
    if env:
        full_env.update(env)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / f"{name}.log"
    fh = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen([python, *args], cwd=str(cwd), env=full_env,
                            stdout=fh, stderr=subprocess.STDOUT)
    proc._log_fh = fh  # type: ignore[attr-defined]
    proc._name = name  # type: ignore[attr-defined]
    proc._log_path = log_path  # type: ignore[attr-defined]
    return proc


def main() -> int:
    ap = argparse.ArgumentParser(description="StackChan 本地全链路一键启动")
    ap.add_argument("--python", default=sys.executable,
                    help="启动子服务用的解释器，需装 fastapi/uvicorn/websockets")
    ap.add_argument("--sim-ws-port", type=int, default=DEFAULT_PORTS["sim_ws"])
    ap.add_argument("--sim-serial-port", type=int, default=DEFAULT_PORTS["sim_serial"])
    ap.add_argument("--backend-port", type=int, default=DEFAULT_PORTS["backend"])
    ap.add_argument("--web-port", type=int, default=DEFAULT_PORTS["web"])
    ap.add_argument("--duration", type=float, default=0, help="0 表示常驻")
    args = ap.parse_args()

    children: list[subprocess.Popen] = []

    def stop_children() -> None:
        for p in reversed(children):
            if p.poll() is None:
                p.terminate()
        for p in reversed(children):
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
            try:
                p._log_fh.close()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass

    try:
        sim = _spawn(args.python, [
            str(ROOT / "tests" / "simulator" / "stackchan_sim.py"),
            "--ws-port", str(args.sim_ws_port),
            "--serial-port", str(args.sim_serial_port),
        ], cwd=ROOT, name="sim")
        children.append(sim)
        _wait_port("127.0.0.1", args.sim_serial_port, 15, sim)
        print(f"[up] 模拟器  ws://127.0.0.1:{args.sim_ws_port}  serial tcp://127.0.0.1:{args.sim_serial_port}")

        backend = _spawn(args.python, [
            "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(args.backend_port),
        ], cwd=ROOT / "backend", env={
            "STACKCHAN_LINK": f"tcp:127.0.0.1:{args.sim_serial_port}",
            "STACKCHAN_HOST": "127.0.0.1",
            "STACKCHAN_PORT": str(args.backend_port),
        }, name="backend")
        children.append(backend)
        _wait_health(f"http://127.0.0.1:{args.backend_port}/healthz", 20, backend)
        print(f"[up] 后台    http://127.0.0.1:{args.backend_port}/healthz  ws://127.0.0.1:{args.backend_port}/ws")

        web = _spawn(args.python, [
            "-m", "http.server", str(args.web_port), "--bind", "127.0.0.1",
        ], cwd=ROOT / "web", name="web")
        children.append(web)
        _wait_port("127.0.0.1", args.web_port, 10, web)
        ok, _ = _http_ok(f"http://127.0.0.1:{args.web_port}/")
        if not ok:
            raise RuntimeError("静态网页无法访问")
        print(f"[up] 网页    http://127.0.0.1:{args.web_port}/")
        print(f"[up] 日志目录 {LOG_DIR}")
        print("[up] 全部就绪，Ctrl-C 收尾")

        if args.duration:
            time.sleep(args.duration)
        else:
            while True:
                time.sleep(1)
                for p in children:
                    if p.poll() is not None:
                        raise RuntimeError(
                            f"子进程意外退出：{p._name} code {p.returncode}"  # type: ignore[attr-defined]
                            f"（日志 {p._log_path}）")  # type: ignore[attr-defined]
    except KeyboardInterrupt:
        pass
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] {exc}", file=sys.stderr)
        stop_children()
        return 1
    finally:
        stop_children()
    return 0


def _raise_interrupt(signum, frame):  # noqa: ARG001
    raise KeyboardInterrupt


if __name__ == "__main__":
    # Windows 用 CTRL_BREAK 可让子进程优雅收尾；POSIX 用 SIGINT/SIGTERM
    signal.signal(signal.SIGINT, _raise_interrupt)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _raise_interrupt)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _raise_interrupt)
    sys.exit(main())