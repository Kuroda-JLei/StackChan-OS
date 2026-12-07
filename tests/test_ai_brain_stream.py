# -*- coding: utf-8 -*-
"""SDD 4-1 阶段 A / 8-2-4：流式首句抢跑。

覆盖 partial_text / first_sentence / partial_emotion 与 reply_stream 的各条路径：
正常流式、注入点回落（非流式）、流内异常、超时、回调失败、垃圾输出。
"""
import asyncio
import time

import ai_brain

BS = chr(92)      # 反斜杠
FENCE = chr(96) * 3


def test_partial_text_basic():
    assert ai_brain.partial_text('{"text":"你好呀"}') == '你好呀'
    assert ai_brain.partial_text('{"text":"你好') == '你好'          # 未闭合也返回已到部分
    assert ai_brain.partial_text('{"emotion":"happy"}') == ''
    assert ai_brain.partial_text('') == ''
    assert ai_brain.partial_text(None) == ''


def test_partial_text_escapes():
    raw = '{"text":"他说' + BS + '"好' + BS + '""}'
    assert ai_brain.partial_text(raw) == '他说"好"'
    raw = '{"text":"第一行' + BS + 'n第二行"}'
    assert ai_brain.partial_text(raw) == '第一行' + chr(10) + '第二行'
    raw = '{"text":"反斜杠' + BS + BS + '结束"}'
    assert ai_brain.partial_text(raw) == '反斜杠' + BS + '结束'


def test_partial_text_unicode_escape_split_across_deltas():
    raw = '{"text":"' + BS + 'u4f60' + BS + 'u59'          # 第二个 uXXXX 只到 2 位
    assert ai_brain.partial_text(raw) == '你'                # 已到齐的先解，未到齐的截断
    assert ai_brain.partial_text(raw + '7d"}') == '你好'     # 补齐后完整


def test_partial_text_with_fence_and_text_last():
    raw = FENCE + 'json' + chr(10) + '{"emotion":"shy","action":null,"text":"被夸得有点不好意思了。"}'
    assert ai_brain.partial_text(raw) == '被夸得有点不好意思了。'


def test_first_sentence_r2():
    assert ai_brain.first_sentence('今天过得怎么样？') == '今天过得怎么样？'
    assert ai_brain.first_sentence('嗯。') is None                     # 太短不切
    assert ai_brain.first_sentence('嗯。今天过得怎么样？') == '嗯。今天过得怎么样？'
    assert ai_brain.first_sentence('还没说完') is None                 # 无句末标点
    assert ai_brain.first_sentence('') is None


def test_partial_emotion_whitelist():
    assert ai_brain.partial_emotion('{"emotion":"shy","text":"x"}') == 'shy'
    assert ai_brain.partial_emotion('{"emotion":"excited"}') is None   # 非法值不透传
    assert ai_brain.partial_emotion('{"text":"x"}') is None


def _fake_stream(deltas, *, delay=0.0, boom=None):
    def gen(prompt):
        for d in deltas:
            if delay:
                time.sleep(delay)
            yield d
        if boom is not None:
            raise boom
    return gen


def test_reply_stream_emits_first_sentence_and_returns_full(monkeypatch):
    seen = []

    async def on_sentence(sentence, emotion):
        seen.append((sentence, emotion))

    monkeypatch.setattr(ai_brain, "llm_stream", _fake_stream([
        '{"emotion":"happy","action":null,"rgb":null,"text":"我在听你说呢。',
        '今天过得怎么样？"}',
    ]))
    out = asyncio.run(ai_brain.reply_stream("在吗", include_status=True, on_sentence=on_sentence))
    assert out["text"] == "我在听你说呢。今天过得怎么样？"
    assert out["emotion"] == "happy"
    assert out["source"] == "model"
    assert seen == [("我在听你说呢。", "happy")]      # 首句先到，且带对了情绪


def test_reply_stream_falls_back_when_llm_generate_injected(monkeypatch):
    calls = []

    def gen(prompt):
        calls.append(prompt)
        return '{"text":"我在听你说呢。今天过得怎么样？","emotion":"happy","action":null}'

    monkeypatch.setattr(ai_brain, "llm_generate", gen)
    seen = []

    async def on_sentence(sentence, emotion):
        seen.append((sentence, emotion))

    out = asyncio.run(ai_brain.reply_stream("在吗", include_status=True, on_sentence=on_sentence))
    assert len(calls) == 1                        # 注入点恰好一次
    assert out["source"] == "model"
    assert seen == [("我在听你说呢。", "happy")]


def test_reply_stream_exception_falls_back(monkeypatch):
    monkeypatch.setattr(ai_brain, "llm_stream",
                        _fake_stream(['{"text":"半句'], boom=RuntimeError("boom")))
    out = asyncio.run(ai_brain.reply_stream("在吗", include_status=True))
    assert out["source"] == "fallback"
    assert out["text"] and out["emotion"] in ai_brain.EMOTIONS


def test_reply_stream_timeout_falls_back(monkeypatch):
    monkeypatch.setattr(ai_brain, "llm_stream", _fake_stream(['{"text":"卡住'], delay=2.0))
    out = asyncio.run(ai_brain.reply_stream("在吗", timeout=0.3, include_status=True))
    assert out["source"] == "fallback"


def test_reply_stream_survives_callback_failure(monkeypatch):
    async def on_sentence(sentence, emotion):
        raise ConnectionError("前端断了")

    monkeypatch.setattr(ai_brain, "llm_stream", _fake_stream([
        '{"emotion":"happy","text":"我在听你说呢。今天过得怎么样？"}']))
    out = asyncio.run(ai_brain.reply_stream("在吗", include_status=True, on_sentence=on_sentence))
    assert out["source"] == "model"                # 回调失败不毁掉整轮回复


def test_reply_stream_garbage_falls_back(monkeypatch):
    monkeypatch.setattr(ai_brain, "llm_stream", _fake_stream(['不是 JSON']))
    out = asyncio.run(ai_brain.reply_stream("在吗", include_status=True))
    assert out["source"] == "fallback"
