"""
虚拟 StackChan 硬件模拟器。

用途：在真机（ESP32-S3 + 舵机 + 串口）到位前，用纯软件复现设备的对外行为：
  - WebSocket 服务（网页端连的就是它）
  - 串口线协议（行式 JSON，TCP 模拟 COM 口）
  - Yaw/Pitch 物理角度反馈（带最大角速度、安全限位）
  - 电量上报
  - 指令时间戳回读（用于端到端延迟实测）
  - 心跳超时进入安全态
  - 控制权互斥

协议见同目录 PROTOCOL.md。任何字段变更必须先改协议文档再改这里。
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import json
import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any

FW_VERSION = "sim-0.1.0"

# 机械安全行程，按固件实测值定：yaw ±128°（Feetech SCSCL 位置模式，zero=460，raw 0..1000，绝对位置反馈），
# pitch 3..87°。改这里之前先改 tests/PROTOCOL.md。
YAW_LIMIT = (-128.0, 128.0)
PITCH_LIMIT = (3.0, 87.0)
# 固件在机械行程内再内缩的余量，防止顶到齿
SAFE_MARGIN_DEG = 5.0

SERVO_MAX_SPEED = 240.0      # deg/s，舵机最大角速度
CMD_MAX_HZ = 50.0            # 固件接受指令的执行频率上限
HEARTBEAT_TIMEOUT = 3.5      # s，超过即判离线并进安全态
STATE_PUSH_HZ = 20.0         # 状态上报频率
PHYSICS_TICK_HZ = 100.0      # 物理仿真步长

ERR_INVALID_TYPE = "E_INVALID_TYPE"
ERR_NOT_FINITE = "E_NOT_FINITE"
ERR_OUT_OF_RANGE = "E_OUT_OF_RANGE"
ERR_NOT_CONTROLLER = "E_NOT_CONTROLLER"
ERR_QUEUE_FULL = "E_QUEUE_FULL"


def _servo_bounds(limit: tuple[float, float]) -> tuple[float, float]:
    lo, hi = limit
    return lo + SAFE_MARGIN_DEG, hi - SAFE_MARGIN_DEG


def _locked(fn):
    """设备状态会被物理线程和网络线程同时访问，统一加锁。"""
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)

    return wrapper


class ManualClock:
    """单测用的可推进时钟，让限速逻辑在仿真时间里成立。"""

    def __init__(self, start: float = 1000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


@dataclass
class Stats:
    """用于断言的可观测指标。"""
    commands_received: int = 0
    commands_applied: int = 0
    commands_rejected: int = 0
    rejects_by_code: dict[str, int] = field(default_factory=dict)
    applied_ts: list[float] = field(default_factory=list)
    safe_entries: int = 0
    heartbeat_timeouts: int = 0

    def reject(self, code: str) -> None:
        self.commands_rejected += 1
        self.rejects_by_code[code] = self.rejects_by_code.get(code, 0) + 1


@dataclass
class DeviceState:
    yaw: float = 0.0
    pitch: float = 0.0
    target_yaw: float = 0.0
    target_pitch: float = 0.0
    battery: int = 87
    mode: str = "online"          # online | safe
    controller: str | None = None
    last_client_seen: float = 0.0
    uptime_s: float = 0.0


class StackChanDevice:
    """设备行为本体。不依赖网络，单测可以直接调用。"""

    def __init__(self, *, clock=time.monotonic) -> None:
        self._clock = clock
        self.state = DeviceState()
        self.stats = Stats()
        self._pending: dict[str, float] | None = None
        self._last_apply = 0.0
        self._t0 = clock()
        self._clients: set[str] = set()
        self._boot_done = True
        self._lock = threading.RLock()

    # ---------- 指令入口 ----------

    @_locked
    def submit(self, client_id: str, yaw: Any, pitch: Any, cmd_id: Any = None) -> tuple[bool, dict]:
        """校验 + 限速登记。返回 (accepted, response)。被限速丢弃的算拒收但不算错误。"""
        self.stats.commands_received += 1
        if not self._boot_done:
            return False, {"type": "error", "code": "E_NOT_READY", "id": cmd_id}

        if self.state.controller is not None and client_id != self.state.controller:
            self.stats.reject(ERR_NOT_CONTROLLER)
            return False, {"type": "error", "code": ERR_NOT_CONTROLLER, "id": cmd_id}

        for name, value in (("yaw", yaw), ("pitch", pitch)):
            ok, code = self._validate_axis(name, value)
            if not ok:
                self.stats.reject(code)
                return False, {"type": "error", "code": code, "axis": name, "id": cmd_id}

        yaw_f, pitch_f = float(yaw), float(pitch)
        if not self._in_range("yaw", yaw_f):
            self.stats.reject(ERR_OUT_OF_RANGE)
            return False, {"type": "error", "code": ERR_OUT_OF_RANGE, "axis": "yaw", "id": cmd_id}
        if not self._in_range("pitch", pitch_f):
            self.stats.reject(ERR_OUT_OF_RANGE)
            return False, {"type": "error", "code": ERR_OUT_OF_RANGE, "axis": "pitch", "id": cmd_id}

        now = self._clock()
        # 最新值覆盖，不排队：队列深度恒为 1，避免积压造成延迟漂移
        self._pending = {"yaw": yaw_f, "pitch": pitch_f, "t": now, "id": cmd_id}
        return True, {"type": "queued", "id": cmd_id, "depth": 1}

    def _validate_axis(self, name: str, value: Any) -> tuple[bool, str]:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False, ERR_INVALID_TYPE
        if isinstance(value, float) and not math.isfinite(value):
            return False, ERR_NOT_FINITE
        return True, ""

    def _in_range(self, axis: str, value: float) -> bool:
        """只按机械行程判定合法性；安全余量在执行时再夹紧。"""
        lo, hi = YAW_LIMIT if axis == "yaw" else PITCH_LIMIT
        return lo <= value <= hi

    @_locked
    def apply_pending(self, now: float) -> None:
        """按 CMD_MAX_HZ 执行最新一帧。"""
        if self._pending is None:
            return
        if now - self._last_apply < 1.0 / CMD_MAX_HZ:
            return
        cmd = self._pending
        self._pending = None
        lo, hi = _servo_bounds(YAW_LIMIT)
        self.state.target_yaw = min(max(cmd["yaw"], lo), hi)
        lo, hi = _servo_bounds(PITCH_LIMIT)
        self.state.target_pitch = min(max(cmd["pitch"], lo), hi)
        self._last_apply = now
        self.stats.commands_applied += 1
        self.stats.applied_ts.append(now)
        if self.state.mode == "safe":
            self.state.mode = "online"

    # ---------- 物理步进 ----------

    @_locked
    def step(self, dt: float) -> None:
        advance = getattr(self._clock, "advance", None)
        if advance is not None:
            advance(dt)
        now = self._clock()
        self.apply_pending(now)
        max_delta = SERVO_MAX_SPEED * dt
        self.state.yaw = self._move(self.state.yaw, self.state.target_yaw, max_delta)
        self.state.pitch = self._move(self.state.pitch, self.state.target_pitch, max_delta)
        self.state.uptime_s = now - self._t0

    @staticmethod
    def _move(current: float, target: float, max_delta: float) -> float:
        diff = target - current
        if abs(diff) <= max_delta:
            return target
        return current + math.copysign(max_delta, diff)

    # ---------- 心跳与连接 ----------

    @_locked
    def attach(self, client_id: str) -> str:
        """返回该连接的角色：controller 或 observer。"""
        self._clients.add(client_id)
        now = self._clock()
        self.state.last_client_seen = now
        if self.state.controller is None:
            self.state.controller = client_id
            self.state.mode = "online"
            return "controller"
        return "observer"

    @_locked
    def detach(self, client_id: str) -> None:
        self._clients.discard(client_id)
        if self.state.controller == client_id:
            self.state.controller = next(iter(self._clients), None)

    @_locked
    def heartbeat(self, now: float) -> None:
        self.state.last_client_seen = now
        if self.state.mode == "safe":
            self.state.mode = "online"

    @_locked
    def check_heartbeat(self, now: float) -> bool:
        """超时则进安全态：目标锁到当前角度（保持），不主动回中，避免突然甩头。"""
        if not self._clients:
            return False
        if now - self.state.last_client_seen <= HEARTBEAT_TIMEOUT:
            return False
        if self.state.mode == "safe":
            return False
        self.state.mode = "safe"
        self.state.target_yaw = self.state.yaw
        self.state.target_pitch = self.state.pitch
        self.stats.safe_entries += 1
        self.stats.heartbeat_timeouts += 1
        return True

    @_locked
    def snapshot(self, now: float) -> dict:
        return {
            "type": "state",
            "t": round(now, 6),
            "yaw": round(self.state.yaw, 3),
            "pitch": round(self.state.pitch, 3),
            "target_yaw": round(self.state.target_yaw, 3),
            "target_pitch": round(self.state.target_pitch, 3),
            "battery": self.state.battery,
            "mode": self.state.mode,
            "controller": self.state.controller,
            "fw": FW_VERSION,
        }

    def hello(self, role: str) -> dict:
        return {
            "type": "hello",
            "fw": FW_VERSION,
            "role": role,
            "limits": {
                "yaw": list(YAW_LIMIT),
                "pitch": list(PITCH_LIMIT),
                "safe_margin": SAFE_MARGIN_DEG,
            },
            "cmd_max_hz": CMD_MAX_HZ,
            "heartbeat_timeout": HEARTBEAT_TIMEOUT,
        }


class SimServer:
    """把设备包装成 WS 服务 + 串口线协议。"""

    def __init__(self, device: StackChanDevice | None = None) -> None:
        self.device = device or StackChanDevice()
        self._seq = 0
        self._ws_clients: dict[str, Any] = {}
        self._tasks: list[asyncio.Task] = []
        self._shutdown = asyncio.Event()

    async def start(self, ws_port: int = 0, serial_port: int = 0):
        import websockets

        self._ws_server = await websockets.serve(self._handle_ws, "127.0.0.1", ws_port)
        self.ws_port = self._ws_server.sockets[0].getsockname()[1]
        self._serial_server = await asyncio.start_server(self._handle_serial, "127.0.0.1", serial_port)
        self.serial_port = self._serial_server.sockets[0].getsockname()[1]
        self._stop_physics = threading.Event()
        self._physics = threading.Thread(target=self._physics_thread, daemon=True)
        self._physics.start()
        self._tasks.append(asyncio.create_task(self._push_loop()))
        return self

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        self._stop_physics.set()
        self._physics.join(timeout=2)
        self._ws_server.close()
        await self._ws_server.wait_closed()
        self._serial_server.close()
        await self._serial_server.wait_closed()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def _physics_thread(self) -> None:
        """物理步进放独立线程：网络洪泛时也不能被事件循环饿死。"""
        last = time.monotonic()
        while not self._stop_physics.wait(1.0 / PHYSICS_TICK_HZ):
            now = time.monotonic()
            dt = min(now - last, 0.05)
            last = now
            self.device.step(dt)
            self.device.check_heartbeat(now)

    async def _push_loop(self) -> None:
        while True:
            await asyncio.sleep(1.0 / STATE_PUSH_HZ)
            if not self._ws_clients:
                continue
            msg = json.dumps(self.device.snapshot(time.monotonic()))
            for ws in list(self._ws_clients.values()):
                try:
                    await ws.send(msg)
                except Exception:
                    pass

    async def _handle_ws(self, websocket) -> None:
        self._seq += 1
        cid = f"c{self._seq}"
        self._ws_clients[cid] = websocket
        role = self.device.attach(cid)
        try:
            await websocket.send(json.dumps(self.device.hello(role)))
            async for raw in websocket:
                await websocket.send(json.dumps(self._on_message(cid, raw)))
        except Exception:
            pass
        finally:
            self._ws_clients.pop(cid, None)
            self.device.detach(cid)

    async def _handle_serial(self, reader, writer) -> None:
        cid = f"serial{self._seq}"
        self._seq += 1
        self.device.attach(cid)
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                writer.write((json.dumps(self._on_message(cid, line)) + "\n").encode())
                await writer.drain()
        except Exception:
            pass
        finally:
            self.device.detach(cid)
            writer.close()

    def _on_message(self, cid: str, raw: bytes | str) -> dict:
        now = time.monotonic()
        try:
            msg = json.loads(raw)
        except Exception:
            return {"type": "error", "code": "E_BAD_JSON"}
        if not isinstance(msg, dict):
            return {"type": "error", "code": "E_BAD_JSON"}
        kind = msg.get("type")
        if kind == "cmd":
            self.device.heartbeat(now)
            ok, resp = self.device.submit(cid, msg.get("yaw"), msg.get("pitch"), msg.get("id"))
            if ok:
                resp["rx_t"] = now
            resp["t"] = now
            return resp
        if kind == "ping":
            self.device.heartbeat(now)
            return {"type": "pong", "t": msg.get("t"), "rx_t": now}
        if kind == "state_req":
            return self.device.snapshot(now)
        return {"type": "error", "code": "E_UNKNOWN_TYPE", "got": str(kind)}


#!/usr/bin/env python
async def _main() -> None:
    ap = argparse.ArgumentParser(description="StackChan 虚拟硬件模拟器")
    ap.add_argument("--ws-port", type=int, default=8765)
    ap.add_argument("--serial-port", type=int, default=8766)
    ap.add_argument("--duration", type=float, default=0, help="0 表示一直运行")
    args = ap.parse_args()
    server = await SimServer().start(args.ws_port, args.serial_port)
    print(f"ws://127.0.0.1:{server.ws_port}  serial tcp://127.0.0.1:{server.serial_port}", flush=True)
    try:
        if args.duration:
            await asyncio.sleep(args.duration)
        else:
            await asyncio.Event().wait()
    finally:
        await server.stop()


if __name__ == "__main__":
    asyncio.run(_main())
