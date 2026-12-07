# -*- coding: utf-8 -*-
"""L8：`/ws` 真实端点的角色语义覆盖（角色分配 / 接管 / 交接 / 观察者门禁 / 聊天并发）。

被测对象是 `backend/app.py` 的真实 `@app.websocket("/ws")` 端点（走完整 lifespan），
不是模拟器：门禁里 `tests/run_p0.py` 不带 `--ws` 跑，「双客户端互斥」打的是它自拉的
模拟服务；`tests/test_p5_device_link.py` 只在单元层用 FakeWs 测 `Hub.claim()`。

覆盖的行为（PROTOCOL.md 规则 4 + app.py 端点注释）：

  - 角色分配：首个连接 controller，其余 observer；`?role=observer` 永不占位。
  - 接管：成功时请求方拿 hello(controller)、原主控收 hello(observer)；原主控正在
    拖摇杆（1.5s 内发过 cmd）或聊天回合进行中时被拒，请求方拿到的是**真实角色**
    hello(observer) + E_TAKEOVER_DENIED（带 id）。
  - 交接：主控断开后，下一个非显式观察者接位并收 hello(controller)。
  - 观察者门禁：cmd/volume/face_target/motion/emotion/rgb/face_pose/face 一律
    E_NOT_CONTROLLER（带 id），先于链路检查、不下设备。
  - 主控直通：合法帧下设备（cmd 走合并队列并回 queued）；非法帧在端点就被拒且不下设备。
  - 广播：avatar_sync 发给其它客户端、不回发给自己。
  - 聊天：并发第二条回「上一条消息还在处理中。」；chat_reset 取消在飞回合并清历史。
  - 协议错误：非 JSON / 非对象 JSON 回 E_BAD_JSON，连接继续可用。

不锁死的行为：controller 的未知 type 帧在链路已连时原样下发设备（后端 /ws 从不
产生 E_UNKNOWN_TYPE）——记在 SDD §十四-9，不写断言以免把现状钉成契约。

设备链路用 FakeLink 替身（不碰真实串口/TCP，不占 8765）。

运行：python -m pytest tests/test_ws_roles.py -q
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

app_module = pytest.importorskip("app")
vision_api = pytest.importorskip("vision_api")
from fastapi.testclient import TestClient  # noqa: E402


class FakeLink:
    """设备链路替身：connected() 由构造参数决定，send 只记录不外发。"""

    def __init__(self, spec: str = "", on_msg=None, *, up: bool = False) -> None:
        self.spec = spec
        self.on_msg = on_msg
        self.up = up
        self.sent: list[dict] = []

    def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    def connected(self) -> bool:
        return self.up

    async def send(self, msg: dict) -> None:
        self.sent.append(msg)

    @property
    def current(self) -> dict:
        return {"id": self.spec, "kind": "tcp", "label": self.spec, "connected": self.up}


class FakeAutoLink:
    """替代 device_discovery.AutoLink：测试里不做任何扫描。"""

    def __init__(self, link) -> None:
        self.link = link

    def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass


def _link_cls(up: bool):
    """按用例需要造「已连 / 未连」的链路替身类（app.py 用位置参数构造）。"""

    class _Link(FakeLink):
        def __init__(self, spec: str = "", on_msg=None) -> None:
            super().__init__(spec, on_msg, up=up)

    return _Link


@contextlib.contextmanager
def _env(monkeypatch, *, up: bool):
    """起真 app（lifespan 造 hub），设备链路换成 FakeLink。"""
    monkeypatch.setattr(app_module, "ManagedLink", _link_cls(up))
    monkeypatch.setattr(app_module, "AutoLink", FakeAutoLink)
    monkeypatch.setattr(app_module, "VOICE_ENABLED", False)
    with TestClient(app_module.app) as client:
        hub = app_module.hub_holder["hub"]
        assert hub is not None
        assert hub.link.connected() is up
        try:
            yield client, hub
        finally:
            app_module.hub_holder["hub"] = None
            vision_api._hub = None


@pytest.fixture()
def env_down(monkeypatch):
    """设备链路未连：角色 / 接管 / 交接 / 聊天并发等不依赖设备的用例。"""
    with _env(monkeypatch, up=False) as pair:
        yield pair


@pytest.fixture()
def env_up(monkeypatch):
    """设备链路已连：门禁与直通用例（要证明帧到底有没有下设备）。"""
    with _env(monkeypatch, up=True) as pair:
        yield pair


class FakeChatSession:
    """ChatSession 替身：run 阻塞到 release 置位，用来钉死并发与 chat_reset。

    签名必须与 app.py 的调用一致：ChatSession(hub, ws, chat_emit, body=...)，
    并且要有 .history（chat_reset 会 clear）。跨 TestClient 线程只用 threading.Event，
    不用 asyncio.Event。
    """

    registry: list = []
    started = threading.Event()
    release = threading.Event()

    def __init__(self, hub, ws, emit, *, body=None) -> None:
        self.hub = hub
        self.ws = ws
        self.emit = emit
        self.body = body
        self.history: list = []
        self.cancelled = False
        FakeChatSession.registry.append(self)

    async def run(self, payload):
        msg_id = payload.get("id")
        self.history.append({"role": "user", "content": payload.get("text", "")})
        await self.emit({"type": "chat_status", "id": msg_id, "phase": "thinking"})
        FakeChatSession.started.set()
        try:
            while not FakeChatSession.release.is_set():
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        self.history.append({"role": "assistant", "content": "ok"})
        await self.emit({"type": "chat_result", "id": msg_id, "text": "ok",
                         "emotion": "neutral", "action": None, "action_status": "none"})


@pytest.fixture()
def fake_chat(monkeypatch):
    """把端点里的 ChatSession 换成可控替身，并给每个用例重置共享状态。"""
    FakeChatSession.registry.clear()
    FakeChatSession.started.clear()
    FakeChatSession.release.clear()
    monkeypatch.setattr(app_module, "ChatSession", FakeChatSession)
    return FakeChatSession


def _recv(ws, timeout: float = 5.0) -> dict:
    """带超时的收帧：服务端不回就报错，而不是把整轮测试挂死。"""
    box: dict = {}

    def _run() -> None:
        try:
            box["msg"] = ws.receive_json()
        except BaseException as exc:  # noqa: BLE001 - 原样抛给主线程
            box["exc"] = exc

    worker = threading.Thread(target=_run, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise AssertionError(f"等待回帧超时（{timeout}s）")
    if "exc" in box:
        raise box["exc"]
    return box["msg"]


def _hello(ws) -> dict:
    hello = _recv(ws)
    assert hello["type"] == "hello"
    return hello


def _expect_pong_next(ws, t: float = 1.0) -> dict:
    """探针：发 ping 后下一个回帧必须是 pong——证明中间没有被偷偷插帧。"""
    ws.send_json({"type": "ping", "t": t})
    frame = _recv(ws)
    assert frame["type"] == "pong", f"期望 pong，实际 {frame!r}"
    assert frame["t"] == t
    return frame


def _wait_until(pred, timeout: float = 5.0) -> None:
    """轮询到条件成立（服务端异步收尾，不能靠固定 sleep 猜时序）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError(f"等待条件超时（{timeout}s）")


