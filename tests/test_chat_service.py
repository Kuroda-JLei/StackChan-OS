import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import chat_service
import memory_store
from chat_service import ChatSession, parse_motion


@pytest.mark.parametrize(('text', 'action'), [
    ('向左转头', 'look:left'), ('往右看看', 'look:right'), ('点点头', 'nod'),
    ('转转头', 'shake_head'), ('回正', 'look:center'), ('抬头', 'look:up'),
    ('低头', 'look:down'), ('稍微向左一点', 'nudge:left:稍微'),
    ('你好', None), ('不要转头', None), ('别向左转头', None),
])
def test_motion_intents(text, action):
    assert parse_motion(text) == action


@pytest.fixture(autouse=True)
def _offline_brain(monkeypatch):
    """SDD §五-3 之后动作词也走大模型：默认注入离线桩，测试不碰网络。

    用例自己 monkeypatch ai_brain.reply 时以用例为准（后写覆盖先写）。
    """
    async def reply(text, **kwargs):
        return {'text': '好的。', 'emotion': 'happy', 'action': None, 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)


class Rig:
    def __init__(self, connected=True, controller=True, feedback=True, motion_reject=False):
        self.frames = []
        self.messages = []
        self.ws = object()
        self.connected = connected
        self.feedback = feedback
        self.motion_reject = motion_reject
        self.hub = SimpleNamespace(
            controller=self.ws if controller else object(),
            device_hello={'caps': ['emotion'], 'fw': 'test-device'},
            last_state={'yaw': 0, 'pitch': 45, 'battery': 87},
            last_state_at=time.monotonic(),
            last_error=None,
            last_error_at=0.0,
            limits=lambda: {'yaw': [-128, 128], 'pitch': [3, 73]},
        )
        self.hub.link = SimpleNamespace(connected=lambda: self.connected, send=self.send)
        self.store = memory_store.MemoryStore(':memory:')
        self.session = ChatSession(self.hub, self.ws, self.emit, settle_timeout=.08, store=self.store)

    async def send(self, frame):
        self.frames.append(frame)
        if frame['type'] == 'cmd' and self.feedback:
            self.hub.last_state.update(yaw=frame['yaw'], pitch=frame['pitch'])
            self.hub.last_state_at = time.monotonic()
        if frame['type'] == 'motion':
            # 模拟固件 state_task 20Hz 推送：上报的 motion 可能是上一步的残留值，
            # 但 last_state_at 始终新鲜——这正是 P1-1 谎报到位的成因。
            self.hub.last_state['motion'] = 'gesture'
            self.hub.last_state_at = time.monotonic()
            if self.motion_reject:
                # 固件忙时回 error 帧（control.cpp -> E_BAD_STATE），state 保持不变。
                self.hub.last_error = {'type': 'error', 'code': 'E_BAD_STATE'}
                self.hub.last_error_at = time.monotonic()

    async def emit(self, frame):
        self.messages.append(frame)


async def test_direct_motion_sends_real_frames_and_waits_for_feedback():
    rig = Rig()
    await rig.session.run({'id': 'a', 'text': '转转头'})
    commands = [f for f in rig.frames if f['type'] == 'cmd']
    assert len(commands) == len(chat_service._poses_for('shake_head', 0, 45))
    assert commands[0]['yaw'] > 0 > commands[1]['yaw']
    assert commands[-1]['yaw'] == 0
    assert rig.messages[-1]['action_status'] == 'confirmed'
    assert rig.messages[-1]['source'] == 'model'      # SDD §五-3：文案由 AI 人格生成
    assert rig.messages[-1]['text'] == '好的。'


@pytest.mark.parametrize(('connected', 'controller', 'status'), [
    (False, True, 'offline'), (True, False, 'observer'),
])
async def test_no_device_or_no_control_never_claims_action(connected, controller, status):
    rig = Rig(connected=connected, controller=controller)
    await rig.session.run({'id': 'a', 'text': '向左转头'})
    assert not rig.frames
    assert rig.messages[-1]['action_status'] == status


