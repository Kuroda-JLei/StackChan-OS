"""Device link: bridges to a real StackChan over USB serial or Wi-Fi TCP.

Both transports speak the same newline-delimited JSON protocol (tests/PROTOCOL.md).
A ManagedLink keeps a single connection alive and reconnects on drop.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import deque
from typing import Awaitable, Callable, Optional

log = logging.getLogger("stackchan.link")

OnMessage = Callable[[dict, str], Awaitable[None]]

# 设备非协议行（开机日志 / ESP_LOG / panic 堆栈）以前被直接丢弃，设备崩了也查不到
# 原因（2026-12-07：打开相机跟踪两次把设备搞重启，日志里一个字都没留下）。
# 现在落盘到 artifacts/device_raw.log（.gitignore 已覆盖 *.log 与 artifacts/）。
RAW_LOG_PATH = os.environ.get("STACKCHAN_DEVICE_LOG") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "artifacts", "device_raw.log")
RAW_LOG_MAX_BYTES = 1 << 20
RAW_TAIL: deque = deque(maxlen=200)


def record_raw(text: str, kind: str = "") -> None:
    """Append one non-protocol device line. Best effort: never raises into the read loop."""
    RAW_TAIL.append(text)
    try:
        os.makedirs(os.path.dirname(RAW_LOG_PATH), exist_ok=True)
        if os.path.exists(RAW_LOG_PATH) and os.path.getsize(RAW_LOG_PATH) > RAW_LOG_MAX_BYTES:
            os.replace(RAW_LOG_PATH, RAW_LOG_PATH + ".1")
        with open(RAW_LOG_PATH, "a", encoding="utf-8", errors="replace") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{kind or '-'}] {text}\n")
    except Exception:  # noqa: BLE001
        pass


class _SerialClient:
    # P5 双通道（SDD §9）：帧门控看「帧由哪条链路到达」，所以每个 client 自报身份。
    kind = "serial"

    def __init__(self, port: str, baud: int, on_msg: OnMessage):
        self.port = port
        self.baud = baud
        self.on_msg = on_msg
        self.ser = None
        self.connected = False
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        import serial  # pyserial

        self.ser = serial.Serial(self.port, self.baud, timeout=0.2)
        self.connected = True
        self._task = asyncio.create_task(self._read_loop())
        log.info("serial device %s open", self.port)

    async def _read_loop(self) -> None:
        while self.connected:
            try:
                raw = await asyncio.to_thread(self.ser.readline)
            except Exception as exc:  # noqa: BLE001
                log.warning("serial read error: %s", exc)
                break
            if not raw:
                continue
            await _dispatch(raw, self.on_msg, self.kind)
        self.connected = False

    async def send(self, obj: dict) -> None:
        if not self.connected:
            raise ConnectionError("serial not connected")
        data = (json.dumps(obj, separators=(",", ":")) + "\n").encode()
        try:
            await asyncio.to_thread(self.ser.write, data)
        except OSError as exc:
            # BE-1：pyserial 的 SerialException 继承 IOError/OSError。写失败必须翻译成
            # ConnectionError——app.pump_commands 只认 ConnectionError，其它异常会直接
            # 杀死下发协程，之后 /ws 的 cmd 永久积压（链路自动重连也救不回来）。
            raise ConnectionError("serial write failed") from exc

    def close(self) -> None:
        self.connected = False
        if self.ser:
            try:
                self.ser.close()
            except Exception:  # noqa: BLE001
                pass


class _TcpClient:
    kind = "tcp"   # P5：TCP 是唯一允许推帧的链路（PROTOCOL §P4）

    def __init__(self, host: str, port: int, on_msg: OnMessage):
        self.host = host
        self.port = port
        self.on_msg = on_msg
        self.reader = None
        self.writer = None
        self.connected = False
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        # Camera frames ride this link as single JSON lines: b64 <=96KB plus
        # envelope, so the default 64KiB stream limit would tear the link down
        # on every legal frame (LimitOverrunError). 256KiB headroom covers it.
        self.reader, self.writer = await asyncio.open_connection(
            self.host, self.port, limit=256 * 1024)
        self.connected = True
        self._task = asyncio.create_task(self._read_loop())
        log.info("tcp device %s:%d open", self.host, self.port)

    async def _read_loop(self) -> None:
        while self.connected:
            try:
                line = await self.reader.readline()
            except Exception:  # noqa: BLE001
                break
            if not line:
                break
            await _dispatch(line, self.on_msg, self.kind)
        self.connected = False

    async def send(self, obj: dict) -> None:
        if not self.connected or not self.writer:
            raise ConnectionError("tcp not connected")
        data = (json.dumps(obj, separators=(",", ":")) + "\n").encode()
        self.writer.write(data)
        await self.writer.drain()

    def close(self) -> None:
        self.connected = False
        if self.writer:
            try:
                self.writer.close()
            except Exception:  # noqa: BLE001
                pass


async def _dispatch(raw: bytes, on_msg: OnMessage, kind: str = "") -> None:
    """解析一行协议 JSON 并交给 on_msg；kind 是送达这条消息的链路身份。

    P5 双通道（SDD §9）：串口主控 + Wi-Fi TCP 旁观链并存时，帧仍可能从 tcp 链到达，
    所以链路身份必须随消息透传给 Hub（帧门控只看送达链路，不看主链路类型）。
    """
    text = raw.decode(errors="replace").strip()
    if not text:
        return
    try:
        msg = json.loads(text)
    except json.JSONDecodeError:
        record_raw(text, kind)
        return
    if isinstance(msg, dict):
        await on_msg(msg, kind)


def describe_spec(spec: str) -> dict:
    """Identity of a link spec for status display (T1 auto link)."""
    if spec.startswith("tcp:"):
        host = spec[len("tcp:"):].rsplit(":", 1)[0]
        return {"id": spec, "kind": "tcp", "label": f"Wi-Fi 无线 ({host})"}
    if spec.startswith("serial:"):
        port = spec[len("serial:"):].split(":")[0]
        return {"id": spec, "kind": "serial", "label": f"USB 串口 ({port})"}
    return {"id": spec, "kind": "", "label": "未连接"}


class ManagedLink:
    """Owns one device client and reconnects with backoff.

    An empty spec is legal in auto mode (T1): the supervisor keeps retrying
    until the auto task assigns a discovered target with retarget().
    """

    def __init__(self, spec: str, on_msg: OnMessage):
        self.spec = spec
        self.on_msg = on_msg
        self.client = None
        self._supervisor: Optional[asyncio.Task] = None
        # The cmd pump and direct replies (pong/state) may write concurrently;
        # serialise so frames never interleave on the wire.
        self._send_lock = asyncio.Lock()
        # A device that goes silent used to keep connected=True forever: the read
        # loop only breaks on an exception, so nothing rebuilt the link and the
        # device stayed dead until someone power-cycled it (2026-12-07 真机卡死：
        # 后端 device_connected=true、一帧不收，设备 USB 完全静默). State arrives
        # at 20 Hz, so 8 s without a single frame means the link is dead.
        self.last_rx_at = 0.0
        self.stale_s = float(os.environ.get("STACKCHAN_LINK_STALE_S", "8"))

    async def _rx(self, msg, kind=""):
        """Every device frame marks the link alive; run() watches this clock."""
        self.last_rx_at = time.monotonic()
        await self.on_msg(msg, kind)

    def _build(self):
        if not self.spec:
            raise ConnectionError("no link spec assigned yet (auto discovery pending)")
        if self.spec.startswith("tcp:"):
            _, rest = self.spec.split(":", 1)
            host, port = rest.rsplit(":", 1)
            return _TcpClient(host, int(port), self._rx)
        # serial:COM3[:baud]
        _, rest = self.spec.split(":", 1)
        parts = rest.split(":")
        port = parts[0]
        baud = int(parts[1]) if len(parts) > 1 else 115200
        return _SerialClient(port, baud, self._rx)

    async def run(self) -> None:
        while True:
            client = None
            try:
                client = self._build()
                await client.start()
                self.client = client
                # Prime the device heartbeat so a reconnect after a hard kill
                # does not start inside a stale timeout window.
                # BE-4：必须走 _send_lock——它存在的理由就是「cmd 泵与直发回执可能并发
                # 写，串行化保证线上帧不交错」，绕过它等于把这个保证开了个洞。
                async with self._send_lock:
                    await client.send({"type": "ping", "t": time.monotonic()})
                self.last_rx_at = time.monotonic()
                while client.connected:
                    await asyncio.sleep(0.2)
                    silent = time.monotonic() - self.last_rx_at
                    if silent > self.stale_s:
                        log.warning("device silent for %.1fs on %s - rebuilding link",
                                    silent, self.spec)
                        break
            except Exception as exc:  # noqa: BLE001
                log.warning("device connect failed (%s): %s", self.spec, exc)
            finally:
                if client is not None:
                    client.close()
                self.client = None
            await asyncio.sleep(1.0)

    def start(self) -> None:
        self._supervisor = asyncio.create_task(self.run())

    def connected(self) -> bool:
        return bool(self.client and self.client.connected)

    @property
    def current(self) -> dict:
        info = describe_spec(self.spec)
        info["connected"] = self.connected()
        return info

    async def retarget(self, spec: str) -> None:
        """Switch the supervised link to a new spec (T1 auto link).

        Closing the current client ends the run loop's watch immediately; the
        next rebuild already picks up the new spec.
        """
        self.spec = spec
        if self.client:
            self.client.close()

    async def send(self, obj: dict) -> None:
        if not self.client or not self.client.connected:
            raise ConnectionError("device offline")
        async with self._send_lock:
            await self.client.send(obj)

    async def stop(self) -> None:
        if self._supervisor:
            self._supervisor.cancel()
        if self.client:
            self.client.close()
