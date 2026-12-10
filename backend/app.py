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
import math
import os
import time
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

import action_registry
import daypart
from device_link import ManagedLink
from device_discovery import AutoLink, scan_all
from chat_service import ChatSession, ProactiveChat, SoulDiary, get_store
from reward_tracker import get_reward, make_state
from soul_panel import setup as panel_setup
from vision_api import ingest_frame as ingest_device_frame

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("stackchan.app")

DEFAULT_LIMITS = {"yaw": [-128.0, 128.0], "pitch": [3.0, 68.0], "safe_margin": 5.0}
# T1 auto link: unset or "auto" selects discovery-driven wired-first linking
# (device_discovery.py). An explicit serial:/tcp: spec pins the link as before.
DEVICE_SPEC = os.environ.get("STACKCHAN_LINK", "")
AUTO_LINK = DEVICE_SPEC in ("", "auto")
# Commands are merged latest-wins before they reach the device: at 115200 baud a
# 200 Hz client would otherwise saturate the serial link (device + ack ~124 B
# per frame, ~93 frames/s ceiling).
CMD_MERGE_HZ = 50.0
CMD_MERGE_INTERVAL = 1.0 / CMD_MERGE_HZ

# Deep-night window (PC local clock; the device has no RTC). Outside this
# window the backend leaves the robot in day mode. Set both to the same hour
# to disable the schedule.
NIGHT_START = int(os.environ.get("STACKCHAN_NIGHT_START", "23"))
NIGHT_END = int(os.environ.get("STACKCHAN_NIGHT_END", "7"))

# Debug override: keep the robot in day mode all the time (for validation
# windows). Speaker mute is intentionally NOT touched here: quiet stays quiet.
NIGHT_DISABLE = os.environ.get("STACKCHAN_NIGHT_DISABLE", "") == "1"
# Debug override: keep the speaker muted regardless of the schedule,
# so validation windows stay silent while night is cleared.
MUTE_LOCK = os.environ.get("STACKCHAN_MUTE_LOCK", "") == "1"



def night_now(ts: Optional[time.struct_time] = None) -> bool:
    """True when the local clock is inside the deep-night window.

    判定逻辑在 daypart（语音通路共用同一真源）；这里显式传入模块级 NIGHT_*，
    让 /night 的调试开关与测试 monkeypatch 继续生效。
    """
    return daypart.night_now(ts, start=NIGHT_START, end=NIGHT_END, disabled=NIGHT_DISABLE)


def period_now(ts: Optional[time.struct_time] = None) -> str:
    """N55 时段四档：清晨/白天/傍晚/深夜。

    深夜直接沿用 night_now()（保持单一来源，避免与固件夜间配置分歧）；
    其余三段按本地时钟客观划分，边界为常规取值（5/8/17/21），不涉及 N52 数值裁决。
    """
    t = ts or time.localtime()
    if night_now(t):
        return "深夜"
    return daypart.band_of(t.tm_hour)


def _body_snapshot(hub) -> dict:
    """P6/N55 身体状态快照原料：只放设备真上报过的字段，缺项交给 ai_brain 跳过。

    时间类换算成「距今秒数」（monotonic 差值），衰减窗口判定统一留在 ai_brain，
    避免两处各写一套阈值。读的是既有 `state` 帧与 `event` 帧，不新增协议字段。
    """
    state = getattr(hub, "last_state", None) or {}
    body: dict = {"night": night_now(), "period": period_now()}
    battery = state.get("battery")
    if isinstance(battery, (int, float)) and not isinstance(battery, bool):
        body["battery"] = float(battery)
    if isinstance(state.get("charging"), bool):
        body["charging"] = state["charging"]
    emotion = state.get("emotion")
    if isinstance(emotion, str) and emotion:
        body["emotion"] = emotion
    yaw, pitch = state.get("yaw"), state.get("pitch")
    if isinstance(yaw, (int, float)) and isinstance(pitch, (int, float)):
        body["yaw"], body["pitch"] = float(yaw), float(pitch)
    now = time.monotonic()
    for key, attr in (("petted_s", "last_touch_at"), ("shaken_s", "last_imu_at")):
        at = getattr(hub, attr, 0.0) or 0.0
        if at:
            body[key] = now - at
    return body


def validate_cmd(msg: dict, limits: dict) -> tuple[Optional[str], Optional[str]]:
    """Mirror the firmware checks. Returns (error_code, axis) or (None, None)."""
    vals: dict[str, float] = {}
    for axis in ("yaw", "pitch"):
        v = msg.get(axis)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return "E_INVALID_TYPE", axis
        if isinstance(v, float) and not math.isfinite(v):
            return "E_NOT_FINITE", axis
        vals[axis] = float(v)
    for axis in ("yaw", "pitch"):
        lo, hi = limits[axis]
        if vals[axis] < lo or vals[axis] > hi:
            return "E_OUT_OF_RANGE", axis
    return None, None