async def test_no_telemetry_is_unconfirmed():
    rig = Rig(feedback=False)
    await rig.session.run({'id': 'a', 'text': '向左转头'})
    assert rig.messages[-1]['action_status'] == 'unconfirmed'


async def test_accepted_motion_is_confirmed_via_motion_channel():
    """设备有 motion 能力时直发一帧 motion{cmd}，state 报 gesture 即确认到位。"""
    rig = Rig()
    rig.hub.device_hello = {'caps': ['emotion', 'motion'], 'fw': 'test-device'}
    await rig.session.run({'id': 'mv1', 'text': '点点头'})
    assert [f['cmd'] for f in rig.frames if f['type'] == 'motion'] == ['nod']
    assert not [f for f in rig.frames if f['type'] == 'cmd']
    assert rig.messages[-1]['action_status'] == 'confirmed'


async def test_busy_device_rejection_is_never_reported_as_confirmed():
    """P1-1：设备忙回 E_BAD_STATE，而 state.motion 仍是上一步的 gesture、时间戳又新鲜。

    修复前只查 state.motion → action_status 谎报 confirmed（回执显示「设备回报到位」）。
    现在必须认显式拒收：判失败、话术归因如实，且立刻返回不等满窗口。
    """
    rig = Rig(motion_reject=True)
    rig.hub.device_hello = {'caps': ['emotion', 'motion'], 'fw': 'test-device'}
    rig.hub.last_state['motion'] = 'gesture'          # 上一步残留
    started = time.monotonic()
    await rig.session.run({'id': 'mv2', 'text': '转转头'})
    assert rig.messages[-1]['action_status'] != 'confirmed'
    assert '摇头没做成' in rig.messages[-1]['text']
    assert '没回报到位' in rig.messages[-1]['text']   # 在线却被拒：不许说成「没连上」
    assert time.monotonic() - started < .5            # 认拒收即返回


async def test_low_battery_stays_inside_restricted_travel():
    rig = Rig()
    rig.hub.last_state['battery'] = 10
    rig.hub.last_state['pitch'] = 80
    await rig.session.run({'id': 'a', 'text': '抬头'})
    commands = [f for f in rig.frames if f['type'] == 'cmd']
    assert all(-40 <= f['yaw'] <= 40 and 25 <= f['pitch'] <= 65 for f in commands)


async def test_chat_uses_existing_brain_and_returns_reply(monkeypatch):
    rig = Rig(connected=False)
    async def reply(text, **kwargs):
        return {'text': '你好，我在这里。', 'emotion': 'happy', 'action': None, 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 'a', 'text': '你好'})
    assert rig.messages[-1]['text'] == '你好，我在这里。'
    assert rig.messages[-1]['source'] == 'model'
    assert not rig.frames


@pytest.mark.parametrize('text', ['', '   ', None, [], 'a' * 2001])
async def test_invalid_message_never_reaches_device(text):
    rig = Rig()
    await rig.session.run({'id': 'a', 'text': text})
    assert rig.messages[-1]['type'] == 'chat_error'
    assert not rig.frames


async def test_disconnect_mid_sequence_stops_remaining_frames():
    rig = Rig()
    original_send = rig.send
    async def send(frame):
        await original_send(frame)
        if frame['type'] == 'cmd':
            rig.connected = False
    rig.hub.link.send = send
    await rig.session.run({'id': 'a', 'text': '转转头'})
    assert len([f for f in rig.frames if f['type'] == 'cmd']) == 1
    assert rig.messages[-1]['action_status'] == 'offline'


async def test_model_cannot_claim_disconnected_action_completed(monkeypatch):
    rig = Rig(connected=False)
    async def reply(text, **kwargs):
        return {'text': '已经跳完啦。', 'emotion': 'happy', 'action': 'dance', 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 'a', 'text': '跳个舞吧'})
    assert rig.messages[-1]['action_status'] == 'offline'
    assert '已经跳完' not in rig.messages[-1]['text']


