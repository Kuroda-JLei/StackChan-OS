"""P0 串口线协议：后台桥到 ESP32 的那一层，必须和 WS 行为一致。"""

import asyncio
import json

import pytest

from simulator import SimServer


@pytest.fixture()
async def server():
    s = await SimServer().start(0, 0)
    yield s
    await s.stop()


async def rpc(reader, writer, payload) -> dict:
    line = payload if isinstance(payload, str) else json.dumps(payload)
    writer.write((line + "\n").encode())
    await writer.drain()
    raw = await asyncio.wait_for(reader.readline(), timeout=2)
    return json.loads(raw)


async def connect_serial(server):
    """串口链路建链后设备先推 hello（与真固件一致，PROTOCOL「连接后首帧」）。"""
    reader, writer = await asyncio.open_connection("127.0.0.1", server.serial_port)
    hello = json.loads(await asyncio.wait_for(reader.readline(), timeout=2))
    assert hello["type"] == "hello" and "caps" in hello
    return reader, writer


async def test_serial_cmd_roundtrip(server):
    reader, writer = await connect_serial(server)
    try:
        resp = await rpc(reader, writer, {"type": "cmd", "id": 1, "yaw": 12.5, "pitch": 3.0})
        assert resp["type"] == "queued"
        assert "rx_t" in resp
        st = await rpc(reader, writer, {"type": "state_req"})
        assert st["type"] == "state"
        assert st["battery"] > 0
    finally:
        writer.close()


async def test_serial_rejects_malformed_and_illegal(server):
    reader, writer = await connect_serial(server)
    try:
        bad = await rpc(reader, writer, "{not json")
        assert bad["code"] == "E_BAD_JSON"

        resp = await rpc(reader, writer, {"type": "cmd", "id": 2, "yaw": 9999, "pitch": 10})
        assert resp["code"] == "E_OUT_OF_RANGE"

        resp = await rpc(reader, writer, {"type": "cmd", "id": 3, "yaw": None, "pitch": 10})
        assert resp["code"] == "E_INVALID_TYPE"

        await asyncio.sleep(0.2)
        assert server.device.state.target_yaw == 0.0
    finally:
        writer.close()


async def test_serial_ping_echo(server):
    reader, writer = await connect_serial(server)
    try:
        resp = await rpc(reader, writer, {"type": "ping", "t": 1234.5})
        assert resp["type"] == "pong" and resp["t"] == 1234.5
    finally:
        writer.close()