def validate_volume(msg: dict) -> Optional[str]:
    """T3 `volume` 帧：绝对值 0..100，非整数按就近取整（与固件一致）。"""
    v = msg.get("value")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return "E_INVALID_TYPE"
    f = float(v)
    if not math.isfinite(f):
        return "E_NOT_FINITE"
    if f < 0.0 or f > 100.0:
        return "E_OUT_OF_RANGE"
    msg["value"] = int(math.floor(f + 0.5))   # 与固件 std::lround 一致：0.5 向上取整
    return None


def validate_face_target(msg: dict, limits: dict) -> tuple[Optional[str], Optional[str]]:
    """T3 `face_target` 帧：yaw/pitch 与 cmd 同一套行程校验，回执带 axis（与固件一致）。"""
    return validate_cmd(msg, limits)


# 接管保护窗口（秒）：原 controller 在这段时间内发过 cmd 就不让抢，避免拖拽中途被夺权。
TAKEOVER_QUIET_S = 1.5


class Hub:
    def __init__(self, link: ManagedLink):
        self.link = link
        self.clients: set[WebSocket] = set()
        self.observers: set[WebSocket] = set()
        self.controller: Optional[WebSocket] = None
        # 接管保护：另一个窗口刚发过 cmd（正在拖摇杆）时不允许抢控制权。
        self.last_cmd_at = 0.0
        # 聊天回合进行中（chat_service 置位）：本轮动作帧直发设备、不经过 queue_cmd，
        # 不会刷新 last_cmd_at；被别的页面抢走控制权后 _move 返回 observer，用户只看到
        # 一句文字、头没动、没有任何解释（独立复验 2026-12-07 中-4）。
        self.chat_busy_until = 0.0
        self.device_hello: dict = {}
        self.last_state: Optional[dict] = None
        # zero_cal_ack 按发起者定向投递：记下发起者好把回执送回去。固件自 2026-12-08
        # （FW-8c）起会回带请求 id，但浏览器不一定发 id、旧固件也不回带，所以仍按
        # 发起者路由，不改成按 id 路由。
        self.pending_zero_cal_ws: Optional[WebSocket] = None
        self.lock = asyncio.Lock()
        # Downlink merge: only the newest pending cmd survives, and the pump
        # sends at most one per CMD_MERGE_INTERVAL.
        self.pending_cmd: Optional[tuple[WebSocket, dict]] = None
        self.cmd_event = asyncio.Event()
        self.cmd_sent = 0
        self.cmd_dropped = 0
        self.last_state_at = 0.0
        # P6/N55：最近一次「被摸头 / 被摇晃」时刻，供人格身体快照的衰减窗口换算。
        self.last_touch_at = 0.0
        self.last_imu_at = 0.0
        # P1-1: device `error` frames (E_BAD_STATE when busy) were forwarded to
        # the controller only, so the chat layer could not tell a rejection from
        # a completion. Remember the newest one for freshness checks.
        self.last_error: Optional[dict] = None
        self.last_error_at = 0.0
        # Last night flag pushed to a capable device (None = not sent yet).
        self.night_sent: Optional[bool] = None
        # T7: sensor events (touch/imu) bubble one proactive chat reply, with a
        # global cooldown; the raw event still goes to every client unchanged.
        self.proactive = ProactiveChat()
        # 相处学习：进程级奖励归因器（聊天 / 语音打断 / 设备事件共用一份）。
        self.reward = get_reward()
        # 灵魂进化：最近一个聊天会话的引用（idle_soul 用它的 transcript/心境触发反思日记）。
        self.chat_session = None

    def queue_cmd(self, ws: WebSocket, msg: dict) -> None:
        if self.pending_cmd is not None:
            self.cmd_dropped += 1
        self.pending_cmd = (ws, msg)
        self.cmd_event.set()

    async def night_schedule(self) -> None:
        """Dim the robot and mute its voice during the deep-night window.

        Only devices that advertise the `night` capability get the config
        frame, so older firmware and the simulator are unaffected.
        """
        while True:
            caps = self.device_hello.get("caps") or []
            if self.link.connected() and "night" in caps:
                want = night_now()
                if want != self.night_sent:
                    try:
                        cfg = {"type": "config", "night": want,
                                 "mute": True if (want or MUTE_LOCK) else False}
                        # Contract: leaving night restores mute unless MUTE_LOCK.
                        await self.link.send(cfg)
                        self.night_sent = want
                    except Exception:  # noqa: BLE001
                        pass
            await asyncio.sleep(30.0)

    async def idle_soul(self) -> None:
        """灵魂进化 模块 5：久别重逢 / 深夜陪伴的主动破冰，每 60s 看一次。

        同时承担反思日记的「空闲满 5 分钟」触发：聊天回合结束时只会检查「满 6 轮」，
        真正闲下来没有新回合时由这里按 due() 补 fire，保证日记不会永远等不到下一句。
        主动破冰与日记都是加分项：任何异常只记日志，绝不让这个后台任务退出。
        """
        while True:
            await asyncio.sleep(60.0)
            try:
                chat = self.chat_session
                diary = getattr(chat, 'diary', None) if chat is not None else None
                transcript = getattr(chat, '_transcript', None)
                mood = getattr(chat, '_mood_snapshot', None)
                if diary is not None and callable(transcript) and getattr(chat, 'history', None):
                    diary.fire(transcript(), mood=mood() if callable(mood) else None)
            except Exception as exc:  # noqa: BLE001
                log.warning("idle soul diary failed: %r", exc)
            try:
                frame = self.proactive.idle_bubble()
                if frame:
                    await self.broadcast(frame)
                    await self.broadcast({"type": "avatar_sync", "phase": "reply",
                                          "emotion": frame.get("emotion", "neutral"),
                                          "text": frame.get("text", ""),
                                          "source": "soul_idle"})
            except Exception as exc:  # noqa: BLE001
                log.warning("idle soul bubble failed: %r", exc)

    async def reward_loop(self) -> None:
        """相处学习后台：每 5s 结算到期窗口，每 10 分钟刷新一次「相处法则」。

        纯规则 + 模板，不调 LLM；结算失败只记日志，绝不让任务退出。
        """
        last_law = time.monotonic()
        while True:
            await asyncio.sleep(5.0)
            try:
                self.reward.settle_due()
            except Exception as exc:  # noqa: BLE001
                log.warning("reward settle failed: %r", exc)
            try:
                now = time.monotonic()
                if now - last_law < 600.0:
                    continue
                last_law = now
                law = self.reward.state_hint(min_n=3)
                store = get_store()
                if law and store is not None:
                    store.set_meta("rl_reflection", law)
            except Exception as exc:  # noqa: BLE001
                log.warning("reward reflection failed: %r", exc)

    async def pump_commands(self) -> None:
        # asyncio's Windows timer source has ~15.6 ms granularity and can wake
        # early, so pace on perf_counter and top the sleep up until the full
        # interval has really elapsed.
        last_send = 0.0
        while True:
            try:
                await self.cmd_event.wait()
                self.cmd_event.clear()
                while (wait := CMD_MERGE_INTERVAL - (time.perf_counter() - last_send)) > 0:
                    await asyncio.sleep(max(wait, 0.001))
                item = self.pending_cmd
                self.pending_cmd = None
                if item is None:
                    continue
                ws, msg = item
                if not self.link.connected():
                    await self._error(ws, "E_NOT_READY", msg.get("id"))
                    last_send = time.perf_counter()
                    continue
                try:
                    await self.link.send(msg)
                    self.cmd_sent += 1
                except ConnectionError:
                    await self._error(ws, "E_NOT_READY", msg.get("id"))
                last_send = time.perf_counter()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - BE-1：下发泵绝不能因未预期异常退出
                log.exception("pump_commands 未预期异常，继续运行")
                last_send = time.perf_counter()

    async def probe_state(self) -> None:
        """Fallback probe, not a poll: real firmware pushes state at 20 Hz, so
        this only fires when nothing has arrived for 1 s (e.g. test doubles
        that do not push on the serial link)."""
        while True:
            await asyncio.sleep(1.0)
            if not self.link.connected():
                continue
            # Keepalive: the backend owns the device link, so it must keep
            # the device out of safe mode even when the browser controller is
            # background-throttled (PROTOCOL.md heartbeats).
            try:
                await self.link.send({"type": "ping", "t": time.monotonic()})
            except Exception:  # noqa: BLE001
                pass
            if time.monotonic() - self.last_state_at < 1.0:
                continue
            try:
                await self.link.send({"type": "state_req"})
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    async def _error(ws: WebSocket, code: str, msg_id) -> None:
        try:
            await ws.send_json({"type": "error", "code": code, "id": msg_id})
        except Exception:  # noqa: BLE001
            pass

    def limits(self) -> dict:
        lim = (self.device_hello or {}).get("limits", DEFAULT_LIMITS)
        # Normalise to {"yaw": [lo, hi], "pitch": [lo, hi]}
        return {"yaw": list(lim["yaw"]), "pitch": list(lim["pitch"])}

    def make_hello(self, role: str) -> dict:
        base = self.device_hello or {}
        hello = {
            "type": "hello",
            "fw": base.get("fw", "0.1.0"),
            "role": role,
            "limits": base.get("limits", DEFAULT_LIMITS),
            "cmd_max_hz": base.get("cmd_max_hz", 50),
            "heartbeat_timeout": base.get("heartbeat_timeout", 3.5),
        }
        # Forward the device capability list so clients can gate rgb/emotion/night.
        if "caps" in base:
            hello["caps"] = base["caps"]
        return hello

    async def add(self, ws: WebSocket, *, observer_only: bool = False) -> str:
        async with self.lock:
            if observer_only:
                self.observers.add(ws)
                role = "observer"
            else:
                role = "controller" if self.controller is None else "observer"
                if role == "controller":
                    self.controller = ws
            self.clients.add(ws)
        return role

    async def claim(self, ws: WebSocket) -> bool:
        """Debug handoff (PROTOCOL.md rule 4): move the controller slot here."""
        async with self.lock:
            # BE-3：显式 ?role=observer 的连接是只读观察端，永不接管控制权。
            if ws in self.observers:
                return False
            if self.controller is ws:
                return False
            old = self.controller
            if old is not None and time.monotonic() - self.last_cmd_at < TAKEOVER_QUIET_S:
                return False
            if old is not None and time.monotonic() < self.chat_busy_until:
                return False
            if self.pending_cmd is not None and self.pending_cmd[0] is old:
                self.pending_cmd = None
            self.controller = ws
        if old is not None:
            try:
                await old.send_json(self.make_hello("observer"))
            except Exception:  # noqa: BLE001
                pass
        return True
    async def remove(self, ws: WebSocket) -> None:
        async with self.lock:
            self.clients.discard(ws)
            self.observers.discard(ws)
            if self.pending_cmd is not None and self.pending_cmd[0] is ws:
                self.pending_cmd = None
            if self.controller is ws:
                self.controller = next((c for c in self.clients if c not in self.observers), None)
                new_ctl = self.controller
            else:
                new_ctl = None
        if new_ctl is not None:
            try:
                await new_ctl.send_json(self.make_hello("controller"))
            except Exception:  # noqa: BLE001
                pass

    async def broadcast(self, msg: dict, *, exclude: Optional[WebSocket] = None) -> None:
        for ws in list(self.clients):
            if ws is exclude:
                continue
            try:
                await ws.send_json(msg)
            except Exception:  # noqa: BLE001
                self.clients.discard(ws)

    async def on_device_msg(self, msg: dict, link_kind: str = "") -> None:
        """设备上行消息入口。link_kind 是送达该消息的链路身份（P5 双通道）。

        直接调用（测试 / 老路径）不带身份时回退到当前链路类型，行为不变。
        """
        kind = msg.get("type")
        if kind == "hello":
            self.device_hello = msg
            self.night_sent = None  # re-push night state after a reconnect
            caps = msg.get("caps") or []
            # Repush the lock immediately, not at the next 30 s tick: the device
            # boots muted_=false (control.h:121), so every reset opens a window
            # where MUTE_LOCK has not landed yet.
            if "night" in caps and self.link.connected():
                want = night_now()
                try:
                    await self.link.send({"type": "config", "night": want,
                                          "mute": True if (want or MUTE_LOCK) else False})
                    self.night_sent = want
                except ConnectionError:
                    pass
            return
        if kind == "state":
            self.last_state = msg
            self.last_state_at = time.monotonic()
            await self.broadcast(msg)
            return
        if kind == "event":
            # P2 sensor/avatar events (touch, imu, power) go to every client.
            await self.broadcast(msg)
            # P6/N55：只记「真的发生」的抚摸与摇晃（Release 不算被摸），不新增帧、不改固件。
            ev_at = time.monotonic()
            if msg.get("name") == "touch":
                if msg.get("gesture") in ("Press", "SwipeForward", "SwipeBackward"):
                    self.last_touch_at = ev_at
                    # 相处学习：摸头是对「她上一句」最强的正向反馈，先给上一轮记账。
                    self.reward.on_touch()
            elif msg.get("name") == "imu" and msg.get("event") == "shake":
                self.last_imu_at = ev_at
            # T7: touch/imu may additionally bubble one proactive chat reply.
            bubble = self.proactive.on_event(msg)
            if bubble:
                await self.broadcast(bubble)
                await self.broadcast({"type": "avatar_sync", "phase": "reply",
                                      "emotion": bubble.get("emotion", "neutral"),
                                      "text": bubble.get("text", ""),
                                      "source": "sensor_bubble"})
                # 冒泡本身也是一次策略，同样进 30s 归因窗口（state=刚摸头/闲聊）。
                try:
                    petted = 0 if msg.get("name") == "touch" else None
                    self.reward.begin(
                        make_state(period_now(), "", petted_s=petted),
                        f"{bubble.get('emotion', 'neutral')}+none+proactive")
                except Exception:  # noqa: BLE001 - 学习是加分项，绝不拦事件转发
                    pass
            return
        if kind == "frame":
            # P4 camera frame (TCP link only, PROTOCOL §P4): cache for the
            # first-person scout view; never broadcast the blob over WS.
            # Devices must never push frames on serial; drop defensively if one does.
            # T1: gate on the live link identity, not the boot-time spec.
            # P5 双通道（SDD §9）：串口主控 + Wi-Fi TCP 旁观链并存时，帧仍由 tcp 链
            # 送达，所以门控看「送达链路」而不是主链路类型；只有 serial 送达才丢弃
            # （固件不许在 115200 串口推帧，PROTOCOL §P4）。
            delivered_by = link_kind or self.link.current["kind"]
            if delivered_by == "tcp":
                ingest_device_frame(msg)
            return
        if kind == "zero_cal_ack":
            # 回执定向给发起者：设备回执帧只发给 controller，而 zero_cal 自 BE-2 起
            # 只对 controller 开放，观察者拿不到回执就永远等不到提示。固件自 FW-8c
            # 起会回带请求 id，但浏览器不一定发 id、旧固件也不回带，所以仍按发起者
            # 路由而不是按 id。发起者没了就广播。
            target = self.pending_zero_cal_ws
            self.pending_zero_cal_ws = None
            if target is not None:
                try:
                    await target.send_json(msg)
                    return
                except Exception:  # noqa: BLE001
                    pass
            await self.broadcast(msg)
            return
        # queued / error / pong belong to the controller that caused them.
        if kind == "error":
            # P1-1: the device rejected the frame (busy / bad state); chat_service
            # reads this so it never trusts a stale state.motion as an ack.
            self.last_error = msg
            self.last_error_at = time.monotonic()
        if self.controller is not None:
            try:
                await self.controller.send_json(msg)
            except Exception:  # noqa: BLE001
                pass