async def test_losing_control_while_waiting_stops_sequence():
    rig = Rig(feedback=False)
    original_send = rig.send
    async def send(frame):
        await original_send(frame)
        if frame['type'] == 'cmd':
            rig.hub.controller = object()
    rig.hub.link.send = send
    await rig.session.run({'id': 'a', 'text': '转转头'})
    assert rig.messages[-1]['action_status'] == 'observer'
    assert len([f for f in rig.frames if f['type'] == 'cmd']) == 1


async def test_cancel_stops_remaining_frames():
    rig = Rig(feedback=False)
    task = asyncio.create_task(rig.session.run({'id': 'a', 'text': '转转头'}))
    await asyncio.sleep(.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len([f for f in rig.frames if f['type'] == 'cmd']) == 1


# ---------------------------------------------------------------------------
# 长期记忆接入（契约 P3 §5）
# ---------------------------------------------------------------------------

async def test_memory_facts_injected_into_context(monkeypatch):
    rig = Rig(connected=False)
    rig.store.remember('用户喜欢蓝色的灯', tags=['偏好'])
    captured = {}
    async def reply(text, **kwargs):
        captured['context'] = kwargs.get('context')
        return {'text': '记得，蓝色的灯。', 'emotion': 'happy', 'action': None, 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 'm1', 'text': '我想看蓝色的海'})
    ctx = captured['context']
    assert ctx and ctx[-1]['content'] == '用户喜欢蓝色的灯'   # 记忆排尾部紧邻当前话语


async def test_turn_persists_facts_and_grows_affinity(monkeypatch):
    rig = Rig(connected=False)
    async def reply(text, **kwargs):
        return {'text': '好呀', 'emotion': 'happy', 'action': None, 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    before = rig.store.get_affinity()
    await rig.session.run({'id': 'm2', 'text': '今天天气不错'})
    facts = [r['fact'] for r in rig.store.recall(limit=10)]
    assert any(f.startswith('用户说：今天天气不错') for f in facts)
    assert any(f.startswith('我回应（happy）：好呀') for f in facts)
    assert rig.store.get_affinity() == pytest.approx(before + 0.5)


async def test_pure_neutral_turn_gains_no_affinity(monkeypatch):
    rig = Rig(connected=False)
    async def reply(text, **kwargs):
        return {'text': '嗯', 'emotion': 'neutral', 'action': None, 'source': 'fallback'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    before = rig.store.get_affinity()
    await rig.session.run({'id': 'm3', 'text': '哦'})
    assert rig.store.get_affinity() == pytest.approx(before)
    facts = [r['fact'] for r in rig.store.recall(limit=10)]
    assert any(f.startswith('用户说：哦') for f in facts)   # 事实照落，好感不涨


async def test_recall_failure_degrades_but_turn_completes(monkeypatch):
    rig = Rig(connected=False)
    def boom(*args, **kwargs):
        raise RuntimeError('db gone')
    monkeypatch.setattr(rig.store, 'recall', boom)
    async def reply(text, **kwargs):
        return {'text': '在的。', 'emotion': 'happy', 'action': None, 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 'm4', 'text': '还记得我吗'})
    assert rig.messages[-1]['type'] == 'chat_result'
    assert rig.messages[-1]['text'] == '在的。'


async def test_command_turn_also_remembers():
    rig = Rig()
    await rig.session.run({'id': 'c1', 'text': '点点头'})
    facts = [r['fact'] for r in rig.store.recall(limit=10)]
    assert any(f.startswith('用户说：点点头') for f in facts)
    assert any(f.startswith('我回应（happy）：') for f in facts)


def test_get_store_failure_degrades_to_none(monkeypatch, tmp_path):
    monkeypatch.setattr(chat_service, '_default_store', None)
    monkeypatch.setattr(chat_service, '_default_store_failed', False)
    monkeypatch.setenv('STACKCHAN_DATA_DIR', str(tmp_path))
    (tmp_path / 'memory.db').write_bytes(b'definitely not a sqlite db')
    assert chat_service.get_store() is None
    assert chat_service._default_store_failed is True   # 不重复尝试，不炸聊天


# ---------------------------------------------------------------------------
# 多步组合动作（契约 P3 §6）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(('text', 'steps'), [
    ('点点头然后摇摇头', ['nod', 'shake_head']),
    ('点头和摇头', ['nod', 'shake_head']),
    ('向左转，再向右转然后回正', ['look:left', 'look:right', 'look:center']),
    ('然后点点头', ['nod']),
    ('不要点头然后摇头', []),
    ('点点头，点点头', ['nod', 'nod']),
    ('跳个舞然后唱个歌', ['dance', 'sing']),
    ('摇摇头接着跳舞再点点头然后抬头然后低头',
     ['shake_head', 'dance', 'nod', 'look:up', 'look:down']),   # N71 上限 6 步
])
def test_parse_motions_combo(text, steps):
    assert chat_service.parse_motions(text) == steps


