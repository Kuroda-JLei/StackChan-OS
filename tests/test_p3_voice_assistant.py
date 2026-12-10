"""P3 voice_assistant：语音回合集成层（app.py 接线）契约测试。

契约：tests/P3_CONTRACT.md §4。模块缺失时整文件 skip，落地后自动变硬门禁。
运行：python -m pytest tests/test_p3_voice_assistant.py -q
"""

from __future__ import annotations

import asyncio
import math
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "simulator"))

voice_assistant = pytest.importorskip("voice_assistant")
ai_brain = pytest.importorskip("ai_brain")
voice_pipeline = pytest.importorskip("voice_pipeline")
memory_store = pytest.importorskip("memory_store")
reward_tracker = pytest.importorskip("reward_tracker")

CAPS_FULL = {"rgb", "emotion", "night"}


class Rig:
    """一条假设备链路 + 真管线 + 真 SQLite 的回合装置。"""

    def __init__(self, tmp_path, *, caps=None):
        self.sent: list[dict] = []
        self.played: list[str] = []
        self.prompts: list[str] = []

        async def sender(obj):
            self.sent.append(obj)

        async def tts(text):
            self.played.append(text)

        self.store = memory_store.MemoryStore(tmp_path / "mem.db")
        self.pipe = voice_pipeline.VoicePipeline(tts=tts)
        self.va = voice_assistant.VoiceAssistant(
            pipeline=self.pipe, sender=sender, store=self.store,
            caps_provider=lambda: set(CAPS_FULL if caps is None else caps))

    def llm(self, *replies):
        """按顺序返回预置 JSON（用 async 注入点，覆盖真实 await 路径）。"""
        queue = list(replies)
        rig = self

        async def gen(prompt):
            rig.prompts.append(prompt)
            return queue.pop(0) if len(queue) > 1 else queue[0]

        ai_brain.llm_generate = gen
        return self

    async def turn(self, text):
        await self.pipe.feed_text(text)
        await self.va.drain()
        return self

    def close(self):
        self.va.close()


@pytest.fixture(autouse=True)
def _restore_llm_generate():
    """隔离全局注入点：Rig 直接写 ai_brain.llm_generate，测试结束后恢复。

    否则最后一个用例（可能是抛异常的 boom）会泄漏到后续测试文件，造成
    依赖执行顺序的串味（乱序/并行下尤其危险）。
    """
    original = getattr(ai_brain, "llm_generate", None)
    try:
        yield
    finally:
        if original is not None:
            ai_brain.llm_generate = original


@pytest.fixture()
def rig(tmp_path):
    r = Rig(tmp_path)
    try:
        yield r
    finally:
        r.close()


async def test_turn_drives_emotion_action_and_speech(rig):
    rig.llm('{"text":"团子很乖","emotion":"happy","action":"greet"}')
    await rig.turn("让团子打个招呼")   # W8：话语带 ACTION_INTENT 才执行动作

    assert rig.va.turn == 1
    assert any(m.get("type") == "emotion" and m.get("name") == "happy" for m in rig.sent), \
        f"emotion 帧未下发：{rig.sent}"
    cmds = [m for m in rig.sent if m.get("type") == "cmd"]
    expect_frames = len(voice_assistant.ACTION_POSES["greet"])
    assert len(cmds) == expect_frames, f"greet 应下发 {expect_frames} 帧，实际 {cmds}"
    assert all(abs(c["yaw"]) <= 123 and 8 <= c["pitch"] <= 82 for c in cmds), cmds
    assert rig.played == ["团子很乖"], f"TTS 未播放回复：{rig.played}"


async def test_hallucinated_action_without_intent_blocked(rig):
    """W8 幻觉动作防护（2026-12-07 修订，P3_CONTRACT §6.1-7）。

    无用户指令时只有 AUTONOMOUS_ACTIONS 轻量陪伴白名单放行；大动作与方向原语
    仍必须用户明确指令。dance 属大动作，闲聊里 LLM 凭空返回不得下发。
    """
    assert "dance" in voice_assistant.ACTION_WHITELIST, "前置：dance 必须是合法动作"
    assert "dance" not in voice_assistant.AUTONOMOUS_ACTIONS, "前置：dance 不在自主白名单"
    rig.llm('{"text":"团子很乖","emotion":"happy","action":"dance"}')
    await rig.turn("团子在干嘛")
    moved = [m for m in rig.sent if m.get("type") in ("cmd", "motion")]
    assert not moved, f"无动作意图时大动作不得下发：{rig.sent}"