hub_holder: dict[str, Optional[Hub]] = {"hub": None}
voice_holder: dict = {"assistant": None}
# T1 auto link supervisor (device_discovery.AutoLink); None = fixed link mode.
auto_holder: dict = {"auto": None}

# 语音回合默认离线可用：mock TTS（voice_pipeline 内置占位）足够骨架轮端到端；
# STACKCHAN_VOICE=0 可整体关闭（回归环境保持纯净 P0/P2 行为）。
VOICE_ENABLED = os.environ.get("STACKCHAN_VOICE", "1") != "0"


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not DEVICE_SPEC:
        log.info("STACKCHAN_LINK unset: auto link discovery enabled (T1)")
    link = ManagedLink("" if AUTO_LINK else DEVICE_SPEC, _device_callback)
    hub = Hub(link)
    app.state.hub = hub
    hub_holder["hub"] = hub
    link.start()
    if AUTO_LINK:
        auto = AutoLink(link)
        auto.start()
        auto_holder["auto"] = auto

    # The device already pushes state at 20 Hz; polling state_req on top of
    # that only doubles uplink traffic, so only a stale-state fallback runs.
    pump_task = asyncio.create_task(hub.pump_commands())
    probe_task = asyncio.create_task(hub.probe_state())
    night_task = asyncio.create_task(hub.night_schedule())
    soul_task = asyncio.create_task(hub.idle_soul())
    reward_task = asyncio.create_task(hub.reward_loop())

    vision_setup(hub)
    voice_setup(lambda: voice_holder.get("assistant"), lambda: hub_holder.get("hub"))
    if VOICE_ENABLED:
        # P3 语音接线：全部编排在 voice_assistant，这里只做装配与生命周期。
        from voice_assistant import VoiceAssistant
        from voice_pipeline import VoicePipeline

        assistant = VoiceAssistant(
            pipeline=VoicePipeline(),
            sender=link.send,
            caps_provider=lambda: set(hub.device_hello.get("caps", [])),
        )
        # 相处学习与时段判定同样挂属性：语音回合不走 ChatSession，需要自己归因。
        assistant.reward = hub.reward
        assistant.period_now = period_now
        voice_holder["assistant"] = assistant

    log.info("backend up, device link=%s, voice=%s", DEVICE_SPEC, VOICE_ENABLED)
    try:
        yield
    finally:
        pump_task.cancel()
        probe_task.cancel()
        night_task.cancel()
        soul_task.cancel()
        reward_task.cancel()
        for task in (pump_task, probe_task, night_task, soul_task, reward_task):
            try:
                await task
            except asyncio.CancelledError:
                pass
        try:
            hub.reward.settle_all()      # 退出前把在挂的窗口结掉，别丢最后几轮
        except Exception:  # noqa: BLE001
            pass
        assistant = voice_holder.get("assistant")
        if assistant:
            await assistant.drain()
            assistant.close()
            voice_holder["assistant"] = None
        auto = auto_holder.get("auto")
        if auto is not None:
            await auto.stop()
            auto_holder["auto"] = None
        await link.stop()