def test_parse_motion_is_first_step():
    assert parse_motion('点点头然后摇摇头') == 'nod'
    assert parse_motion('不要点头') is None


async def test_combo_executes_steps_in_order():
    rig = Rig()
    await rig.session.run({'id': 'cb1', 'text': '点点头然后摇摇头'})
    seq = [(f['yaw'], f['pitch']) for f in rig.frames if f['type'] == 'cmd']
    expect = (chat_service._poses_for('nod', 0, 45)
              + chat_service._poses_for('shake_head', 0, 45))
    assert seq == expect
    moving = [m for m in rig.messages if m.get('phase') == 'moving']
    assert [m['action'] for m in moving] == ['nod', 'shake_head']
    result = rig.messages[-1]
    assert result['action_status'] == 'confirmed'
    assert result['action'] == 'shake_head'
    assert result['action_label'] == '点头 → 摇头'
    assert result['action_steps'] == ['nod', 'shake_head']


async def test_combo_aborts_after_two_consecutive_failures():
    """N71：单步失败跳过继续，连续 2 步失败整条中止并回 neutral（不重试、不排队）。"""
    rig = Rig(feedback=False)
    await rig.session.run({'id': 'cb2', 'text': '点点头然后摇摇头'})
    commands = [f for f in rig.frames if f['type'] == 'cmd']
    # nod 首帧等不到反馈记 unconfirmed（1 帧）-> 继续 shake_head 同样失败 ->
    # 连续 2 步失败中止并补一帧 neutral(0,45)。
    assert len(commands) == 3
    assert (commands[-1]['yaw'], commands[-1]['pitch']) == (0, 45)
    assert rig.messages[-1]['action_status'] == 'unconfirmed'
    assert rig.messages[-1]['action'] == 'shake_head'   # 计划末步
    assert '摇头没做成' in rig.messages[-1]['text']   # 失败话术取最后一个失败步


async def test_combo_affinity_grows_once():
    rig = Rig()
    before = rig.store.get_affinity()
    await rig.session.run({'id': 'cb3', 'text': '点点头然后摇摇头'})
    assert rig.store.get_affinity() == pytest.approx(before + 0.5)


async def test_casual_chat_runs_ai_light_action(monkeypatch):
    """SDD §五-1：闲聊里 AI 的轻量伴随动作（nod/tilt/greet/think）放行。"""
    rig = Rig()
    async def reply(text, **kwargs):
        return {'text': '嘿！你好呀，今天过得怎么样？', 'emotion': 'happy', 'action': 'greet', 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 'ch1', 'text': '你好呀'})
    msg = rig.messages[-1]
    assert msg['text'] == '嘿！你好呀，今天过得怎么样？'
    assert msg['emotion'] == 'happy'
    assert msg['action'] == 'greet'
    assert msg['action_status'] == 'confirmed'
    # 设备未声明 motion 能力时手势回落逐帧 cmd；总之必须真的下发了动作帧。
    assert [f for f in rig.frames if f['type'] in ('motion', 'cmd')]


