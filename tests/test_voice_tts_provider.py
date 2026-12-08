# -*- coding: utf-8 -*-
"""灵魂进化 模块 4：TTSProvider 可插拔 + 短语气垫词预热池。

全程不联网：注入假 provider，只验证注册表/路由/缓存/垫词池语义。
运行：python -m pytest tests/test_voice_tts_provider.py -q
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

voice_api = pytest.importorskip("voice_api")


class FakeProvider(voice_api.TTSProvider):
    name = "fake"

    def __init__(self, audio: bytes = b"FAKE-MP3"):
        self.audio = audio
        self.calls: list[tuple] = []

    async def synth(self, text, *, emotion="neutral", voice=None):
        self.calls.append((text, emotion, voice))
        return self.audio


def _client(monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    monkeypatch.setattr(voice_api, "_YINPIN_DIR", tmp_path)
    app = FastAPI()
    app.include_router(voice_api.router)
    return TestClient(app)


@pytest.fixture()
def fake(monkeypatch):
    provider = FakeProvider()
    voice_api.register_provider(provider)
    monkeypatch.setenv("STACKCHAN_TTS_PROVIDER", "fake")
    try:
        yield provider
    finally:
        voice_api._PROVIDERS.pop("fake", None)
        voice_api._filler_audio.clear()


def test_default_provider_is_edge(monkeypatch):
    monkeypatch.delenv("STACKCHAN_TTS_PROVIDER", raising=False)
    assert voice_api.get_provider().name == "edge"


def test_unknown_provider_name_falls_back_to_edge(monkeypatch):
    monkeypatch.setenv("STACKCHAN_TTS_PROVIDER", "没注册的后端")
    assert voice_api.get_provider().name == "edge"


def test_tts_route_uses_injected_provider_and_caches(monkeypatch, tmp_path, fake):
    client = _client(monkeypatch, tmp_path)
    first = client.get("/voice/tts", params={"text": "你好", "emotion": "happy"})
    assert first.status_code == 200
    assert first.content == b"FAKE-MP3"
    assert fake.calls == [("你好", "happy", "zh-CN-XiaoxiaoNeural")]
    again = client.get("/voice/tts", params={"text": "你好", "emotion": "happy"})
    assert again.status_code == 200
    assert len(fake.calls) == 1, "同参数第二次必须走缓存，不重复合成"
    assert len(list(tmp_path.glob("*.mp3"))) == 1


def test_tts_route_rejects_empty_text(monkeypatch, tmp_path, fake):
    client = _client(monkeypatch, tmp_path)
    assert client.get("/voice/tts", params={"text": "   "}).status_code == 400
    assert fake.calls == []


def test_provider_failure_returns_503_not_500(monkeypatch, tmp_path, fake):
    async def boom(text, *, emotion="neutral", voice=None):
        raise RuntimeError("合成服务挂了")

    monkeypatch.setattr(fake, "synth", boom)
    client = _client(monkeypatch, tmp_path)
    assert client.get("/voice/tts", params={"text": "你好"}).status_code == 503


def test_filler_pool_warms_and_serves(monkeypatch, tmp_path, fake):
    client = _client(monkeypatch, tmp_path)
    resp = client.get("/voice/filler")
    assert resp.status_code == 200
    assert resp.content == b"FAKE-MP3"
    assert len(voice_api._filler_audio) == len(voice_api._FILLERS), "首次请求应把整池预热好"
    assert "X-Filler-Text" in resp.headers
    second = client.get("/voice/filler")
    assert second.status_code == 200
    assert len(fake.calls) == len(voice_api._FILLERS), "池子已热时不得重复合成"


def test_filler_returns_503_when_pool_unavailable(monkeypatch, tmp_path, fake):
    async def boom(text, *, emotion="neutral", voice=None):
        raise RuntimeError("离线")

    monkeypatch.setattr(fake, "synth", boom)
    client = _client(monkeypatch, tmp_path)
    assert client.get("/voice/filler").status_code == 503
