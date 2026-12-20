from __future__ import annotations

import io
import wave
from typing import Any, Dict, List

import httpx
import pytest

from app.config import SpeechConfig
from app.stt import SpeechTranscriber


def _silence_wav(duration_s: float = 0.25, sr: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * int(sr * duration_s))
    return buf.getvalue()


def _make_config(monkeypatch: pytest.MonkeyPatch, **env: str) -> SpeechConfig:
    for key in (
        "STT_MODE",
        "STT_EXTERNAL_URL",
        "STT_EXTERNAL_API_KEY",
        "STT_MODEL",
        "STT_EXTERNAL_RESPONSE_FORMAT",
        "STT_EXTERNAL_SEND_KEYTERMS",
    ):
        monkeypatch.delenv(key, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return SpeechConfig.from_env()


def test_external_stt_auto_omits_keyterms_for_cloud_host(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_config(
        monkeypatch,
        STT_MODE="external",
        STT_EXTERNAL_URL="https://api.openai.com/v1/audio/transcriptions",
        STT_EXTERNAL_API_KEY="sk-test",
        STT_MODEL="whisper-1",
    )
    stt = SpeechTranscriber(cfg)
    stt.load()

    captured: List[Dict[str, Any]] = []

    def fake_post(url: str, *, files: Any, data: Dict[str, str], headers: Dict[str, str]) -> httpx.Response:
        captured.append({"url": url, "data": dict(data), "headers": dict(headers)})
        return httpx.Response(200, json={"text": "hello world", "language": "en"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(stt._client, "post", fake_post)
    out = stt.transcribe_bytes(_silence_wav(), keyterms=("reMIND", "Omi"))

    assert out["text"] == "hello world"
    assert len(captured) == 1
    assert "keyterms" not in captured[0]["data"]
    assert captured[0]["data"]["prompt"] == "reMIND, Omi"
    assert captured[0]["data"]["response_format"] == "verbose_json"
    assert captured[0]["headers"]["Authorization"] == "Bearer sk-test"
    stt.close()


def test_external_stt_auto_sends_keyterms_for_local_host_and_retries_on_400(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _make_config(
        monkeypatch,
        STT_MODE="external",
        STT_EXTERNAL_URL="http://host.docker.internal:19081",
        STT_MODEL="gpt-4o-mini-transcribe",
    )
    stt = SpeechTranscriber(cfg)
    stt.load()

    seen: List[Dict[str, str]] = []

    def fake_post(url: str, *, files: Any, data: Dict[str, str], headers: Dict[str, str]) -> httpx.Response:
        seen.append(dict(data))
        req = httpx.Request("POST", url)
        if len(seen) == 1:
            return httpx.Response(400, text="Invalid parameter: response_format verbose_json and keyterms", request=req)
        return httpx.Response(200, json={"text": "retried ok"}, request=req)

    monkeypatch.setattr(stt._client, "post", fake_post)
    out = stt.transcribe_bytes(_silence_wav(), keyterms=("reMIND",))

    assert out["text"] == "retried ok"
    assert len(seen) == 2
    assert "keyterms" in seen[0]
    assert seen[0]["response_format"] == "verbose_json"
    assert "keyterms" not in seen[1]
    assert seen[1]["prompt"] == "reMIND"
    assert seen[1]["response_format"] == "json"
    stt.close()
