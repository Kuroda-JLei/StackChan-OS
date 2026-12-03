"""P0 端到端延迟实测：P95 必须 <100ms（同机基线，真机同网段另测）。"""

import asyncio
import os
import statistics
import time

import pytest

from simulator import DeviceClient, SimServer

LATENCY_BUDGET_MS = 100.0


def p95(samples: list[float]) -> float:
    return statistics.quantiles(samples, n=20)[18]


@pytest.fixture()
async def server():
    s = await SimServer().start(0, 0)
    yield s
    await s.stop()


async def test_ping_latency_p95(server):
    async with DeviceClient(f"ws://127.0.0.1:{server.ws_port}") as c:
        samples: list[float] = []
        for _ in range(300):
            t = time.perf_counter()
            await c.send_raw({"type": "ping", "t": t})
            await c._wait_resp(t)
            # 客户端自己掐 RTT，真机上两边时钟不同源，不能拿设备时间相减
            samples.append((time.perf_counter() - t) * 1000)
            await asyncio.sleep(0.002)
        samples.sort()
        assert p95(samples) < LATENCY_BUDGET_MS, (
            f"P95={p95(samples):.1f}ms 超预算, 最大 {samples[-1]:.1f}ms"
        )
        assert statistics.median(samples) < 20, "本机基线不应超过 20ms"


async def test_cmd_ack_latency_p95(server):
    """指令链路：发出 → 收到 queued 的时间。"""
    async with DeviceClient(f"ws://127.0.0.1:{server.ws_port}") as c:
        samples: list[float] = []
        for i in range(200):
            t = time.monotonic()
            ok = await c.cmd(5.0, 5.0, cmd_id=i)
            samples.append((time.monotonic() - t) * 1000)
            assert ok["type"] == "queued"
        samples.sort()
        assert p95(samples) < LATENCY_BUDGET_MS, f"指令 ack P95={p95(samples):.1f}ms"


@pytest.mark.slow
async def test_no_backlog_over_30s_stream(server):
    """30 秒持续 100Hz 指令，延迟不许随时间漂移。默认跳过，STACKCHAN_SLOW=1 时跑。"""
    if not os.environ.get("STACKCHAN_SLOW"):
        pytest.skip("长跑用例，设置 STACKCHAN_SLOW=1 执行")
    async with DeviceClient(f"ws://127.0.0.1:{server.ws_port}") as c:
        early: list[float] = []
        late: list[float] = []
        t_end = time.monotonic() + 30
        i = 0
        while time.monotonic() < t_end:
            i += 1
            t = time.monotonic()
            await c.send_raw({"type": "cmd", "id": i, "yaw": 0, "pitch": 10})
            if i % 5 == 0:
                await c._wait_resp(i, timeout=2)
                dt = (time.monotonic() - t) * 1000
                (early if i < 100 else late).append(dt)
            await asyncio.sleep(0.01)
        assert late, "没有采到后段样本"
        assert p95(late) < LATENCY_BUDGET_MS
        if early:
            assert p95(late) < p95(early) * 3 + 5, "延迟随运行时间明显漂移"