async def test_casual_chat_still_blocks_heavy_ai_action(monkeypatch):
    """大动作（dance/sing/snooze/scan）与方向原语必须用户明确指令才执行。

    说话期系统级伴随动作仍会补一个轻量动作，但绝不能是 dance。
    """
    rig = Rig()
    async def reply(text, **kwargs):
        return {'text': '好呀。', 'emotion': 'happy', 'action': 'dance', 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 'ch2', 'text': '今天天气不错'})
    await asyncio.sleep(0.05)   # 伴随动作 fire-and-forget：给它一个调度点
    msg = rig.messages[-1]
    assert msg['action'] is None
    sent = [f for f in rig.frames if f['type'] in ('motion', 'cmd')]
    assert sent, '大动作被拦时仍应补一个说话期伴随动作（空列表会让这条断言恒真）'
    assert all(f.get('cmd') != 'dance' for f in sent)


async def test_negation_blocks_ai_light_action(monkeypatch):
    """用户明确否定时，AI 的伴随动作一律不下发。"""
    rig = Rig()
    async def reply(text, **kwargs):
        return {'text': '好，不动。', 'emotion': 'neutral', 'action': 'nod', 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 'ch3', 'text': '别点头'})
    msg = rig.messages[-1]
    assert msg['action'] is None
    assert not [f for f in rig.frames if f['type'] in ('motion', 'cmd')]


async def test_command_turn_falls_back_to_template_when_llm_down(monkeypatch):
    """大模型不可用时指令仍有回应：回落逐动作话术，source=command。"""
    rig = Rig()
    async def reply(text, **kwargs):
        return {'text': '我在的。', 'emotion': 'neutral', 'action': None, 'source': 'fallback'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 'cmd1', 'text': '点点头'})
    msg = rig.messages[-1]
    assert msg['source'] == 'command'
    assert msg['text'] == chat_service._reply_of('nod')
    assert msg['action'] == 'nod'


async def test_reply_is_emitted_before_ai_action_runs(monkeypatch):
    """SDD §五-4：先出口再动——replying 帧必须早于 moving 帧。"""
    rig = Rig()
    async def reply(text, **kwargs):
        return {'text': '嗯，我在听。', 'emotion': 'happy', 'action': 'tilt', 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 'ord1', 'text': '你在听吗'})
    phases = [m.get('phase') for m in rig.messages if m.get('type') == 'chat_status']
    assert phases.index('replying') < phases.index('moving')
    replying = next(m for m in rig.messages if m.get('phase') == 'replying')
    assert replying['text'] == '嗯，我在听。'

async def test_single_frame_window_matches_contract_without_test_override():
    """D3 护栏：生产默认 settle_timeout=None 时，单帧 look 只等契约窗口 2.0s。

    Rig 固定 .08 是加速用的，会掩盖生产路径——这里必须用默认值实测耗时。
    """
    rig = Rig(feedback=False)
    session = ChatSession(rig.hub, rig.ws, rig.emit, store=rig.store)   # 不传 settle_timeout
    started = time.monotonic()
    await session.run({'id': 'w1', 'text': '向左转头'})
    elapsed = time.monotonic() - started
    assert 1.8 <= elapsed <= 2.8, f'单帧窗口应约 2.0s（契约 max(2*duration,2000)），实测 {elapsed:.2f}s'


async def test_failed_motion_recovers_neutral_with_center_true():
    """D-1 护栏：回正帧必须带 center:true；缺了它固件置 manual_hold_、待机被锁死。"""
    rig = Rig(feedback=False)
    await rig.session.run({'id': 'n1', 'text': '点点头然后摇摇头'})   # 连续 2 步失败才中止
    neutral = [f for f in rig.frames if f['type'] == 'cmd' and f.get('id') == 'neutral']
    assert neutral, f'连续失败后应回正，实际帧：{rig.frames}'
    assert neutral[-1].get('center') is True


