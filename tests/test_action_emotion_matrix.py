"""动作 ↔ 表情强制联动矩阵 + 多段情绪/动作（2026-12-09，SDD 表达 2）。

真源仍是 protocol/actions.v1.json 的 emotion / emotion_alt；这里验证：
- 动作确定后表情必落在该动作允许的集合内；
- LLM 已选对味时保留，选错时按文本线索取备选，再不行取主表情；
- segments 仅在 2~3 段且动作合法时保留。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(ROOT / 'tools'))

import ai_brain
import chat_service


def _matrix(action, emotion, text):
    return chat_service._matrix_emotion(action, emotion, text)


def test_shake_head_picks_sad_on_regret():
    assert _matrix('shake_head', 'neutral', '唉，算了，没办法') == 'sad'


def test_shake_head_picks_angry_on_tsundere():
    assert _matrix('shake_head', 'neutral', '哼，才不是呢') == 'angry'


def test_nod_picks_proud_on_praise():
    assert _matrix('nod', 'neutral', '当然啦，我就知道') == 'proud'


def test_tilt_picks_shy_on_sweet_talk():
    assert _matrix('tilt', 'neutral', '人家害羞嘛') == 'shy'


def test_sing_picks_love_on_affection():
    assert _matrix('sing', 'neutral', '喜欢你喜欢你') == 'love'


def test_compatible_emotion_is_kept():
    assert _matrix('nod', 'proud', '嗯') == 'proud'
    assert _matrix('shake_head', 'sad', '嗯') == 'sad'


def test_out_of_set_emotion_falls_back_to_primary():
    # 文本无线索、LLM 又给了集合外表情 -> 用主表情，不各自乱配。
    assert _matrix('nod', 'sleepy', '嗯') == 'happy'


def test_unknown_action_keeps_llm_emotion():
    assert _matrix('snooze', 'sleepy', '困') == 'sleepy'
    assert _matrix(None, 'neutral', '') == 'neutral'


def test_segments_keep_two_or_three_rounds():
    out = ai_brain.parse_reply(
        '{"text":"哼，才不是呢。好吧。",'
        '"segments":[{"text":"哼，才不是呢","emotion":"angry","action":"shake_head"},'
        '{"text":"不过谢谢你","emotion":"shy","action":"tilt"}]}')
    segs = out.get('segments')
    assert segs and len(segs) == 2
    assert segs[0]['action'] == 'shake_head' and segs[0]['emotion'] == 'angry'
    assert segs[1]['action'] == 'tilt' and segs[1]['emotion'] == 'shy'


def test_segments_single_or_dirty_round_dropped():
    single = ai_brain.parse_reply(
        '{"text":"嗨","segments":[{"text":"嗨","emotion":"happy"}]}')
    assert 'segments' not in single
    dirty = ai_brain.parse_reply(
        '{"text":"a","segments":[{"text":"a","action":"snooze"},'
        '{"text":"b","action":"dance"}]}')
    # 词表键在 ai_brain 层仍合法（dance 需用户明确指令，chat 侧白名单再拦）。
    assert dirty.get('segments')
    assert dirty['segments'][0]['action'] is None
    assert dirty['segments'][1]['action'] == 'dance'


def test_need_vision_flag_survives_parse():
    out = ai_brain.parse_reply('{"text":"让我看看你","need_vision":true}')
    assert out.get('need_vision') is True


def test_chat_side_valid_segments_rejects_non_autonomous():
    segs = chat_service._valid_segments([
        {'text': '左边看看', 'emotion': 'curious', 'action': 'look:left'},
        {'text': '跳舞', 'emotion': 'happy', 'action': 'dance'},
    ])
    assert segs and segs[0]['action'] == 'look:left'
    assert segs[1]['action'] is None


def test_action_cooldown_blocks_immediate_repeat():
    session = chat_service.ChatSession.__new__(chat_service.ChatSession)
    session._action_last = {}
    assert session._action_allowed('nod') is True
    session._note_action('nod')
    assert session._action_allowed('nod') is False
    session._action_last = {}
    assert session._action_allowed('nudge:left') is True