async def _device_callback(msg: dict, link_kind: str = "") -> None:
    hub = hub_holder["hub"]
    if hub:
        await hub.on_device_msg(msg, link_kind)


app = FastAPI(title="StackChan-OS Control Bridge", lifespan=lifespan)
panel_setup(app)      # 相处学习观察口：/soul/panel（只读）+ reset/lock

# Web (http://host:8080) talks to this API (http://host:8765) cross-origin;
# same-host LAN deployment only, so wildcard origin is scoped by the device
# network itself. WS is unaffected by CORS; REST /face /motion /camera are.
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)

# P4 vision/motion: router mount + lifespan injection live in vision_api;
# app.py only wires them together here (architecture rule: no logic in app.py).
from vision_api import router as vision_router, setup as vision_setup  # noqa: E402
from voice_api import router as voice_router, setup as voice_setup  # noqa: E402

app.include_router(vision_router)
app.include_router(voice_router)


@app.get("/night")
async def night(hard: int = 0):
    """Read/force the night gate. hard=1 clears it for good (debug only)."""
    global NIGHT_DISABLE
    if hard:
        NIGHT_DISABLE = True
    hub = hub_holder["hub"]
    if hub is None:
        return JSONResponse({"ok": False, "error": "no hub yet"})
    if NIGHT_DISABLE:
        hub.night_sent = False
        if hub.link.connected():
            try:
                m = True if MUTE_LOCK else False
                await hub.link.send({"type": "config", "night": False, "mute": m})
            except ConnectionError:
                pass
        return JSONResponse({"ok": True, "night": False, "forced": True})
    want = night_now()
    if want != hub.night_sent and hub.link.connected():
        try:
            cfg = {"type": "config", "night": want,
                              "mute": True if (want or MUTE_LOCK) else False}
            await hub.link.send(cfg)
            hub.night_sent = want
        except ConnectionError:
            pass
    return JSONResponse({"ok": True, "night": want, "forced": False})