async def test_persona_stage_and_body_are_injected_into_reply(monkeypatch):
    """P6/N52：回合把好感阶段（带迟滞）与身体快照送进 ai_brain.reply。"""
    seen = []

    async def reply(text, **kwargs):
        seen.append(kwargs)
        return {'text': '嗯。', 'emotion': 'neutral', 'action': None}

    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    rig = Rig()
    monkeypatch.setattr(rig.store, 'get_affinity', lambda: 72.0)
    await rig.session.run({'id': 'p1', 'text': '你好'})
    assert seen[-1]['affinity'] == 72.0
    assert seen[-1]['stage'] == '亲密'          # 70+ 立即入亲密
    assert seen[-1]['body'] is None             # 未装配 body provider 时不编造快照

    # 跌到 60：裁决「只升不降」——降级分支已删，好感回落不改变阶段。
    monkeypatch.setattr(rig.store, 'get_affinity', lambda: 60.0)
    stages = []
    for idx in range(3):
        await rig.session.run({'id': f'p{idx}', 'text': '你好'})
        stages.append(seen[-1]['stage'])
    assert stages == ['亲密', '亲密', '亲密'], f'不得降级，实得 {stages}'


async def test_persona_failure_never_blocks_the_turn(monkeypatch):
    """P6：好感读取抛错只降级为空，回合照常完成（不得冒到 WS/HTTP 层）。"""
    def boom():
        raise RuntimeError('db gone')

    rig = Rig(connected=False)
    monkeypatch.setattr(rig.store, 'get_affinity', boom)
    await rig.session.run({'id': 'p9', 'text': '你好'})
    assert rig.messages[-1]['type'] == 'chat_result'


async def test_streaming_first_sentence_emits_one_early_replying(monkeypatch):
    """SDD 4-1 阶段 A：流式凑齐首句就先发一帧 replying，不等整段；每轮只发一次。"""
    import ai_brain
    monkeypatch.setattr('chat_service.ai_brain.reply', ai_brain._DEFAULT_REPLY)

    async def reply_stream(text, **kwargs):
        cb = kwargs.get('on_sentence')
        if cb is not None:
            await cb('我在听你说呢。', 'happy')
        return {'text': '我在听你说呢。今天过得怎么样？', 'emotion': 'happy',
                'action': None, 'source': 'model'}

    monkeypatch.setattr('chat_service.ai_brain.reply_stream', reply_stream)
    rig = Rig()
    await rig.session.run({'id': 's1', 'text': '在吗'})
    early = [f for f in rig.messages
             if f.get('type') == 'chat_status' and f.get('phase') == 'replying']
    assert len(early) == 1                     # 只发一次，不与「有动作才发」那条重复
    assert early[0]['text'] == '我在听你说呢。'
    assert early[0]['emotion'] == 'happy'
    assert rig.messages[-1]['type'] == 'chat_result'
    assert rig.messages[-1]['text'] == '我在听你说呢。今天过得怎么样？'



async def test_speaking_turn_always_moves_the_head(monkeypatch):
    """模型不配动作时系统补一个说话期伴随动作，nod/tilt 交替不重复。"""
    rig = Rig()
    rig.hub.device_hello = {'caps': ['emotion', 'motion'], 'fw': 'test-device'}
    async def reply(text, **kwargs):
        return {'text': '今天天气不错呀。', 'emotion': 'happy', 'action': None, 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 'sp1', 'text': '今天天气怎么样'})
    await asyncio.sleep(0.05)   # 伴随动作 fire-and-forget：给它一个调度点
    assert [f['cmd'] for f in rig.frames if f['type'] == 'motion'] == ['nod']
    rig.hub.last_state['motion'] = 'idle'      # 设备回放结束
    await rig.session.run({'id': 'sp2', 'text': '那明天呢'})
    await asyncio.sleep(0.05)
    assert [f['cmd'] for f in rig.frames if f['type'] == 'motion'] == ['nod', 'tilt']


