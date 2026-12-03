"""StackChan-OS local control backend.

Bridges a browser WebSocket (`/ws`) to the robot over USB serial or Wi-Fi TCP.
The device speaks newline-delimited JSON; this service enforces a single
controller (all other clients are observers) and relays state/heartbeat frames.
See tests/PROTOCOL.md for the contract.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from device_link import ManagedLink

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("stackchan.app")

DEFAULT_LIMITS = {"yaw": [-128.0, 128.0], "pitch": [3.0, 87.0], "safe_margin": 5.0}
DEVICE_SPEC = os.environ.get("STACKCHAN_LINK", "serial:COM3")


class Hub:
    def __init__(self, link: ManagedLink):
        self.link = link
        self.clients: set[WebSocket] = set()
        self.controller: Optional[WebSocket] = None
        self.device_hello: dict = {}
        self.last_state: Optional[dict] = None
        self.lock = asyncio.Lock()

    def make_hello(self, role: str) -> dict:
        base = self.device_hello or {}
        return {
            "type": "hello",
            "fw": base.get("fw", "0.1.0"),
            "role": role,
            "limits": base.get("limits", DEFAULT_LIMITS),
            "cmd_max_hz": base.get("cmd_max_hz", 50),
            "heartbeat_timeout": base.get("heartbeat_timeout", 3.5),
        }

    async def add(self, ws: WebSocket) -> str:
        async with self.lock:
            role = "controller" if self.controller is None else "observer"
            if role == "controller":
                self.controller = ws
            self.clients.add(ws)
        return role

    async def remove(self, ws: WebSocket) -> None:
        async with self.lock:
            self.clients.discard(ws)
            if self.controller is ws:
                self.controller = next(iter(self.clients), None)
                new_ctl = self.controller
            else:
                new_ctl = None
        if new_ctl is not None:
            try:
                await new_ctl.send_json(self.make_hello("controller"))
            except Exception:  # noqa: BLE001
                pass

    async def broadcast(self, msg: dict) -> None:
        for ws in list(self.clients):
            try:
                await ws.send_json(msg)
            except Exception:  # noqa: BLE001
                self.clients.discard(ws)

    async def on_device_msg(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "hello":
            self.device_hello = msg
            return
        if kind == "state":
            self.last_state = msg
            await self.broadcast(msg)
            return
        # queued / error / pong belong to the controller that caused them.
        if self.controller is not None:
            try:
                await self.controller.send_json(msg)
            except Exception:  # noqa: BLE001
                pass


hub_holder: dict[str, Optional[Hub]] = {"hub": None}


@asynccontextmanager
async def lifespan(app: FastAPI):
    link = ManagedLink(DEVICE_SPEC, _device_callback)
    hub = Hub(link)
    hub_holder["hub"] = hub
    link.start()

    async def poll_state():
        while True:
            await asyncio.sleep(0.05)
            if link.connected():
                try:
                    await link.send({"type": "state_req"})
                except Exception:  # noqa: BLE001
                    pass

    poll_task = asyncio.create_task(poll_state())
    log.info("backend up, device link=%s", DEVICE_SPEC)
    try:
        yield
    finally:
        poll_task.cancel()
        await link.stop()


async def _device_callback(msg: dict) -> None:
    hub = hub_holder["hub"]
    if hub:
        await hub.on_device_msg(msg)


app = FastAPI(title="StackChan-OS Control Bridge", lifespan=lifespan)


@app.get("/healthz")
async def healthz():
    hub = hub_holder["hub"]
    return {
        "ok": True,
        "device_connected": bool(hub and hub.link.connected()),
        "controller": bool(hub and hub.controller),
        "clients": len(hub.clients) if hub else 0,
    }


@app.get("/state")
async def state():
    hub = hub_holder["hub"]
    return JSONResponse(hub.last_state or {"type": "state", "mode": "offline"})


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    hub = hub_holder["hub"]
    if hub is None:
        await ws.close()
        return
    await ws.accept()
    role = await hub.add(ws)
    try:
        await ws.send_json(hub.make_hello(role))
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
                if not isinstance(msg, dict):
                    raise ValueError
            except (json.JSONDecodeError, ValueError):
                await ws.send_json({"type": "error", "code": "E_BAD_JSON"})
                continue

            kind = msg.get("type")
            is_controller = (hub.controller is ws)

            if kind == "cmd" and not is_controller:
                await ws.send_json({"type": "error", "code": "E_NOT_CONTROLLER", "id": msg.get("id")})
                continue
            if kind == "ping" and not is_controller:
                await ws.send_json({"type": "pong", "t": msg.get("t"), "rx_t": time.monotonic()})
                continue
            if kind == "state_req" and not is_controller:
                if hub.last_state:
                    await ws.send_json(hub.last_state)
                continue

            if not hub.link.connected():
                await ws.send_json({"type": "error", "code": "E_NOT_READY", "id": msg.get("id")})
                continue
            try:
                await hub.link.send(msg)
            except ConnectionError:
                await ws.send_json({"type": "error", "code": "E_NOT_READY", "id": msg.get("id")})
    except WebSocketDisconnect:
        pass
    finally:
        await hub.remove(ws)


if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("STACKCHAN_HOST", "127.0.0.1")
    port = int(os.environ.get("STACKCHAN_PORT", "8765"))
    uvicorn.run(app, host=host, port=port, log_level="info")
