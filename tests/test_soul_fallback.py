# -*- coding: utf-8 -*-
"""灵魂进化 模块 3：兜底可诊断 + 首句已播不整段覆盖 + 心境注入 + 禁慢推理模型。

对应 SDD：docs/superpowers/specs/2026-12-08-sdd-soul-evolution.md（Phase 1）。
运行：python -m pytest tests/test_soul_fallback.py -q
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

ai_brain = pytest.importorskip("ai_brain")


def _fake_stream(deltas, *, boom=None):
    def gen(prompt):
        for d in deltas:
            yield d
        if boom is not None:
            raise boom
    return gen


async def test_stream_failure_after_first_sentence_keeps_partial(monkeypatch):
    """DEC-2：首句已播 → 不整段回落兜底，保留已播内容并标 source=partial。"""
    seen = []

    async def on_sentence(sentence, emotion):
        seen.append((sentence, emotion))

    monkeypatch.setattr(ai_brain, "llm_stream", _fake_stream(
        ['{"emotion":"happy","action":null,"rgb":null,"text":"我在听你说呢。'],
        boom=RuntimeError("流断了")))
    out = await ai_brain.reply_stream("在吗", include_status=True, on_sentence=on_sentence)
    assert seen == [("我在听你说呢。", "happy")]
    assert out["source"] == "partial"
    assert out["text"] == "我在听你说呢。"
    assert out["emotion"] == "happy"
    assert out["fallback_reason"] == "llm_error"


async def test_stream_truncated_after_first_sentence_keeps_partial(monkeypatch):
    """整段 JSON 被截断（parse 失败）但首句已播出 → 仍保留已播内容，不回落兜底。"""
    seen = []

    async def on_sentence(sentence, emotion):
        seen.append(sentence)

    monkeypatch.setattr(ai_brain, "llm_stream", _fake_stream(
        ['{"emotion":"shy","text":"被你夸得有点不好意思了。']))
    out = await ai_brain.reply_stream("夸夸我", include_status=True, on_sentence=on_sentence)
    assert seen == ["被你夸得有点不好意思了。"]
    assert out["source"] == "partial"
    assert out["text"] == "被你夸得有点不好意思了。"
    assert out["fallback_reason"] == "parse_error"


async def test_stream_timeout_without_early_sentence_falls_back(monkeypatch):
    import time

    def slow(prompt):
        time.sleep(1.0)
        yield '{"text":"迟到"}'

    monkeypatch.setattr(ai_brain, "llm_stream", slow)
    out = await ai_brain.reply_stream("在吗", timeout=0.2, include_status=True)
    assert out["source"] == "fallback"
    assert out["fallback_reason"] == "llm_timeout"
    assert out["text"] and out["emotion"] in ai_brain.EMOTIONS


async def test_reply_reports_missing_api_key_reason(monkeypatch):
    def boom(_p):
        raise RuntimeError("未配置 STACKCHAN_LLM_API_KEY（本地 .env），大脑离线兜底")

    monkeypatch.setattr(ai_brain, "llm_generate", boom)
    out = await ai_brain.reply("在吗", include_status=True)
    assert out["source"] == "fallback"
    assert out["fallback_reason"] == "missing_api_key"


async def test_reply_reports_parse_error_reason(monkeypatch):
    monkeypatch.setattr(ai_brain, "llm_generate", lambda _p: "完全不是 JSON")
    out = await ai_brain.reply("在吗", include_status=True)
    assert out["source"] == "fallback"
    assert out["fallback_reason"] == "parse_error"


def test_fallback_rotates_instead_of_repeating():
    texts = [ai_brain._fallback("unknown")["text"] for _ in range(len(ai_brain._FALLBACKS))]
    assert len(set(texts)) == len(texts), "连续兜底不得复读同一句"
    assert all(ai_brain._fallback("unknown")["emotion"] in ai_brain.EMOTIONS for _ in range(3))


async def test_injected_fallback_never_emits_first_sentence(monkeypatch):
    """注入实现回落时，兜底句不得被当成模型首句先播出去。"""
    def boom(_p):
        raise RuntimeError("LLM 500")

    monkeypatch.setattr(ai_brain, "llm_generate", boom)
    seen = []

    async def on_sentence(sentence, emotion):
        seen.append(sentence)

    out = await ai_brain.reply_stream("在吗", include_status=True, on_sentence=on_sentence)
    assert out["source"] == "fallback"
    assert seen == [], f"兜底话术不得抢跑：{seen}"


async def test_mood_line_only_injected_when_given(monkeypatch):
    seen = []

    async def fake_gen(prompt):
        seen.append(prompt)
        return '{"text":"嗯。","emotion":"neutral","action":null}'

    monkeypatch.setattr(ai_brain, "llm_generate", fake_gen)
    await ai_brain.reply("你好")
    plain = seen[-1]
    await ai_brain.reply("你好", mood="你现在心情很好（刚被摸过头，还有点害羞）。")
    enriched = seen[-1]
    assert enriched.startswith("你现在心情很好")
    assert enriched.endswith(plain), "心境行只能前置，不得改动原 prompt 本体"


def test_slow_reasoning_model_is_rejected(monkeypatch):
    monkeypatch.setenv("STACKCHAN_LLM_MODEL", "deepseek-r1-thinking")
    assert ai_brain._resolve_model() == ai_brain.DEFAULT_MODEL
    monkeypatch.setenv("STACKCHAN_LLM_MODEL", "gpt-o1")
    assert ai_brain._resolve_model() == ai_brain.DEFAULT_MODEL
    monkeypatch.setenv("STACKCHAN_LLM_MODEL", "qwq-32b")
    assert ai_brain._resolve_model() == ai_brain.DEFAULT_MODEL
    monkeypatch.setenv("STACKCHAN_LLM_MODEL", "deepseek-v4.1-flash")
    assert ai_brain._resolve_model() == "deepseek-v4.1-flash"
    monkeypatch.setenv("STACKCHAN_LLM_MODEL", "minimax/MiniMax-M4")
    assert ai_brain._resolve_model() == "minimax/MiniMax-M4"
    monkeypatch.delenv("STACKCHAN_LLM_MODEL", raising=False)
    assert ai_brain._resolve_model() == ai_brain.DEFAULT_MODEL