@app.get("/healthz")
async def healthz():
    hub = hub_holder["hub"]
    return {
        "ok": True,
        "device_connected": bool(hub and hub.link.connected()),
        "device_kind": "simulator" if hub and "sim" in str(hub.device_hello.get("fw", "")).lower() else "hardware",
        "chat_ready": True,
        "controller": bool(hub and hub.controller),
        "clients": len(hub.clients) if hub else 0,
        "cmd_sent": hub.cmd_sent if hub else 0,
        "cmd_dropped": hub.cmd_dropped if hub else 0,
    }


@app.get("/soul/diary")
async def soul_diary(limit: int = 5):
    """灵魂进化只读诊断：反思日记是否在跑、最近写了什么、下次何时该触发。"""
    hub = hub_holder["hub"]
    chat = getattr(hub, "chat_session", None) if hub else None
    diary = getattr(chat, "diary", None) if chat else None
    store = getattr(chat, "store", None) if chat else None
    items = []
    if store is not None:
        try:
            items = store.recent_diary(limit=max(1, min(int(limit), 20)))
        except Exception as exc:  # noqa: BLE001 - 诊断端点永不 500
            log.warning("recent diary failed: %r", exc)
    return {
        "ok": True,
        "status": diary.status() if diary is not None else None,
        "count": len(items),
        "items": items,
    }


