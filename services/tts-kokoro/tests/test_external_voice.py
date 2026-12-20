from __future__ import annotations

import asyncio
from typing import Any, Dict

import pytest

from app.config import TtsConfig
from app.engine import ExternalSpeechEngine


class _FakeStreamResponse:
    status_code = 200

    async def __aenter__(self) -> "_FakeStreamResponse":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def aiter_bytes(self, chunk_size: int = 8192):
        yield b"\x00\x01" * 16


def test_external_tts_voice_override_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TTS_MODE", "external")
    monkeypatch.setenv("TTS_EXTERNAL_URL", "https://api.openai.com/v1/audio/speech")
    monkeypatch.setenv("TTS_EXTERNAL_API_KEY", "sk-test")
    monkeypatch.setenv("TTS_EXTERNAL_MODEL", "tts-1")
    monkeypatch.setenv("TTS_EXTERNAL_VOICE", "alloy")

    cfg = TtsConfig.from_env()
    engine = ExternalSpeechEngine(cfg)
    captured: Dict[str, Any] = {}

    def fake_stream(method: str, url: str, *, json: Dict[str, Any], headers: Dict[str, str]):
        captured["url"] = url
        captured["json"] = dict(json)
        captured["headers"] = dict(headers)
        return _FakeStreamResponse()

    monkeypatch.setattr(engine._client, "stream", fake_stream)

    async def _run() -> bytes:
        chunks = [c async for c in engine.synthesize_pcm_chunks("hello", "af_heart")]
        await engine.close()
        return b"".join(chunks)

    pcm = asyncio.run(_run())
    assert len(pcm) == 32
    assert captured["json"]["voice"] == "alloy"
    assert captured["json"]["model"] == "tts-1"
    assert captured["headers"]["Authorization"] == "Bearer sk-test"