async def test_autonomous_companion_action_allowed_without_intent(rig):
    """P3_CONTRACT §6.1-7：闲聊里 AI 的轻量陪伴动作（greet）允许自主下发。"""
    rig.llm('{"text":"团子很乖","emotion":"happy","action":"greet"}')
    await rig.turn("团子在干嘛")
    cmds = [m for m in rig.sent if m.get("type") == "cmd"]
    expect_frames = len(voice_assistant.ACTION_POSES["greet"])
    assert len(cmds) == expect_frames, \
        f"自主陪伴 greet 应下发 {expect_frames} 帧，实际 {cmds}"


async def test_negation_blocks_action(rig):
    """W8 否定防护：「不要点头」命中 NEGATION，LLM 返回的 nod 也不执行。"""
    rig.llm('{"text":"好的不动","emotion":"neutral","action":"greet"}')
    await rig.turn("不要打招呼")
    assert not [m for m in rig.sent if m.get("type") == "cmd"], \
        f"NEGATION 命中时动作不得下发：{rig.sent}"


async def test_action_whitelist_filters_unknown(rig):
    rig.llm('{"text":"好","emotion":"neutral","action":"backflip"}')
    await rig.turn("来个后空翻")
    assert not [m for m in rig.sent if m.get("type") == "cmd"], \
        f"非白名单 action 不得下发：{rig.sent}"


async def test_emotion_gated_by_device_caps(tmp_path):
    r = Rig(tmp_path, caps={"rgb"})
    try:
        r.llm('{"text":"嗯","emotion":"happy","action":null}')
        await r.turn("在吗")
        assert not [m for m in r.sent if m.get("type") == "emotion"], \
            "设备未声明 emotion 能力时不得下发 emotion 帧"
    finally:
        r.close()


async def test_memory_written_and_affinity_grows(rig):
    rig.llm('{"text":"记住啦","emotion":"surprised","action":null}')
    await rig.turn("我叫阿岚")
    facts = [f["fact"] for f in rig.store.recall(limit=10)]
    assert any("我叫阿岚" in f for f in facts), f"用户事实未落库：{facts}"
    assert any("记住啦" in f for f in facts), f"回复未落库：{facts}"
    assert rig.store.get_affinity() > memory_store.AFFINITY_DEFAULT, "有情绪色彩的回合应涨好感"


async def test_memory_resonance_reaches_prompt(rig):
    """契约 §4.3：历史事实的关键词命中必须进入本节 prompt，否则长期记忆是死数据。"""
    rig.store.remember("用户的猫叫团子", tags=["宠物"])
    rig.llm('{"text":"它今天很有精神","emotion":"happy","action":null}')
    await rig.turn("团子怎么样")
    assert rig.prompts, "未捕获 LLM prompt"
    assert any("团子" in f["fact"] and "猫" in f["fact"] for f in rig.store.recall(limit=10))
    assert "用户的猫叫团子" in rig.prompts[-1], \
        f"历史事实未进入 prompt（关键词共振失效）：{rig.prompts[-1][:160]!r}"


async def test_filtered_action_does_not_grow_affinity(rig):
    """契约 §4.4：被白名单过滤掉的幻觉动作不能刷好感。"""
    base = rig.store.get_affinity()
    rig.llm('{"text":"好","emotion":"neutral","action":"backflip"}')
    await rig.turn("来个后空翻")
    assert rig.store.get_affinity() == base, \
        f"无效动作不得涨好感：{base} -> {rig.store.get_affinity()}"


async def test_memory_hit_outranks_recent(rig):
    """方案 B：关键词命中必须优先于时间序——命中的旧事实即使不在最近 3 条也要进来并排在前。"""
    for i, fact in enumerate([
        "事实0 用户的猫叫团子", "事实1 用户喜欢喝冰美式", "事实2 用户每天跑步五公里",
        "事实3 用户住在杭州", "事实4 用户周末打羽毛球",
    ]):
        rig.store.remember(fact)
    rig.llm('{"text":"团子今天很有精神","emotion":"happy","action":null}')
    await rig.turn("团子怎么样")
    prompt = rig.prompts[-1]
    assert "事实0 用户的猫叫团子" in prompt, f"关键词命中的旧事实未进 prompt：{prompt[:200]!r}"
    assert prompt.index("事实0 用户的猫叫团子") < prompt.index("事实4 用户周末打羽毛球"), \
        "命中项必须排在最近项之前（不得退化为纯时间序）"
    assert prompt.count("事实") <= 3, f"上下文超过 3 条事实：{prompt.count('事实')} 条"


async def test_memory_falls_back_to_recent_without_hit(rig):
    """方案 B 兜底：完全无关键词命中时仍要给最近事实，不能空上下文。"""
    for fact in ["事实0 用户喜欢喝冰美式", "事实1 用户住在杭州", "事实2 用户周末打羽毛球"]:
        rig.store.remember(fact)
    rig.llm('{"text":"嗯嗯","emotion":"neutral","action":null}')
    await rig.turn("帮我想个菜谱")
    prompt = rig.prompts[-1]
    assert prompt.count("事实") >= 1, f"无命中时没有兜底最近事实：{prompt[:200]!r}"
    assert "事实2 用户周末打羽毛球" in prompt, "最近一条事实应在兜底上下文里"