@app.get("/actions")
async def actions():
    """动作能力注册表（N69/N75）：唯一真源 protocol/actions.v1.json。

    网页面板的动作/方向/程度副词控件据此渲染，前端不再维护第二份动作表；
    ok=False 表示注册表不可用（调用方应降级为只读，不发舵机指令）。
    """
    data = action_registry.load()
    return JSONResponse({"ok": bool(data), "registry": data})


@app.get("/state")
async def state():
    hub = hub_holder["hub"]
    # BE-7：初始化完成前 hub 还没有实例，直接读 hub.last_state 会 AttributeError(500)。
    if hub is None:
        return JSONResponse({"type": "state", "mode": "offline"}, status_code=503)
    return JSONResponse(hub.last_state or {"type": "state", "mode": "offline"})

def _valid_link_spec(spec) -> bool:
    """POST /device/connect 的 spec 白名单：serial:PORT[:BAUD] 或 tcp:HOST:PORT。"""
    if not isinstance(spec, str):
        return False
    if spec.startswith("serial:"):
        port = spec[len("serial:"):].split(":")[0]
        return bool(port)
    if spec.startswith("tcp:"):
        try:
            host, port = spec[len("tcp:"):].rsplit(":", 1)
            port_i = int(port)
        except ValueError:
            return False
        return bool(host) and " " not in host and 1 <= port_i <= 65535
    return False


@app.get("/device/scan")
async def device_scan():
    """SDD T1：{ok,auto,current,candidates[]}；auto 开启时复用其单飞扫描。"""
    hub = hub_holder["hub"]
    if hub is None:
        return JSONResponse({"ok": False, "error": "no hub yet"}, status_code=503)
    auto = auto_holder.get("auto")
    current = hub.link.current
    # 活动 tcp 链路在探测中跳过（在线连接自证，顾问复审）
    active_id = current.get("id") if current.get("connected") else None
    try:
        candidates = await (auto.scan_once() if auto is not None
                            else scan_all(active_id=active_id))
    except Exception:  # noqa: BLE001 - 扫描失败不 500，给前端空列表
        candidates = []
    return {"ok": True, "auto": auto is not None,
            "current": current, "candidates": candidates}


@app.post("/device/connect")
async def device_connect(payload: dict):
    hub = hub_holder["hub"]
    if hub is None:
        return JSONResponse({"ok": False, "error": "no hub yet"}, status_code=503)
    if payload.get("mode") == "auto":
        auto = auto_holder.get("auto")
        if auto is None:
            auto = AutoLink(hub.link)
            auto.start()
            auto_holder["auto"] = auto
        return {"ok": True, "auto": True, "current": hub.link.current}
    spec = payload.get("link")
    if not _valid_link_spec(spec):
        return JSONResponse({"ok": False, "error": "bad link spec"}, status_code=400)
    auto = auto_holder.get("auto")
    if auto is not None:
        await auto.stop()
        auto_holder["auto"] = None
    await hub.link.retarget(spec)
    return {"ok": True, "auto": False, "current": hub.link.current}


