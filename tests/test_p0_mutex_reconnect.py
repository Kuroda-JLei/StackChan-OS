"""P0 多客户端互斥 + 断线重连。"""

import asyncio
import time

import pytest

from simulator import DeviceClient, SimServer


@pytest.fixture()
async def server():
    s = await SimServer().start(0, 0)
    yield s
    await s.stop()


async def test_second_client_is_observer(server):
    url = f"ws://127.0.0.1:{server.ws_port}"
    async with DeviceClient(url) as c1:
        assert c1.hello["role"] == "controller"
        async with DeviceClient(url) as c2:
            assert c2.hello["role"] == "observer"
            ok = await c2.cmd(10, 10)
            assert ok["type"] == "error"
            assert ok["code"] == "E_NOT_CONTROLLER"
            # 观察者不得影响真机
            assert await c1.cmd(40, 20) and server.device.state.target_yaw in (0.0, 40.0)
            still = await c2.cmd(50, 50)
            assert still["code"] == "E_NOT_CONTROLLER"


async def test_controller_handover_on_disconnect(server):
    url = f"ws://127.0.0.1:{server.ws_port}"
    c1 = await DeviceClient(url).__aenter__()
    c2 = await DeviceClient(url).__aenter__()
    try:
        assert c1.hello["role"] == "controller"
        await c1.__aexit__()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if server.device.state.controller is not None:
                break
            await asyncio.sleep(0.02)
        assert server.device.state.controller is not None, "主控断开后没有交接"
        resp = await c2.cmd(15, 5)
        assert resp["type"] == "queued", f"接管后仍被拒: {resp}"
    finally:
        await c2.__aexit__()


async def test_reconnect_within_2s(server):
    url = f"ws://127.0.0.1:{server.ws_port}"
    async with DeviceClient(url) as c:
        assert (await c.cmd(10, 10))["type"] == "queued"
    t0 = time.monotonic()
    async with DeviceClient(url) as c2:
        resp = await c2.cmd(20, 10)
        assert resp["type"] == "queued"
        elapsed = time.monotonic() - t0
        assert elapsed < 2.0, f"重连到可控制用了 {elapsed:.2f}s"
        assert c2.hello["role"] == "controller"


async def test_reconnect_after_safe_state_is_controllable(server):
    """超时进安全态后重新连接，必须能立刻恢复控制而不是卡在 safe。"""
    from simulator import HEARTBEAT_TIMEOUT, wait_state

    url = f"ws://127.0.0.1:{server.ws_port}"
    async with DeviceClient(url) as c:
        st = await wait_state(
            c, lambda s: s["mode"] == "safe", timeout=HEARTBEAT_TIMEOUT + 1.5
        )
        assert st["mode"] == "safe"
    async with DeviceClient(url) as c2:
        await c2.cmd(0, 10)
        st = await wait_state(c2, lambda s: s["mode"] == "online", timeout=1.0)
        assert st["mode"] == "online"