async def test_blank_text_does_not_start_turn(rig):
    rig.llm('{"text":"嗯","emotion":"neutral","action":null}')
    await rig.turn("   \n\t ")
    assert rig.va.turn == 0
    assert not rig.sent and not rig.played


async def test_llm_failure_still_completes_turn(rig):
    def boom(_prompt):
        raise RuntimeError("LLM 500")

    ai_brain.llm_generate = boom
    await rig.turn("在吗")
    assert rig.va.turn == 1
    assert rig.played and rig.played[0].strip(), f"LLM 故障也必须兜底播放：{rig.played}"
    assert [f for f in rig.store.recall(limit=10) if "在吗" in f["fact"]], "兜底回合也要落库"


async def test_concurrent_turns_do_not_deadlock(rig):
    rig.llm('{"text":"好","emotion":"neutral","action":null}')
    await asyncio.gather(rig.pipe.feed_text("第一句"), rig.pipe.feed_text("第二句"))
    await rig.va.drain()
    assert rig.va.turn == 2
    assert rig.pipe.speaking is False


async def test_action_frames_paced_and_complete_for_animation(rig):
    """F5 独立门禁：多帧动作必须逐帧节流且序列完整，否则设备 `submit` 为
    latest-wins/深度 1，只有末帧能在 `step` 时被 latch 成目标，中间位姿被覆盖
    →动作根本不播放（真实、用户可见，非 /state 采样伪影）。

    环境无关的稳健断言（避免 Windows 定时器粒度导致 min(gap) 贴边假红）：
      1) 帧序列与 ACTION_POSES 完全一致（不是只发末帧）；
      2) 配置 ACTION_FRAME_INTERVAL_S 必须 > 2×设备物理步进(10ms)；
      3) 实测帧间隔【中位数】≥ 0.6×配置值，且不存在连发帧(gap≈0)；
      4) 设备级确定性回归：按该节奏喂 sim 设备，yaw 必须可见摆动(换向≥2)；
         若退化回连发则摆幅≈0——直接锁死“用户可见动画”。
    """
    import time

    stamps: list[tuple[float, dict]] = []

    async def timed_send(obj):
        stamps.append((time.monotonic(), obj))

    rig.va._send = timed_send
    rig.llm('{"text":"跳舞","emotion":"happy","action":"dance"}')
    await rig.turn("跳个舞")

    cmds = [(t, o) for (t, o) in stamps if o.get("type") == "cmd"]
    poses = voice_assistant.ACTION_POSES["dance"]
    assert len(cmds) == len(poses), f"dance 应下发 {len(poses)} 帧，实际 {len(cmds)}"
    seq = [(o["yaw"], o["pitch"]) for _, o in cmds]
    assert seq == poses, f"帧序列与位姿定义不符（可能只发了末帧）：{seq}"

    interval = voice_assistant.ACTION_FRAME_INTERVAL_S
    assert interval >= 0.020, f"ACTION_FRAME_INTERVAL_S={interval} 必须 > 2×物理步进(10ms)"
    gaps = [cmds[i + 1][0] - cmds[i][0] for i in range(len(cmds) - 1)]
    median = sorted(gaps)[len(gaps) // 2]
    assert all(g > 0.005 for g in gaps), f"存在几乎连发的帧（未真正逐帧节流）：{gaps}"
    assert median >= interval * 0.6, f"实测中位帧间隔过小，疑似未逐帧节流：median={median:.4f} {gaps}"

    # ---- 设备级确定性回归：脉冲节奏下舵机是否真的左右摆动 ----
    from stackchan_sim import StackChanDevice

    class _Clk:
        def __init__(self):
            self.v = 0.0

        def __call__(self):
            return self.v

        def advance(self, dt):
            self.v += dt

    def _yaw_swings(paced: bool) -> tuple[float, int]:
        clk = _Clk()
        dev = StackChanDevice(clock=clk)
        dev._boot_done = True
        traj: list[float] = []

        def tick(n):
            for _ in range(n):
                dev.step(0.01)
                traj.append(dev.state.yaw)

        if paced:
            stride = max(1, math.ceil(interval / 0.01))  # 每帧后推进≈帧间隔的物理步数
            for i, (y, p) in enumerate(poses):
                if i:
                    tick(stride)
                dev.submit("qa", y, p)
            tick(200)
        else:
            for (y, p) in poses:
                dev.submit("qa", y, p)
            tick(200)
        vy = [traj[i + 1] - traj[i] for i in range(len(traj) - 1)]
        sw = sum(1 for i in range(len(vy) - 1)
                 if (vy[i] > 1e-9 > vy[i + 1]) or (vy[i] < -1e-9 < vy[i + 1]))
        return (max(traj) - min(traj)), sw

    paced_range, paced_sw = _yaw_swings(True)
    assert paced_range > 1.0 and paced_sw >= 2, (
        f"逐帧节奏下舵机应可见摆动，实测摆幅={paced_range:.2f}° 换向={paced_sw}")
    # 反向证明：若退回连发，中间帧被 latest-wins 覆盖，舵机几乎不动
    btob_range, btob_sw = _yaw_swings(False)
    assert btob_range < 0.5 and btob_sw == 0, (
        f"连发应几乎不动（证明 latest-wins 吞中间帧），实测摆幅={btob_range:.2f}° 换向={btob_sw}")


# ---------------- BE-6（2026-12-08 台账）：turn_id / hold_ms / 人格参数 ----------------

async def test_emotion_frame_carries_hold_ms(rig):
    """语音侧 emotion 帧必须带 hold_ms（与 chat_service 同一口径）。"""
    rig.llm('{"text":"团子很乖","emotion":"happy","action":null}')
    await rig.turn("你好")
    emo = [m for m in rig.sent if m.get("type") == "emotion"]
    assert emo, f"emotion 帧未下发：{rig.sent}"
    assert emo[0]["hold_ms"] == voice_assistant._emotion_hold_ms("团子很乖")


async def test_cmd_id_uses_local_turn_id(rig):
    """并发回合下 cmd id 必须用本回合的局部 turn_id，不能读共享 self.turn。"""
    rig.va.turn = 99
    await rig.va._drive_device({"emotion": None, "action": "greet"}, "让团子打个招呼", turn_id=7)
    cmds = [m for m in rig.sent if m.get("type") == "cmd"]
    assert cmds, f"greet 应下发 cmd 帧：{rig.sent}"
    assert all(c["id"] == "v7" for c in cmds), cmds


async def test_reply_receives_persona_kwargs(rig, monkeypatch):
    """语音回合必须把 affinity/stage/body 透传给 ai_brain.reply。"""
    seen = {}

    async def fake_reply(text, **kwargs):
        seen.update(kwargs)
        return {"text": "嗯。", "emotion": "neutral", "action": None, "source": "model"}

    monkeypatch.setattr(voice_assistant.ai_brain, "reply", fake_reply)
    await rig.turn("你好")
    assert {"affinity", "stage", "body"} <= set(seen), f"人格参数未透传：{seen}"
    assert seen["body"] is None, "语音侧无 body provider，必须显式传 None 而不是编造快照"


async def test_turn_registers_policy_for_reward(rig, monkeypatch):
    """语音通路也必须归因：一轮说完落一条待结算，下一轮连聊记到上一轮头上。"""
    monkeypatch.setattr(voice_assistant, 'BANDIT_ON', False)
    tracker = reward_tracker.RewardTracker(store=rig.store, autobind=False)
    rig.va.reward = tracker
    rig.va.period_now = lambda: '深夜'

    rig.llm('{"text":"辛苦啦，先歇会儿。","emotion":"sad","action":"nod"}')
    await rig.turn('今天好累')
    assert tracker.snapshot()['pending'] == 1, '语音回合没有登记策略'

    rig.llm('{"text":"嗯，我在。","emotion":"happy","action":null}')
    await rig.turn('谢谢你')
    tracker.settle_all()

    events = rig.store.rl_events(10)
    first = [e for e in events if e['state'] == '深夜/情绪低落']
    assert first, events
    assert first[0]['strategy'] == 'sad+nod+reply'
    assert 'continue' in first[0]['source']


async def test_turn_registers_bandit_arm(rig):
    """开了 Bandit 后语音也按臂记账：冷启动那次必须标 explore。"""
    tracker = reward_tracker.RewardTracker(store=rig.store, autobind=False)
    rig.va.reward = tracker
    rig.va.period_now = lambda: '深夜'
    rig.llm('{"text":"我在呢。","emotion":"shy","action":null}')
    await rig.turn('今天有点累')
    tracker.settle_all()

    events = rig.store.rl_events(1)
    assert events, '语音回合没有结算流水'
    assert voice_assistant.policy_bandit.key_of(events[0]['strategy']) is not None
    assert 'explore' in events[0]['source']


async def test_persona_degrades_without_store(tmp_path):
    """没有记忆库时人格参数降级为 None，不得抛异常拦住回合。"""
    r = Rig(tmp_path)
    try:
        r.va.store = None
        affinity, stage, body = r.va._persona()
        assert affinity is None and stage is None and body is None
    finally:
        r.close()
