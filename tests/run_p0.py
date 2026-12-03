"""P0 一键实测：起模拟器 → 跑关键链路 → 打印可引用的验收数据。

用法：
    python tests/run_p0.py                # 打本地模拟器
    python tests/run_p0.py --ws ws://192.168.1.9:8765   # 打真机后台
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from simulator import (  # noqa: E402
    CMD_MAX_HZ,
    HEARTBEAT_TIMEOUT,
    SAFE_MARGIN_DEG,
    PITCH_LIMIT,
    YAW_LIMIT,
    DeviceClient,
    SimServer,
    wait_state,
)


def pct(samples: list[float], q: float) -> float:
    if not samples:
        return float("nan")
    s = sorted(samples)
    idx = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[idx]


def line(ok: bool, name: str, detail: str, hard: bool = True) -> dict:
    tag = "PASS" if ok else ("FAIL" if hard else "WARN")
    print(f"[{tag}] {name}: {detail}", flush=True)
    return {"item": name, "pass": ok, "hard": hard, "detail": detail}


async def run(ws: str | None) -> int:
    results: list[dict] = []
    server = None
    if ws is None:
        server = await SimServer().start(0, 0)
        ws = f"ws://127.0.0.1:{server.ws_port}"

    try:
        async with DeviceClient(ws) as c:
            hello = c.hello
            results.append(line(True, "握手", f"fw={hello['fw']} role={hello['role']}"))

            # 1. 非法输入拒收
            bad_cases = [(YAW_LIMIT[0] - 1, "E_OUT_OF_RANGE"), (YAW_LIMIT[1] + 1, "E_OUT_OF_RANGE"),
                         (9999, "E_OUT_OF_RANGE"), (float("nan"), "E_NOT_FINITE"),
                         (None, "E_INVALID_TYPE")]
            rejections = []
            for i, (val, code) in enumerate(bad_cases):
                r = await c.cmd(val, 10, cmd_id=f"bad{i}")
                rejections.append(r.get("code") == code)
            results.append(line(all(rejections), "非法角度拒收", f"{sum(rejections)}/{len(bad_cases)} 符合预期"))

            # 2. 安全余量
            await c.cmd(YAW_LIMIT[1], PITCH_LIMIT[1], cmd_id="max")
            st = await wait_state(c, lambda s: s["target_yaw"] > 0, timeout=2)
            hi_yaw, hi_pitch = YAW_LIMIT[1] - SAFE_MARGIN_DEG, PITCH_LIMIT[1] - SAFE_MARGIN_DEG
            ok = abs(st["target_yaw"] - hi_yaw) < 0.01 and abs(st["target_pitch"] - hi_pitch) < 0.01
            results.append(line(ok, "安全限位夹紧", f"目标 ({st['target_yaw']:.1f}, {st['target_pitch']:.1f})，上限 ({hi_yaw}, {hi_pitch})"))

            # 3. 延迟（ping 回读）
            # RTT 由客户端自己掐表，不依赖设备时钟（真机上两边时钟根本不同源）
            lat: list[float] = []
            for _ in range(300):
                t = time.perf_counter()
                await c.send_raw({"type": "ping", "t": t})
                await c._wait_resp(t)
                lat.append((time.perf_counter() - t) * 1000)
            results.append(line(pct(lat, 0.95) < 100, "延迟 P95 <100ms",
                                f"P50={pct(lat, .5):.2f}ms P95={pct(lat, .95):.2f}ms max={max(lat):.2f}ms"))

            # 4. 洪泛：按验收口径 200Hz 节拍灌入（忙等节拍，避开 Windows 15.6ms 粒度）
            period = 1 / 200
            t0 = time.perf_counter()
            i = 0
            last_yaw = 0.0
            while time.perf_counter() - t0 < 2.0:
                i += 1
                deadline = t0 + i * period
                while time.perf_counter() < deadline:
                    pass
                last_yaw = -40.0 + (i % 80)
                await c.send_raw({"type": "cmd", "id": i, "yaw": last_yaw, "pitch": 30})
                await asyncio.sleep(0)
            elapsed = time.perf_counter() - t0
            sent = i
            t_ping = time.perf_counter()
            await c.send_raw({"type": "ping", "t": t_ping})
            await c._wait_resp(t_ping, timeout=2)
            flood_rtt = (time.perf_counter() - t_ping) * 1000

            st = await wait_state(
                c, lambda s: abs(s.get("target_yaw", 1e9) - last_yaw) < 0.01, timeout=2
            )
            applied_hz = (server.device.stats.commands_applied / elapsed) if server else 0.0
            results.append(line(
                flood_rtt < 100 and abs(st["target_yaw"] - last_yaw) < 0.01,
                "200Hz 洪泛不积压",
                f"实发={sent/elapsed:.0f}Hz 洪泛后 RTT={flood_rtt:.1f}ms 末值已执行 yaw={last_yaw:.1f}"
                + (f"，模拟器执行={applied_hz:.1f}Hz" if server else ""),
            ))

            # 4b. 裸洪泛（客户端不限速）：考察后台有没有合并/保护，只告警不判死
            t0 = time.perf_counter()
            n = 0
            while time.perf_counter() - t0 < 0.5:
                n += 1
                await c.send_raw({"type": "cmd", "id": n, "yaw": 0.0, "pitch": 30})
                await asyncio.sleep(0)
            raw_hz = n / (time.perf_counter() - t0)
            t_ping = time.perf_counter()
            await c.send_raw({"type": "ping", "t": t_ping})
            try:
                await c._wait_resp(t_ping, timeout=1)
                raw_rtt = (time.perf_counter() - t_ping) * 1000
            except TimeoutError:
                raw_rtt = float("inf")
            results.append(line(
                raw_rtt < 100,
                "客户端裸洪泛保护",
                f"不限速灌入 {raw_hz:.0f}Hz 后 RTT={raw_rtt:.1f}ms（后台若无合并会涨到几百 ms）",
                hard=False,
            ))

            # 5. 心跳超时（真后台同样适用：设备端 3.5s 没收到 cmd/ping 就必须进 safe）
            st = await wait_state(c, lambda s: s["mode"] == "safe", timeout=HEARTBEAT_TIMEOUT + 2)
            hold = abs(st["yaw"] - st["target_yaw"]) < 0.5
            results.append(line(hold, "心跳超时进安全态",
                                f"{HEARTBEAT_TIMEOUT}s 后 mode=safe，保持姿态={hold}"))
            await c.ping()
            st = await wait_state(c, lambda s: s["mode"] == "online", timeout=3)
            results.append(line(True, "心跳恢复", "回到 online"))

        # 6. 重连
        t0 = time.monotonic()
        async with DeviceClient(ws) as c2:
            r = await c2.cmd(0, 10, cmd_id="re")
            dt = time.monotonic() - t0
            results.append(line(r["type"] == "queued" and dt < 2.0, "断线重连 <2s", f"{dt*1000:.0f}ms"))

        # 7. 互斥
        async with DeviceClient(ws) as a:
            async with DeviceClient(ws) as b:
                r = await b.cmd(10, 10, cmd_id="obs")
                results.append(line(r.get("code") == "E_NOT_CONTROLLER", "双客户端互斥",
                                    f"第二连接 role={b.hello['role']} 指令={r.get('code')}"))
    finally:
        if server is not None:
            await server.stop()

    failed = [r for r in results if not r["pass"] and r.get("hard", True)]
    print(json.dumps({"total": len(results), "failed": len(failed)}, ensure_ascii=False))
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ws", default=None)
    args = ap.parse_args()
    return asyncio.run(run(args.ws))


if __name__ == "__main__":
    raise SystemExit(main())