@app.post("/device/wifi")
async def device_wifi(payload: dict):
    """SDD T1：网页配网入口。ssid UTF-8 字节 1..32、password 0 或 8..64；
    离线 503；密码只在线传输，绝不进日志/数据库。"""
    hub = hub_holder["hub"]
    if hub is None:
        return JSONResponse({"ok": False, "error": "no hub yet"}, status_code=503)
    ssid = payload.get("ssid")
    password = payload.get("password", "")
    if isinstance(ssid, bool) or not isinstance(ssid, str) \
            or isinstance(password, bool) or not isinstance(password, str):
        return JSONResponse({"ok": False, "code": "E_INVALID_TYPE"}, status_code=400)
    ssid_len = len(ssid.encode("utf-8"))
    pass_len = len(password.encode("utf-8"))
    if not (1 <= ssid_len <= 32) or (pass_len != 0 and not (8 <= pass_len <= 64)):
        return JSONResponse({"ok": False, "code": "E_OUT_OF_RANGE"}, status_code=400)
    if not hub.link.connected():
        return JSONResponse({"ok": False, "code": "E_NOT_READY"}, status_code=503)
    try:
        await hub.link.send({"type": "wifi_cfg", "ssid": ssid, "password": password})
    except ConnectionError:
        return JSONResponse({"ok": False, "code": "E_NOT_READY"}, status_code=503)
    log.info("wifi_cfg sent (ssid_len=%d)", ssid_len)  # 密码不落日志（契约）
    return {"ok": True}


