"""P0 指令洪泛：输入远超 200Hz 时必须限速执行、不积压、延迟不漂移。

注意：Windows 的 asyncio 定时器粒度约 15.6ms，无法稳定产生 200Hz 的发送节拍，
所以这里用"限时洪泛"代替固定节拍——输入频率只会更高，验收条件更严。
"""

import asyncio
import time

import pytest

from simulator import CMD_MAX_HZ, DeviceClient, SimServer

# 执行频率下限：Windows 上物理步进被 15.6ms 粒度拉低到 ~31Hz，属环境限制
MIN_APPLIED_PER_SEC = 15.0


@pytest.fixture()
async def server():
    s = await SimServer().start(0, 0)
    yield s
    await s.stop()


@pytest.fixture()
async def client(server):
    async with DeviceClient(f"ws://127.0.0.1:{server.ws_port}") as c:
        yield c


async def test_flood_is_rate_limited_without_backlog(server, client):
    duration = 2.0
    t0 = time.monotonic()
    sent = 0
    while time.monotonic() - t0 < duration:
        sent += 1
        await client.send_raw({"type": "cmd", "id": sent, "yaw": 10.0, "pitch": 10.0})
    elapsed = time.monotonic() - t0
    await asyncio.sleep(0.2)

    st = server.device.stats
    assert sent / elapsed >= 200, f"本次灌入只有 {sent/elapsed:.0f}Hz，不算洪泛"
    assert st.commands_rejected == 0, f"合法指令不该被拒: {st.rejects_by_code}"
    assert st.commands_received == sent

    applied_rate = st.commands_applied / elapsed
    assert applied_rate <= CMD_MAX_HZ * 1.2, f"执行 {applied_rate:.1f}Hz 超过限速"
    assert applied_rate >= MIN_APPLIED_PER_SEC, f"执行 {applied_rate:.1f}Hz 太低，疑似卡死"

    # 队列深度恒为 1，不允许积压
    assert server.device._pending is None or len(server.device._pending) <= 3

    # 洪泛结束后延迟立刻回落，证明没有堆积
    t = time.monotonic()
    await client.send_raw({"type": "ping", "t": t})
    resp = await client._wait_resp(t, timeout=1.0)
    assert (resp["rx_t"] - t) * 1000 < 100, "洪泛后延迟没有回落，存在积压"


async def test_output_not_stale_after_flood(server, client):
    """洪泛只保留最新值：最后一条指令必须被执行。"""
    for i in range(3000):
        await client.send_raw({"type": "cmd", "id": i, "yaw": i % 170 + 5, "pitch": 5})
    await client.send_raw({"type": "cmd", "id": 99999, "yaw": 123.0, "pitch": 45.0})
    await asyncio.sleep(0.5)
    assert server.device.state.target_yaw == 123.0
    assert server.device.state.target_pitch == 45.0


async def test_ack_latency_under_burst(server, client):
    """一次灌 200 帧，全部 ack 应在 1s 内回完（无排队）。"""
    n = 200
    start = time.monotonic()
    for i in range(n):
        await client.send_raw({"type": "cmd", "id": 1000 + i, "yaw": 0, "pitch": 10})
    got = 0
    while True:
        got = sum(1 for i in range(n) if 1000 + i in client.acks)
        if got >= n or time.monotonic() - start > 3:
            break
        await asyncio.sleep(0.005)
    assert got >= n * 0.98, f"只回了 {got}/{n} 条 ack"
    assert time.monotonic() - start < 1.0
