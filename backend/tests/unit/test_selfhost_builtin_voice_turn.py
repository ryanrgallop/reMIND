from __future__ import annotations

import base64
import io
import json
import sys
import types
import wave
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import routers.external_agents as ext_router
from utils.external_agents import ExternalAgentSpeechResult


def _make_wav_bytes(duration_ms: int = 120, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    n_frames = int(sample_rate * duration_ms / 1000)
    with wave.open(buf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b'\x00\x01' * n_frames)
    return buf.getvalue()


def _parse_sse(raw: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw.split('\n\n'):
        block = block.strip()
        if not block:
            continue
        event_name = 'message'
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith('event:'):
                event_name = line.split(':', 1)[1].strip()
            elif line.startswith('data:'):
                data_lines.append(line.split(':', 1)[1].strip())
        if data_lines:
            events.append((event_name, json.loads('\n'.join(data_lines))))
    return events


def _make_app() -> FastAPI:
    app = FastAPI()
    app.include_router(ext_router.router)
    app.dependency_overrides[ext_router.get_current_user_id] = lambda: 'user-builtin-1'
    return app


def test_builtin_remind_warm_succeeds_without_external_agents(monkeypatch):
    def _should_not_lookup(*args, **kwargs):
        raise AssertionError('builtin-remind must not look up external_agents_db')

    monkeypatch.setattr(ext_router.external_agents_db, 'get_external_agent', _should_not_lookup)
    client = TestClient(_make_app())
    resp = client.post('/v1/external-agents/builtin-remind/warm')
    assert resp.status_code == 200
    body = resp.json()
    assert body['ok'] is True
    assert body['agent_id'] == 'builtin-remind'
    assert body['manifest_source'] == 'builtin'
    assert body['bridge_warmed'] is True


def test_builtin_remind_voice_turn_streams_sentences_and_serves_audio(monkeypatch):
    monkeypatch.setattr(ext_router, 'resolve_voice_message_language', lambda uid, lang: lang or 'en')
    monkeypatch.setattr(
        ext_router,
        'transcribe_pcm_bytes',
        lambda pcm, uid, **kw: ('What did I discuss with Alex today?', 'en'),
    )

    done_payload = base64.b64encode(
        json.dumps(
            {
                'id': 'ai-msg-42',
                'chat_session_id': 'builtin-sess-1',
                'text': 'You talked about the Q2 budget. Follow up on Friday.',
            }
        ).encode('utf-8')
    ).decode('ascii')

    def _fake_run_chat_turn(uid, surface, session, message, reply_sink, *, principal, options=None):
        assert uid == 'user-builtin-1'
        assert surface == 'app'
        assert message.text == 'What did I discuss with Alex today?'

        async def _gen():
            yield 'think: Searching memories...\n\n'
            yield 'data: You talked about the Q2 budget. \n\n'
            yield 'data: Follow up on Friday.\n\n'
            yield f'done: {done_payload}\n\n'

        return reply_sink.response(_gen(), media_type='text/event-stream')

    monkeypatch.setattr(ext_router, 'run_chat_turn', _fake_run_chat_turn)

    tts_calls: list[tuple[str, str]] = []

    async def _fake_resolve_voice(uid: str) -> str:
        return 'Zephyr'

    async def _fake_synth(text: str, *, voice_id: str, response_format: str = 'mp3', **kw):
        tts_calls.append((text, voice_id))
        return (f'MP3:{text}'.encode('utf-8'), 'audio/mpeg')

    monkeypatch.setattr(ext_router, 'resolve_global_default_tts_voice', _fake_resolve_voice)
    monkeypatch.setattr(ext_router, 'synthesize_remind_tts', _fake_synth)

    client = TestClient(_make_app())
    resp = client.post(
        '/v1/external-agents/builtin-remind/voice-turn?stream=true&stream_audio=true',
        files={'file': ('clip.wav', _make_wav_bytes(), 'audio/wav')},
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    names = [name for name, _ in events]
    assert names[0] == 'transcript'
    assert events[0][1]['transcript'] == 'What did I discuss with Alex today?'
    assert events[0][1]['agent_id'] == 'builtin-remind'
    assert 'status' in names
    assert 'delta' in names
    audio_chunks = [data for name, data in events if name == 'audio_chunk']
    assert len(audio_chunks) == 2
    assert [c['chunk_index'] for c in audio_chunks] == [0, 1]
    assert audio_chunks[-1]['is_final'] is True
    assert all(c['tts_voice_id'] == 'Zephyr' for c in audio_chunks)
    assert [voice for _, voice in tts_calls] == ['Zephyr', 'Zephyr']

    done_events = [data for name, data in events if name == 'done']
    assert len(done_events) == 1
    done = done_events[0]
    assert done['agent_id'] == 'builtin-remind'
    assert done['chat_session_id'] == 'builtin-sess-1'
    assert done['ai_message_id'] == 'ai-msg-42'
    assert done['streamed_audio_chunks'] == 2
    assert done['audio_url'].startswith('/v1/external-agents/builtin-remind/voice-audio/')

    audio_resp = client.get(done['audio_url'])
    assert audio_resp.status_code == 200
    assert audio_resp.content.startswith(b'MP3:')


def test_builtin_remind_voice_turn_json_mode(monkeypatch):
    monkeypatch.setattr(ext_router, 'resolve_voice_message_language', lambda uid, lang: 'en')
    monkeypatch.setattr(ext_router, 'transcribe_pcm_bytes', lambda pcm, uid, **kw: ('Ping', 'en'))

    done_payload = base64.b64encode(
        json.dumps({'id': 'ai-msg-7', 'chat_session_id': 'builtin-sess-2', 'text': 'Pong.'}).encode('utf-8')
    ).decode('ascii')

    def _fake_run_chat_turn(uid, surface, session, message, reply_sink, *, principal, options=None):
        async def _gen():
            yield 'data: Pong.\n\n'
            yield f'done: {done_payload}\n\n'

        return reply_sink.response(_gen(), media_type='text/event-stream')

    async def _fake_builtin_speech(uid, text, *, voice_override=None, response_format='mp3'):
        return ExternalAgentSpeechResult(
            audio=b'ID3-PONG',
            content_type='audio/mpeg',
            source='remind_default_voice',
            voice_id='Charon',
        )

    monkeypatch.setattr(ext_router, 'run_chat_turn', _fake_run_chat_turn)
    monkeypatch.setattr(ext_router, 'synthesize_builtin_remind_speech', _fake_builtin_speech)

    client = TestClient(_make_app())
    resp = client.post(
        '/v1/external-agents/builtin-remind/voice-turn?stream=false',
        files={'file': ('clip.wav', _make_wav_bytes(), 'audio/wav')},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body['agent_id'] == 'builtin-remind'
    assert body['reply_text'] == 'Pong.'
    assert body['tts_voice_id'] == 'Charon'
    assert base64.b64decode(body['audio_base64']) == b'ID3-PONG'