@app.post("/voice_text")
async def voice_text(payload: dict):
    """文本直接进语音回合（feed_text → 大脑 → 设备下发）；等本回合完成后返回。"""
    assistant = voice_holder.get("assistant")
    if assistant is None:
        return JSONResponse({"error": "voice disabled"}, status_code=503)
    text = str(payload.get("text", ""))
    await assistant.pipeline.feed_text(text)
    await assistant.drain()
    return JSONResponse({"ok": True, "turn": assistant.turn})


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    hub = hub_holder["hub"]
    if hub is None:
        await ws.close()
        return
    await ws.accept()
    observer_only = (ws.query_params.get("role") == "observer")
    role = await hub.add(ws, observer_only=observer_only)

    async def chat_emit(payload: dict) -> None:
        await ws.send_json(payload)
        p_type = payload.get("type")
        if p_type == "chat_status":
            phase = payload.get("phase")
            sync = {
                "type": "avatar_sync",
                "phase": phase,
                "source": "ai_thinking" if phase == "thinking" else "ai_moving",
            }
            if phase == "thinking":
                sync["emotion"] = "thinking"
            elif payload.get("emotion"):
                # replying/moving 也要带情绪：副屏没有 replying 分支时整帧被丢弃。
                sync["emotion"] = payload["emotion"]
            if payload.get("action"):
                sync["action"] = payload["action"]
            await hub.broadcast(sync, exclude=ws)
        elif p_type == "chat_result":
            await hub.broadcast({
                "type": "avatar_sync",
                "phase": "reply",
                "emotion": payload.get("emotion", "neutral"),
                "text": payload.get("text", ""),
                "action": payload.get("action"),
                "rgb": payload.get("rgb"),
                "source": "ai_reply",
            }, exclude=ws)

    chat = ChatSession(hub, ws, chat_emit, body=lambda: _body_snapshot(hub))
    # 灵魂进化：后台反思日记。构造后挂属性而不是加构造参数——端点里的 ChatSession
    # 允许被替换成签名只有 (hub, ws, emit, body=) 的替身（tests/test_ws_roles.py 钉死）。
    chat.diary = SoulDiary()
    # 相处学习：RewardTracker 与 Hub 共用同一份进程级实例；同样挂属性不改签名。
    chat.reward = hub.reward
    hub.chat_session = chat
    chat_task = None

    async def chat_turn(payload):
        try:
            await chat.run(payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("chat turn failed: %s", type(exc).__name__)
            await ws.send_json({"type": "chat_error", "id": payload.get("id"), "text": "这次没能完成回复，请再试一次。"})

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

            if kind == "controller_takeover":
                await hub.claim(ws)
                # 接管可能被拒（对方正在拖摇杆）：必须回真实角色，否则前端以为拿到了控制权，
                # 表情帧/动作帧照样发不出去，界面却显示「已连接」。
                await ws.send_json(hub.make_hello("controller" if hub.controller is ws else "observer"))
                if hub.controller is not ws:
                    # 接管被拒必须出声（2026-12-07 普查）：否则这一轮聊天/摇杆全部只在网页本地
                    # 演出，真机零表情零动作，而页面零提示。
                    await ws.send_json({"type": "error", "code": "E_TAKEOVER_DENIED", "id": msg.get("id")})
                continue
            is_controller = (hub.controller is ws)

            if kind == "avatar_sync":
                await hub.broadcast(msg, exclude=ws)
                continue
            if kind == "chat":
                if chat_task and not chat_task.done():
                    await ws.send_json({"type": "chat_error", "id": msg.get("id"), "text": "上一条消息还在处理中。"})
                else:
                    chat_task = asyncio.create_task(chat_turn(msg))
                continue
            if kind == "chat_reset":
                if chat_task and not chat_task.done():
                    chat_task.cancel()
                    try:
                        await chat_task
                    except asyncio.CancelledError:
                        pass
                chat.history.clear()
                continue
            if kind == "feedback":
                # 前端埋点（关回复语音 / 手动打断浏览器播报）：只喂相处学习，不下发设备。
                # 必须在这里拦下——落到末尾会当成未知 type 原样转发给固件。
                tracker = getattr(hub, "reward", None)
                what = msg.get("kind")
                if tracker is not None:
                    if what == "mute":
                        tracker.on_mute()
                    elif what in ("barge_in", "interrupt"):
                        tracker.on_barge_in()
                continue

            if kind == "cmd":
                if not is_controller:
                    await ws.send_json({"type": "error", "code": "E_NOT_CONTROLLER", "id": msg.get("id")})
                    continue
                if not hub.link.connected():
                    await ws.send_json({"type": "error", "code": "E_NOT_READY", "id": msg.get("id")})
                    continue
                # Validate here so the browser gets an exact ack/error, and only
                # merged valid commands ever reach the device (no per-frame
                # queued ack on the serial link).
                code, axis = validate_cmd(msg, hub.limits())
                if code:
                    err = {"type": "error", "code": code, "id": msg.get("id")}
                    if axis:
                        err["axis"] = axis
                    await ws.send_json(err)
                    continue
                hub.queue_cmd(ws, msg)
                now = time.monotonic()
                hub.last_cmd_at = now
                await ws.send_json({"type": "queued", "id": msg.get("id"), "depth": 1, "t": now, "rx_t": now})
                continue
            if kind == "ping":
                # 心跳不依赖设备链路：主控/观察者一律回 pong（带回原 id，若有）。
                # 链路未连时不再落无 id 的 E_NOT_READY——前端会把它当成设备回执误报，
                # 每 0.5s 一次的心跳会把真正的原因盖掉。
                pong = {"type": "pong", "t": msg.get("t"), "rx_t": time.monotonic()}
                if msg.get("id") is not None:
                    pong["id"] = msg["id"]
                await ws.send_json(pong)
                continue
            if kind == "state_req":
                if not is_controller:
                    if hub.last_state:
                        await ws.send_json(hub.last_state)
                    continue
                if not hub.link.connected():
                    # 链路未连：优先回最近一次状态；没有就静默（不落 E_NOT_READY 误报）。
                    if isinstance(hub.last_state, dict) and hub.last_state:
                        await ws.send_json(hub.last_state)
                    continue

            if kind in ("volume", "face_target"):
                if not is_controller:
                    await ws.send_json({"type": "error", "code": "E_NOT_CONTROLLER", "id": msg.get("id")})
                    continue
                if kind == "volume":
                    code, axis = validate_volume(msg), None
                else:
                    code, axis = validate_face_target(msg, hub.limits())
                if code:
                    err = {"type": "error", "code": code, "id": msg.get("id")}
                    if axis:
                        err["axis"] = axis        # 与 cmd 路径、固件回执同形
                    await ws.send_json(err)
                    continue

            # 2026-12-07（猎手A 普查）：motion/emotion/rgb/face_pose/face 也要过控制权门禁。
            # 以前只有 cmd/volume/face_target 查，observer 的帧会一路送到设备再被固件
            # E_NOT_CONTROLLER 拒收，而设备错误帧只回 controller——发起者什么都收不到。
            if kind in ("motion", "emotion", "rgb", "face_pose", "face"):
                if not is_controller:
                    await ws.send_json({"type": "error", "code": "E_NOT_CONTROLLER", "id": msg.get("id")})
                    continue

            # BE-2：特权帧必须过控制权门禁——zero_cal 会把当前位姿写成舵机零点，
            # config/wifi_cfg 会改夜间与 Wi-Fi 凭据。未知 type 仍原样下发（A10 留
            # DEC-3 拍板，本轮不加下行白名单）。
            if kind in ("zero_cal", "config", "wifi_cfg") and not is_controller:
                await ws.send_json({"type": "error", "code": "E_NOT_CONTROLLER", "id": msg.get("id")})
                continue
            if not hub.link.connected():
                await ws.send_json({"type": "error", "code": "E_NOT_READY", "id": msg.get("id")})
                continue
            if msg.get("type") == "zero_cal":
                hub.pending_zero_cal_ws = ws
            try:
                await hub.link.send(msg)
            except ConnectionError:
                await ws.send_json({"type": "error", "code": "E_NOT_READY", "id": msg.get("id")})
    except WebSocketDisconnect:
        pass
    finally:
        if chat_task and not chat_task.done():
            chat_task.cancel()
            try:
                await chat_task
            except asyncio.CancelledError:
                pass
        await hub.remove(ws)


if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("STACKCHAN_HOST", "0.0.0.0")
    port = int(os.environ.get("STACKCHAN_PORT", "8765"))
    uvicorn.run(app, host=host, port=port, log_level="info")
