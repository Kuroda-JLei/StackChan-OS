"""测试端 WS 客户端：跑用例时用它连模拟器或真机后台。"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import websockets


class DeviceClient:
    def __init__(self, url: str) -> None:
        self.url = url
        self.ws = None
        self.hello: dict[str, Any] = {}
        self.states: list[dict] = []
        self.acks: dict[Any, dict] = {}
        self.errors: list[dict] = []
        self._reader: asyncio.Task | None = None
        self._got_hello = asyncio.Event()

    async def __aenter__(self) -> "DeviceClient":
        self.ws = await websockets.connect(self.url, open_timeout=5)
        self._reader = asyncio.create_task(self._read())
        await asyncio.wait_for(self._got_hello.wait(), timeout=5)
        return self

    async def __aexit__(self, *exc) -> None:
        if self._reader:
            self._reader.cancel()
        if self.ws:
            await self.ws.close()

    async def _read(self) -> None:
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                kind = msg.get("type")
                if kind == "hello":
                    self.hello = msg
                    self._got_hello.set()
                elif kind == "state":
                    self.states.append(msg)
                elif kind in ("queued",):
                    self.acks[msg.get("id")] = msg
                elif kind == "error":
                    self.errors.append(msg)
                elif kind == "pong":
                    self.acks[msg.get("t")] = msg
        except Exception:
            pass

    async def send_raw(self, payload: Any) -> None:
        await self.ws.send(payload if isinstance(payload, str) else json.dumps(payload))

    async def cmd(self, yaw: Any, pitch: Any, cmd_id: Any = None) -> dict:
        """发一帧指令并等它的响应（queued 或 error）。"""
        cid = cmd_id if cmd_id is not None else time.monotonic_ns()
        await self.send_raw({"type": "cmd", "id": cid, "yaw": yaw, "pitch": pitch})
        return await self._wait_resp(cid)

    async def ping(self) -> dict:
        t = time.monotonic()
        await self.send_raw({"type": "ping", "t": t})
        return await self._wait_resp(t)

    async def _wait_resp(self, key: Any, timeout: float = 2.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if key in self.acks:
                return self.acks.pop(key)
            for i, err in enumerate(self.errors):
                if err.get("id") == key:
                    return self.errors.pop(i)
            await asyncio.sleep(0.002)
        raise TimeoutError(f"no response for {key!r}")

    def last_state(self) -> dict:
        return self.states[-1] if self.states else {}


async def wait_state(client: DeviceClient, pred, timeout: float = 4.0) -> dict:
    """等到某条 state 满足条件。"""
    deadline = time.monotonic() + timeout
    seen = 0
    while time.monotonic() < deadline:
        while seen < len(client.states):
            st = client.states[seen]
            seen += 1
            if pred(st):
                return st
        await asyncio.sleep(0.005)
    raise TimeoutError("state predicate not met")
