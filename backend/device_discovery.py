# -*- coding: utf-8 -*-
"""T1 设备发现与自动链路（SDD §E / 顾问 N-5）。

- 串口候选来自 pyserial 端口列表，按 FTDI VID 0x303A 过滤。
- TCP 候选（mDNS 名、soft-AP 地址、上次成功地址缓存、可选 zeroconf 浏览）
  必须过协议身份校验：连上后读一帧 hello 核对 fw/caps 才认（顾问 N-5-①：
  只判 TCP connect 会把校园网里 192.168.4.1 的他机当机身）。
- AutoLink 是有线优先状态机：2s tick、单飞扫描（严格串行，慢扫描不叠加）、
  serial 连续 3 次扫不到切 TCP / TCP 期间 serial 连续 3 次扫到回切、全灭保持重试。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Optional

log = logging.getLogger("stackchan.discovery")

SERIAL_VID = 0x303A
TCP_PORT = 8765
MDNS_HOST = "stackchan.local"
AP_HOST = "192.168.4.1"
MDNS_SERVICE = "_stackchan._tcp.local."
PROBE_TIMEOUT_S = 1.2
IDENTITY_TIMEOUT_S = 1.5

Candidate = dict  # {"id": str, "kind": "serial"|"tcp", "label": str}


def default_cache_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), ".device_link_cache.json")


class LastGoodCache:
    """上次成功 TCP 地址缓存（mDNS 失败时的兜底；产物被 .gitignore 排除）。"""

    def __init__(self, path: Optional[str] = None) -> None:
        if path is None:
            path = os.environ.get("STACKCHAN_LINK_CACHE") or default_cache_path()
        self.path = path
        self.addr: Optional[str] = None
        self._load()

    def _load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            addr = data.get("addr")
            if isinstance(addr, str) and addr:
                self.addr = addr
        except Exception:  # noqa: BLE001 - 缓存只是提示，坏了不阻塞
            pass

    def record(self, addr: str) -> None:
        self.addr = addr
        try:
            with open(self.path, "w", encoding="utf-8") as fh:
                json.dump({"addr": addr}, fh)
        except Exception:  # noqa: BLE001
            pass


def scan_serial() -> list[Candidate]:
    """USB 串口候选：按 FTDI VID 过滤（无 pyserial 时静默返回空）。"""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    out: list[Candidate] = []
    for port in list_ports.comports():
        if getattr(port, "vid", None) == SERIAL_VID:
            out.append({
                "id": f"serial:{port.device}",
                "kind": "serial",
                "label": f"USB 串口 ({port.device})",
            })
    return out


async def verify_tcp_identity(host: str, port: int,
                              probe_timeout: float = PROBE_TIMEOUT_S,
                              identity_timeout: float = IDENTITY_TIMEOUT_S) -> Optional[dict]:
    """协议身份校验（顾问 N-5-①）：只 TCP connect 不算数，必须读到 hello。

    返回解析出的 hello 帧；任何失败/超时/非协议对端都返回 None。
    """
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, limit=256 * 1024),
            probe_timeout,
        )
    except Exception:  # noqa: BLE001
        return None
    try:
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        while True:
            remaining = identity_timeout - (loop.time() - t0)
            if remaining <= 0:
                return None
            try:
                line = await asyncio.wait_for(reader.readline(), remaining)
            except Exception:  # noqa: BLE001
                return None
            if not line:
                return None
            try:
                msg = json.loads(line.decode(errors="replace").strip())
            except json.JSONDecodeError:
                continue  # 启动日志等噪声：在窗口内继续等真协议帧
            if not isinstance(msg, dict):
                continue
            if (msg.get("type") == "hello"
                    and isinstance(msg.get("fw"), str)
                    and isinstance(msg.get("caps"), list)):
                return msg
    finally:
        try:
            writer.close()
        except Exception:  # noqa: BLE001
            pass
    return None


def _mdns_hosts(timeout_s: float = 1.0) -> list[tuple[str, int]]:
    """可选 zeroconf 浏览 `_stackchan._tcp`；未安装/失败静默返回空。"""
    try:
        import zeroconf  # type: ignore  # noqa: F401
    except ImportError:
        return []
    found: list[tuple[str, int]] = []
    try:
        from zeroconf import ServiceBrowser, ServiceListener, Zeroconf

        class _Listener(ServiceListener):
            def add_service(self, zc, type_, name) -> None:
                info = zc.get_service_info(type_, name, timeout=200)
                if info and info.server:
                    found.append((info.server.rstrip("."), info.port or TCP_PORT))

            def remove_service(self, zc, type_, name) -> None:
                return

            def update_service(self, zc, type_, name) -> None:
                return

        zc = Zeroconf()
        try:
            ServiceBrowser(zc, MDNS_SERVICE, _Listener())
            time.sleep(timeout_s)
        finally:
            zc.close()
    except Exception:  # noqa: BLE001
        return []
    return found


async def scan_tcp(cache: Optional[LastGoodCache] = None,
                   active_id: Optional[str] = None) -> list[Candidate]:
    """并发探测 TCP 候选并逐一做协议身份校验；只有通过校验的才入列。

    active_id：当前活动 tcp spec（如 tcp:h:p）。活动链路由在线连接自证，
    不重复探测（固件单客户端槽位，探测会占槽/刷日志），直接列为已验证候选。
    """
    targets: list[tuple[str, int]] = [(MDNS_HOST, TCP_PORT), (AP_HOST, TCP_PORT)]
    if cache is not None and cache.addr:
        try:
            host, port = cache.addr.rsplit(":", 1)
            targets.append((host, int(port)))
        except ValueError:
            pass
    try:
        targets.extend(await asyncio.to_thread(_mdns_hosts))
    except Exception:  # noqa: BLE001
        pass
    active: Optional[Candidate] = None
    if active_id and active_id.startswith("tcp:"):
        try:
            ahost, aport = active_id[len("tcp:"):].rsplit(":", 1)
            active = {"id": active_id, "kind": "tcp",
                      "label": f"Wi-Fi 无线 ({ahost})"}
            targets = [t for t in targets if t != (ahost, int(aport))]
        except ValueError:
            pass
    seen: set[tuple[str, int]] = set()
    uniq: list[tuple[str, int]] = []
    for t in targets:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    results = await asyncio.gather(*(verify_tcp_identity(h, p) for h, p in uniq))
    out: list[Candidate] = [active] if active else []
    out += [
        {"id": f"tcp:{h}:{p}", "kind": "tcp", "label": f"Wi-Fi 无线 ({h})"}
        for (h, p), hello in zip(uniq, results) if hello
    ]
    return out


async def scan_all(cache: Optional[LastGoodCache] = None,
                   active_id: Optional[str] = None) -> list[Candidate]:
    """合并串口 + TCP 候选，serial 排前，按 id 去重。

    active_id：当前活动链路 spec；tcp 活动时跳过重复探测（链路自证）。
    """
    serial = await asyncio.to_thread(scan_serial)
    tcp = await scan_tcp(cache, active_id=active_id)
    out: list[Candidate] = []
    seen: set[str] = set()
    for c in serial + tcp:
        if c["id"] not in seen:
            seen.add(c["id"])
            out.append(c)
    return out


class AutoLink:
    """有线优先自动链路状态机（SDD T1 §E、顾问 N-5/N-6）。

    2s tick、单飞扫描（run 严格串行，慢扫描不会叠加下一轮）；serial 候选优先；
    serial 连续 debounce 次扫不到切 TCP 候选；TCP 期间 serial 连续 debounce 次
    扫到回切（有线优先）；全灭保持重试不切。
    TCP 身份探测（真连接 + hello 校验）收敛到切换决策点（顾问复审）：serial
    在线期间与 TCP 期间都不探测——周期性 connect/close 会占固件单客户端
    槽位、刷日志、像链路抖动；活动 tcp 地址永不探测（在线链路自证）。
    """

    def __init__(self, link, cache: Optional[LastGoodCache] = None,
                 tick_s: float = 2.0, debounce: int = 3,
                 serial_scanner=scan_serial, tcp_scanner=scan_tcp) -> None:
        self.link = link
        self.cache = cache if cache is not None else LastGoodCache()
        self.tick_s = tick_s
        self.debounce = debounce
        self._serial_scanner = serial_scanner
        self._tcp_scanner = tcp_scanner
        self._task: Optional[asyncio.Task] = None
        self._streak = 0
        self.running = False

    async def scan_once(self) -> list[Candidate]:
        """一轮合并扫描（serial 排前、按 id 去重），供 /device/scan 复用。

        活动 tcp 链路跳过重复探测（在线连接自证，顾问复审）。
        """
        serial = await asyncio.to_thread(self._serial_scanner)
        spec = getattr(self.link, "spec", "") or ""
        active_id = spec if spec.startswith("tcp:") else None
        tcp = await self._tcp_scanner(self.cache, active_id=active_id)
        out: list[Candidate] = []
        seen: set[str] = set()
        for c in serial + tcp:
            if c["id"] not in seen:
                seen.add(c["id"])
                out.append(c)
        return out

    async def _tcp_candidates(self, active_id: Optional[str] = None) -> list[Candidate]:
        tcp = await self._tcp_scanner(self.cache, active_id=active_id)
        return [c for c in tcp if c["kind"] == "tcp"]

    async def _step(self) -> None:
        """一轮决策。TCP 身份探测收敛到切换决策点（顾问复审）：serial 候选
        来自本地端口列表，每 tick 免费；探测（真连接 + hello）只在起步无
        spec、或 serial 连丢 debounce 次需要切换时做；TCP 期间只看 serial。
        """
        serial = [c for c in await asyncio.to_thread(self._serial_scanner)
                  if c["kind"] == "serial"]
        spec = getattr(self.link, "spec", "") or ""
        kind = "tcp" if spec.startswith("tcp:") else (
            "serial" if spec.startswith("serial:") else "")
        if not kind:
            # auto 起步尚无 spec：有线优先，否则第一个过校验的 TCP 候选
            tcp = await self._tcp_candidates()
            pick = serial[0] if serial else (tcp[0] if tcp else None)
            if pick is not None:
                await self._retarget(pick)
            return
        if kind == "serial":
            if serial:
                self._streak = 0
                return
            self._streak += 1
            if self._streak >= self.debounce:
                tcp = await self._tcp_candidates()
                if tcp:
                    await self._retarget(tcp[0])
                    self._streak = 0
            return
        # TCP 期间有线优先：serial 连续扫到 debounce 次回切
        if serial:
            self._streak += 1
            if self._streak >= self.debounce:
                await self._retarget(serial[0])
                self._streak = 0
        else:
            self._streak = 0

    async def _retarget(self, candidate: Candidate) -> None:
        if candidate["kind"] == "tcp" and self.cache is not None:
            self.cache.record(candidate["id"][len("tcp:"):])
        await self.link.retarget(candidate["id"])

    async def run(self) -> None:
        self.running = True
        try:
            while True:
                try:
                    await self._step()
                except Exception as exc:  # noqa: BLE001
                    log.warning("auto link step failed: %s", exc)
                await asyncio.sleep(self.tick_s)
        finally:
            self.running = False

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