def _wait_link(hub, pred, timeout: float = 5.0) -> dict:
    """轮询到设备下行帧里出现满足条件的帧（cmd 走合并队列，有节流）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for msg in list(hub.link.sent):
            if pred(msg):
                return msg
        time.sleep(0.02)
    raise AssertionError(f"等待设备下行帧超时（{timeout}s）")


def _link_types(hub) -> set:
    return {m.get("type") for m in hub.link.sent}


# 观察者门禁覆盖的 8 类帧（id 一帧一个，便于断言回执归因）。
GATED_FRAMES = [
    {"type": "cmd", "id": "g-cmd", "yaw": 0, "pitch": 45},
    {"type": "volume", "id": "g-vol", "value": 40},
    {"type": "face_target", "id": "g-ft", "yaw": 0, "pitch": 45},
    {"type": "motion", "id": "g-mo", "cmd": "nod"},
    {"type": "emotion", "id": "g-em", "name": "happy"},
    {"type": "rgb", "id": "g-rgb", "preset": 3},
    {"type": "face_pose", "id": "g-fp", "params": [12, 8, 20, 0, 0, 0, 0]},
    {"type": "face", "id": "g-face", "on": True},
]
# cmd 单独测（要验 queued 回执 + 合并队列），其余 7 类走「无回执直通」。
PASSTHROUGH_FRAMES = [f for f in GATED_FRAMES if f["type"] != "cmd"]


# ---------------- 角色分配 ----------------

def test_first_connection_takes_controller_slot(env_down):
    client, hub = env_down
    with client.websocket_connect("/ws") as ws:
        hello = _hello(ws)
        assert hello["role"] == "controller"
        assert hub.controller is not None
        assert hub.controller in hub.clients
        assert len(hub.clients) == 1


def test_second_connection_is_observer_and_keeps_controller(env_down):
    client, hub = env_down
    with client.websocket_connect("/ws") as first:
        assert _hello(first)["role"] == "controller"
        ctl = hub.controller
        with client.websocket_connect("/ws") as second:
            assert _hello(second)["role"] == "observer"
            assert hub.controller is ctl
            assert len(hub.clients) == 2


def test_explicit_observer_never_takes_free_slot(env_down):
    client, hub = env_down
    with client.websocket_connect("/ws?role=observer") as ws:
        assert _hello(ws)["role"] == "observer"
        assert hub.controller is None
        ws.send_json({"type": "cmd", "id": "obs-1", "yaw": 0, "pitch": 45})
        frame = _recv(ws)
        assert frame["type"] == "error"
        assert frame["code"] == "E_NOT_CONTROLLER"
        assert frame["id"] == "obs-1"


# ---------------- 接管 ----------------

def test_takeover_moves_slot_and_demotes_previous_controller(env_down):
    client, hub = env_down
    with client.websocket_connect("/ws") as first:
        assert _hello(first)["role"] == "controller"
        ctl = hub.controller
        with client.websocket_connect("/ws") as second:
            assert _hello(second)["role"] == "observer"
            second.send_json({"type": "controller_takeover", "id": "t-1"})
            mine = _recv(second)
            assert mine["type"] == "hello"
            assert mine["role"] == "controller"
            demoted = _recv(first)
            assert demoted["type"] == "hello"
            assert demoted["role"] == "observer"
            assert hub.controller is not ctl
            assert hub.controller in hub.clients
            # 接管后原主控真的被门禁挡住（不只是 hello 改了个字）
            first.send_json({"type": "cmd", "id": "old-1", "yaw": 0, "pitch": 45})
            err = _recv(first)
            assert err["type"] == "error"
            assert err["code"] == "E_NOT_CONTROLLER"
            assert err["id"] == "old-1"


def test_takeover_denied_while_other_controller_is_driving(env_down):
    client, hub = env_down
    with client.websocket_connect("/ws") as first:
        _hello(first)
        with client.websocket_connect("/ws") as second:
            _hello(second)
            hub.last_cmd_at = time.monotonic()   # 原主控刚发过 cmd（正在拖摇杆）
            second.send_json({"type": "controller_takeover", "id": "t-2"})
            hello = _recv(second)
            assert hello["type"] == "hello"
            assert hello["role"] == "observer"   # 不得回 controller 让前端误以为拿到控制权
            err = _recv(second)
            assert err["type"] == "error"
            assert err["code"] == "E_TAKEOVER_DENIED"
            assert err["id"] == "t-2"
            _expect_pong_next(first)             # 原主控没收到降级 hello，主控位没动
            second.send_json({"type": "cmd", "id": "obs-2", "yaw": 0, "pitch": 45})
            gated = _recv(second)
            assert gated["code"] == "E_NOT_CONTROLLER"
            assert gated["id"] == "obs-2"


def test_takeover_denied_while_chat_turn_is_running(env_down):
    client, hub = env_down
    with client.websocket_connect("/ws") as first:
        _hello(first)
        with client.websocket_connect("/ws") as second:
            _hello(second)
            hub.chat_busy_until = time.monotonic() + 30.0   # 聊天回合进行中
            second.send_json({"type": "controller_takeover", "id": "t-3"})
            hello = _recv(second)
            assert hello["type"] == "hello"
            assert hello["role"] == "observer"
            err = _recv(second)
            assert err["type"] == "error"
            assert err["code"] == "E_TAKEOVER_DENIED"
            assert err["id"] == "t-3"


def test_takeover_by_current_controller_keeps_role_without_error(env_down):
    client, hub = env_down
    with client.websocket_connect("/ws") as ws:
        _hello(ws)
        ctl = hub.controller
        ws.send_json({"type": "controller_takeover", "id": "t-4"})
        hello = _recv(ws)
        assert hello["type"] == "hello"
        assert hello["role"] == "controller"
        assert hub.controller is ctl
        _expect_pong_next(ws)   # 中间没有被插 E_TAKEOVER_DENIED


# ---------------- 断开交接 ----------------

def test_controller_disconnect_promotes_next_plain_client(env_down):
    client, hub = env_down
    with client.websocket_connect("/ws") as first:
        assert _hello(first)["role"] == "controller"
        ctl = hub.controller
        with client.websocket_connect("/ws") as second:
            assert _hello(second)["role"] == "observer"
            first.close()
            promoted = _recv(second)
            assert promoted["type"] == "hello"
            assert promoted["role"] == "controller"
            assert hub.controller is not ctl
            assert hub.controller in hub.clients
            # 接位后真的能发指令：链路未连时回 E_NOT_READY，说明过了角色门禁
            second.send_json({"type": "cmd", "id": "new-1", "yaw": 0, "pitch": 45})
            frame = _recv(second)
            assert frame["type"] == "error"
            assert frame["code"] == "E_NOT_READY"
            assert frame["id"] == "new-1"


def test_explicit_observer_is_never_promoted(env_down):
    client, hub = env_down
    with client.websocket_connect("/ws") as first:
        _hello(first)
        with client.websocket_connect("/ws?role=observer") as obs:
            _hello(obs)
            first.close()
            _wait_until(lambda: hub.controller is None)   # 没有可接位的客户端
            _expect_pong_next(obs)                       # 观察者不收 hello
            assert hub.controller is None
            obs.send_json({"type": "cmd", "id": "obs-3", "yaw": 0, "pitch": 45})
            err = _recv(obs)
            assert err["code"] == "E_NOT_CONTROLLER"
            assert err["id"] == "obs-3"


# ---------------- 观察者门禁 ----------------

@pytest.mark.parametrize("frame", GATED_FRAMES, ids=[f["type"] for f in GATED_FRAMES])
def test_observer_frame_is_rejected_and_never_reaches_device(env_up, frame):
    client, hub = env_up
    with client.websocket_connect("/ws") as ctl:
        _hello(ctl)
        with client.websocket_connect("/ws") as obs:
            _hello(obs)
            obs.send_json(dict(frame))
            err = _recv(obs)
            assert err["type"] == "error"
            assert err["code"] == "E_NOT_CONTROLLER"
            assert err["id"] == frame["id"]
            _expect_pong_next(obs)   # 只回一帧，不补 E_NOT_READY 之类
            assert frame["type"] not in _link_types(hub)


def test_observer_gate_precedes_link_check(env_down):
    """链路未连时观察者拿到的仍是 E_NOT_CONTROLLER（角色门禁在链路检查之前）。"""
    client, _hub = env_down
    with client.websocket_connect("/ws") as ctl:
        _hello(ctl)
        with client.websocket_connect("/ws") as obs:
            _hello(obs)
            obs.send_json({"type": "cmd", "id": "obs-4", "yaw": 0, "pitch": 45})
            err = _recv(obs)
            assert err["code"] == "E_NOT_CONTROLLER"
            assert err["id"] == "obs-4"


# ---------------- 主控直通 ----------------

def test_controller_cmd_is_queued_and_reaches_device(env_up):
    client, hub = env_up
    with client.websocket_connect("/ws") as ws:
        _hello(ws)
        ws.send_json({"type": "cmd", "id": "c-1", "yaw": 10, "pitch": 45})
        ack = _recv(ws)
        assert ack["type"] == "queued"
        assert ack["id"] == "c-1"
        assert ack["depth"] == 1
        assert isinstance(ack["t"], (int, float))
        assert isinstance(ack["rx_t"], (int, float))
        got = _wait_link(hub, lambda m: m.get("type") == "cmd" and m.get("id") == "c-1")
        assert got["yaw"] == 10


def test_controller_cmd_refreshes_takeover_quiet_window(env_up):
    client, hub = env_up
    assert hub.last_cmd_at == 0.0
    with client.websocket_connect("/ws") as ws:
        _hello(ws)
        ws.send_json({"type": "cmd", "id": "c-2", "yaw": 0, "pitch": 45})
        _recv(ws)   # queued：回执发出时 last_cmd_at 已刷新
        assert hub.last_cmd_at > 0.0


@pytest.mark.parametrize("frame", PASSTHROUGH_FRAMES,
                         ids=[f["type"] for f in PASSTHROUGH_FRAMES])
def test_controller_frame_reaches_device_without_error(env_up, frame):
    client, hub = env_up
    with client.websocket_connect("/ws") as ws:
        _hello(ws)
        ws.send_json(dict(frame))
        _expect_pong_next(ws)   # 这些帧本来就不回执；中间被插 error 就算失败
        got = _wait_link(hub, lambda m: m.get("type") == frame["type"])
        assert got["id"] == frame["id"]


def test_invalid_cmd_is_rejected_at_endpoint_and_never_reaches_device(env_up):
    client, hub = env_up
    with client.websocket_connect("/ws") as ws:
        _hello(ws)
        ws.send_json({"type": "cmd", "id": "bad-1", "yaw": 0, "pitch": 200})
        err = _recv(ws)
        assert err["type"] == "error"
        assert err["code"] == "E_OUT_OF_RANGE"
        assert err["axis"] == "pitch"
        assert err["id"] == "bad-1"
        _expect_pong_next(ws)
        assert "cmd" not in _link_types(hub)


# ---------------- 广播 ----------------

def test_avatar_sync_reaches_other_clients_but_not_sender(env_down):
    client, _hub = env_down
    with client.websocket_connect("/ws") as ctl:
        _hello(ctl)
        with client.websocket_connect("/ws?role=observer") as obs:
            _hello(obs)
            ctl.send_json({"type": "avatar_sync", "phase": "reply",
                           "text": "hi", "source": "ai_reply"})
            got = _recv(obs)
            assert got["type"] == "avatar_sync"
            assert got["text"] == "hi"
            assert got["source"] == "ai_reply"
            _expect_pong_next(ctl)   # 不回发给自己


# ---------------- 聊天并发与复位 ----------------

def test_second_chat_while_running_gets_busy_error(env_down, fake_chat):
    client, _hub = env_down
    with client.websocket_connect("/ws") as ws:
        _hello(ws)
        ws.send_json({"type": "chat", "id": "m-1", "text": "第一句"})
        assert fake_chat.started.wait(5.0)
        assert _recv(ws)["type"] == "chat_status"
        ws.send_json({"type": "chat", "id": "m-2", "text": "第二句"})
        busy = _recv(ws)
        assert busy["type"] == "chat_error"
        assert busy["id"] == "m-2"
        assert busy["text"] == "上一条消息还在处理中。"
        fake_chat.release.set()
        done = _recv(ws)
        assert done["type"] == "chat_result"
        assert done["id"] == "m-1"


def test_chat_reset_cancels_running_turn_and_clears_history(env_down, fake_chat):
    client, _hub = env_down
    with client.websocket_connect("/ws") as ws:
        _hello(ws)
        session = fake_chat.registry[0]
        ws.send_json({"type": "chat", "id": "m-1", "text": "第一句"})
        assert fake_chat.started.wait(5.0)
        assert _recv(ws)["type"] == "chat_status"
        assert session.history   # 回合已经写进历史
        ws.send_json({"type": "chat_reset"})
        _wait_until(lambda: session.cancelled and not session.history)
        assert session.cancelled is True
        assert session.history == []
        _expect_pong_next(ws)   # 被取消的回合不会再补 chat_result
        # 复位后槽位空出来：下一条 chat 正常受理（不再回「还在处理中」）
        fake_chat.started.clear()
        fake_chat.release.set()
        ws.send_json({"type": "chat", "id": "m-2", "text": "第二句"})
        assert fake_chat.started.wait(5.0)
        frame = _recv(ws)
        assert frame["type"] == "chat_status"
        assert frame["id"] == "m-2"


def test_chat_reset_without_running_turn_is_silent(env_down, fake_chat):
    client, _hub = env_down
    with client.websocket_connect("/ws") as ws:
        _hello(ws)
        session = fake_chat.registry[0]
        session.history.append({"role": "user", "content": "残留"})
        ws.send_json({"type": "chat_reset"})
        _wait_until(lambda: not session.history)
        assert session.history == []
        _expect_pong_next(ws)   # 没有在飞回合：不回任何帧


def test_observer_chat_is_not_rejected_by_role_gate(env_down, fake_chat):
    """chat 不查角色：观察者也能发起回合（执行层再降级，不在端点拒收）。"""
    client, _hub = env_down
    with client.websocket_connect("/ws") as ctl:
        _hello(ctl)
        with client.websocket_connect("/ws?role=observer") as obs:
            _hello(obs)
            obs.send_json({"type": "chat", "id": "m-3", "text": "观察者发言"})
            assert fake_chat.started.wait(5.0)
            frame = _recv(obs)
            assert frame["type"] == "chat_status"
            assert frame["id"] == "m-3"
            fake_chat.release.set()
            # 主控窗口同步收到 avatar_sync（chat_emit 的跨窗口广播）
            sync = _recv(ctl)
            assert sync["type"] == "avatar_sync"
            assert sync["phase"] == "thinking"


# ---------------- 协议错误 ----------------

def test_non_json_and_non_object_frames_get_e_bad_json(env_down):
    client, _hub = env_down
    with client.websocket_connect("/ws") as ws:
        _hello(ws)
        ws.send_text("这不是 JSON")
        first = _recv(ws)
        assert first["type"] == "error"
        assert first["code"] == "E_BAD_JSON"
        ws.send_text("[1, 2, 3]")
        second = _recv(ws)
        assert second["type"] == "error"
        assert second["code"] == "E_BAD_JSON"
        _expect_pong_next(ws)   # 连接继续可用
