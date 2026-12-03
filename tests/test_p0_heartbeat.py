"""P0 心跳与安全态：3.5s 无心跳进安全态，持续心跳不得误判。"""

import asyncio
import time

import pytest

from simulator import HEARTBEAT_TIMEOUT, DeviceClient, SimServer, wait_state


@pytest.fixture()
async def server():
    s = await SimServer().start(0, 0)
    yield s
    await s.stop()


async def test_silent_client_goes_safe_within_timeout(server):
    async with DeviceClient(f"ws://127.0.0.1:{server.ws_port}") as c:
        await c.cmd(20, 10)
        await asyncio.sleep(0.2)
        assert 0 < server.device.state.yaw <= 20

        t0 = time.monotonic()
        st = await wait_state(c, lambda s: s["mode"] == "safe", timeout=HEARTBEAT_TIMEOUT + 1.5)
        elapsed = time.monotonic() - t0
        assert st["mode"] == "safe"
        assert elapsed <= HEARTBEAT_TIMEOUT + 1.0, f"超时判定用了 {elapsed:.2f}s"
        # 安全态必须是"保持"，不许自己甩回中位
        assert abs(st["target_yaw"] - st["yaw"]) < 0.5
        assert server.device.stats.safe_entries == 1


async def test_heartbeat_prevents_false_timeout(server):
    async with DeviceClient(f"ws://127.0.0.1:{server.ws_port}") as c:
        t0 = time.monotonic()
        while time.monotonic() - t0 < HEARTBEAT_TIMEOUT + 1.5:
            await c.ping()
            await asyncio.sleep(0.5)
        await asyncio.sleep(0.2)
        assert server.device.state.mode == "online"
        assert server.device.stats.safe_entries == 0


async def test_recovers_online_after_safe(server):
    async with DeviceClient(f"ws://127.0.0.1:{server.ws_port}") as c:
        await wait_state(c, lambda s: s["mode"] == "safe", timeout=HEARTBEAT_TIMEOUT + 1.5)
        t0 = time.monotonic()
        ok = await c.cmd(30, 20)
        assert ok["type"] == "queued"
        st = await wait_state(c, lambda s: s["mode"] == "online", timeout=1.0)
        assert st["mode"] == "online"
        assert time.monotonic() - t0 < 1.0


async def test_ping_echo_carries_timestamp(server):
    """延迟测量依赖 ping.t 原样回传，丢了就没法算延迟。"""
    async with DeviceClient(f"ws://127.0.0.1:{server.ws_port}") as c:
        t = time.monotonic()
        await c.send_raw({"type": "ping", "t": t})
        resp = await c._wait_resp(t)
        assert resp["type"] == "pong"
        assert abs(resp["t"] - t) < 1e-9
        assert resp["rx_t"] >= resp["t"]