async def test_negation_blocks_speaking_companion(monkeypatch):
    """用户明确否定时，系统的说话期伴随动作也不许补。"""
    rig = Rig()
    rig.hub.device_hello = {'caps': ['emotion', 'motion'], 'fw': 'test-device'}
    async def reply(text, **kwargs):
        return {'text': '好，不动。', 'emotion': 'neutral', 'action': None, 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 'sp3', 'text': '别乱动'})
    await asyncio.sleep(0.05)   # 不补也可能是「还没调度到」，必须先让出调度点再断言
    assert not [f for f in rig.frames if f['type'] in ('motion', 'cmd')]


async def test_busy_device_skips_speaking_companion(monkeypatch):
    """设备正在回放其它动作时不补伴随动作（补了也会被固件 E_BAD_STATE 拒收）。"""
    rig = Rig()
    rig.hub.device_hello = {'caps': ['emotion', 'motion'], 'fw': 'test-device'}
    rig.hub.last_state['motion'] = 'dance'
    async def reply(text, **kwargs):
        return {'text': '好的。', 'emotion': 'happy', 'action': None, 'source': 'model'}
    monkeypatch.setattr('chat_service.ai_brain.reply', reply)
    await rig.session.run({'id': 'sp4', 'text': '今天天气不错'})
    await asyncio.sleep(0.05)   # 同上：先让出调度点再断言「一帧都没发」
    assert not [f for f in rig.frames if f['type'] in ('motion', 'cmd')]


# ---------------- BE-5（2026-12-08 台账）：cmd 回退早停 + 伴随动作托管 ----------------

async def test_cmd_fallback_aborts_on_explicit_device_rejection():
    """设备忙回 E_BAD_STATE 时，cmd 回退必须立刻判失败，不空等整个 frame_window。"""
    rig = Rig(feedback=False)
    session = ChatSession(rig.hub, rig.ws, rig.emit, settle_timeout=None, store=rig.store)

    async def send(frame):
        rig.frames.append(frame)
        if frame['type'] == 'cmd':
            rig.hub.last_error = {'type': 'error', 'code': 'E_BAD_STATE'}
            rig.hub.last_error_at = time.monotonic()

    rig.hub.link = SimpleNamespace(connected=lambda: True, send=send)
    started = time.monotonic()
    await session.run({'id': 'be5-a', 'text': '向左转头'})
    elapsed = time.monotonic() - started
    result = [m for m in rig.messages if m['type'] == 'chat_result'][-1]
    assert result['action_status'] == 'unconfirmed'
    assert elapsed < 0.5, f'显式拒收应立刻中止，实测 {elapsed:.2f}s（BE-5 回归）'


async def test_companion_task_is_tracked_and_keeps_takeover_blocked(monkeypatch):
    """伴随动作是 fire-and-forget：必须留引用，且它还在跑时不得放开接管门禁。"""
    rig = Rig()
    session = ChatSession(rig.hub, rig.ws, rig.emit, settle_timeout=.08, store=rig.store)
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_companion(step, message_id):
        started.set()
        await release.wait()

    monkeypatch.setattr(session, '_fire_companion', slow_companion)
    await session.run({'id': 'be5-b', 'text': '今天天气不错'})
    await asyncio.sleep(0)   # 给伴随任务一个调度点
    assert started.is_set(), '伴随动作未启动'
    assert len(session._companion_tasks) == 1, '伴随任务必须留引用（防 GC + 供门禁判断）'
    assert rig.hub.chat_busy_until > time.monotonic(), '伴随动作在跑时门禁窗口必须仍然占着'
    release.set()
    await asyncio.sleep(0.05)
    assert not session._companion_tasks, '任务完成后引用应自清'


async def test_busy_window_cleared_when_no_companion():
    """没有伴随动作时门禁窗口必须照常清零，不能无条件延长。"""
    rig = Rig()
    rig.hub.last_state['motion'] = 'dance'   # 设备正在回放 → 不补伴随动作
    session = ChatSession(rig.hub, rig.ws, rig.emit, settle_timeout=.08, store=rig.store)
    await session.run({'id': 'be5-c', 'text': '今天天气不错'})
    assert rig.hub.chat_busy_until == 0.0
