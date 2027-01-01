"""Unit tests for the fast voice front-desk, async detach, and callback_ready rings."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from io import BytesIO
import json
import time
from typing import Any, AsyncIterator
import wave

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

import database.approval_queue as approval_queue_db
import database.chat as chat_db
import database.external_agents as external_agents_db
import database.helpers as db_helpers
from dependencies import get_current_user_id
from models.external_agent import ExternalAgentCreate, ExternalAgentDiscoveredMetadata
import routers.approvals as approvals_router
import routers.external_agents as external_agents_router
import utils.approval_queue as approval_queue_utils
from utils.external_agents.base import ExternalAgentEvent
from utils.external_agents.voice import ExternalAgentSpeechResult
from utils.external_agents.voice_frontdesk import (
    FrontdeskDecision,
    _parse_frontdesk_json,
    format_ring_preview,
    frontdesk_decide,
    summarize_for_spoken_callback,
)


class _MemSnap:
    def __init__(self, doc_id: str, data: dict[str, Any] | None):
        self.id = doc_id
        self._data = dict(data) if data is not None else None
        self.exists = data is not None

    def to_dict(self) -> dict[str, Any] | None:
        return dict(self._data) if self._data is not None else None


class _MemDocRef:
    def __init__(self, store: dict[tuple[str, ...], dict[str, Any]], path: tuple[str, ...]):
        self._store = store
        self._path = path
        self.id = path[-1]

    def get(self) -> _MemSnap:
        return _MemSnap(self.id, self._store.get(self._path))

    def set(self, data: dict[str, Any], merge: bool = False) -> None:
        if merge and self._path in self._store:
            self._store[self._path] = {**self._store[self._path], **dict(data)}
        else:
            self._store[self._path] = dict(data)

    def update(self, values: dict[str, Any]) -> None:
        current = dict(self._store.get(self._path, {}))
        current.update(values)
        self._store[self._path] = current

    def delete(self) -> None:
        self._store.pop(self._path, None)

    def collection(self, name: str) -> '_MemCollection':
        return _MemCollection(self._store, self._path + (name,))


class _MemQuery:
    def __init__(
        self,
        store: dict[tuple[str, ...], dict[str, Any]],
        prefix: tuple[str, ...],
        filters: list[tuple[str, str, Any]] | None = None,
        order_specs: list[tuple[str, Any]] | None = None,
        limit_val: int | None = None,
    ):
        self._store = store
        self._prefix = prefix
        self._filters = list(filters or [])
        self._order_specs = list(order_specs or [])
        self._limit = limit_val

    def where(self, field_path: str | None = None, op_string: str | None = None, value: Any = None, *, filter: Any = None):
        if filter is not None:
            field_path = filter.field_path
            op_string = filter.op_string
            value = filter.value
        return _MemQuery(
            self._store,
            self._prefix,
            self._filters + [(field_path or '', op_string or '==', value)],
            self._order_specs,
            self._limit,
        )

    def order_by(self, field_path: str, direction: Any = 'ASCENDING'):
        return _MemQuery(
            self._store,
            self._prefix,
            self._filters,
            self._order_specs + [(field_path, direction)],
            self._limit,
        )

    def limit(self, count: int):
        return _MemQuery(self._store, self._prefix, self._filters, self._order_specs, count)

    def stream(self):
        rows: list[tuple[str, dict[str, Any]]] = []
        depth = len(self._prefix) + 1
        for path, data in list(self._store.items()):
            if len(path) == depth and path[:-1] == self._prefix:
                ok = True
                for fp, op, val in self._filters:
                    actual = data.get(fp)
                    if op == '==' and actual != val:
                        ok = False
                        break
                if ok:
                    rows.append((path[-1], dict(data)))
        for fp, direction in reversed(self._order_specs):
            reverse = 'DESC' in str(direction).upper()
            rows.sort(key=lambda item: item[1].get(fp) or datetime.min.replace(tzinfo=timezone.utc), reverse=reverse)
        if self._limit is not None:
            rows = rows[: self._limit]
        return [_MemSnap(doc_id, data) for doc_id, data in rows]


class _MemCollection(_MemQuery):
    def document(self, doc_id: str) -> _MemDocRef:
        return _MemDocRef(self._store, self._prefix + (doc_id,))

    def add(self, data: dict[str, Any], document_id: str | None = None):
        doc_id = document_id or str(data.get('id') or f'doc-{len(self._store) + 1}')
        ref = self.document(doc_id)
        ref.set(data)
        return (None, ref)

    def list_documents(self):
        depth = len(self._prefix) + 1
        return [
            _MemDocRef(self._store, path)
            for path in list(self._store.keys())
            if len(path) == depth and path[:-1] == self._prefix
        ]


class _MemFirestore:
    def __init__(self) -> None:
        self.store: dict[tuple[str, ...], dict[str, Any]] = {}

    def collection(self, name: str) -> _MemCollection:
        return _MemCollection(self.store, (name,))


def _make_wav_bytes() -> bytes:
    buf = BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b'\x00\x01' * 1600)
    return buf.getvalue()


def _parse_sse(raw: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    event_name = 'message'
    data_lines: list[str] = []
    for line in raw.splitlines():
        if not line.strip():
            if data_lines:
                frames.append((event_name, json.loads('\n'.join(data_lines))))
            event_name = 'message'
            data_lines = []
        elif line.startswith('event:'):
            event_name = line.split(':', 1)[1].strip()
        elif line.startswith('data:'):
            data_lines.append(line.split(':', 1)[1].strip())
    if data_lines:
        frames.append((event_name, json.loads('\n'.join(data_lines))))
    return frames


@pytest.fixture()
def voice_callback_env(monkeypatch: pytest.MonkeyPatch):
    db = _MemFirestore()
    monkeypatch.setattr(external_agents_db, 'get_firestore_client', lambda: db)
    monkeypatch.setattr(approval_queue_db, 'get_firestore_client', lambda: db)
    monkeypatch.setattr(chat_db, 'db', db)
    monkeypatch.setattr(approval_queue_utils, 'send_proactive_ring_push_best_effort', lambda uid, ring: False)
    external_agents_router.clear_external_agent_caches()

    agent = external_agents_db.create_external_agent(
        'test-uid',
        ExternalAgentCreate(
            name='Gaia',
            adapter='remind_agent',
            endpoint_url='https://agent.example.test',
            is_default=True,
            thread_mode='dedicated',
        ),
        firestore_client=db,
    )

    async def _fake_discover(uid, record, **kwargs):
        return ExternalAgentDiscoveredMetadata(
            chat=True,
            streaming=True,
            native_tts=True,
            voice_id='breeze-gaia-warm',
            source='manifest',
            reachable=True,
        )

    async def _fake_tts(uid, text, record, adapter, **kwargs):
        return ExternalAgentSpeechResult(
            audio=f'AUDIO:{text[:40]}'.encode('utf-8'),
            content_type='audio/mpeg',
            source='adapter_native',
            voice_id='breeze-gaia-warm',
        )

    monkeypatch.setattr(external_agents_router, 'discover_agent_metadata', _fake_discover)
    monkeypatch.setattr(external_agents_router, 'synthesize_external_agent_speech', _fake_tts)
    monkeypatch.setattr(external_agents_router, 'resolve_voice_message_language', lambda uid, lang: 'en')
    monkeypatch.setattr(external_agents_router, 'transcribe_pcm_bytes', lambda *a, **kw: ('Check my calendar', 'en'))

    app = FastAPI()
    app.include_router(external_agents_router.router)
    app.include_router(approvals_router.router)
    app.dependency_overrides[get_current_user_id] = lambda: 'test-uid'

    return {'app': app, 'db': db, 'agent': agent}


def test_frontdesk_json_parsing_and_speech_summary():
    # "reply" is intentionally mapped to "live" so Option-A thread ownership stays intact.
    assert _parse_frontdesk_json('{"action": "reply", "text": "Hey there!"}') == FrontdeskDecision(
        action='live', text=''
    )
    assert _parse_frontdesk_json('```json\n{"action": "delegate", "text": "On it, calling back."}\n```') == (
        FrontdeskDecision(action='delegate', text='On it, calling back.')
    )
    assert _parse_frontdesk_json('{"action": "live", "text": ""}') == FrontdeskDecision(action='live', text='')
    assert _parse_frontdesk_json('not json at all') == FrontdeskDecision(action='live', text='')

    long_md = (
        '## Research Summary\n'
        '- **First finding:** The market moved up 4% this quarter with strong inventory growth. '
        '- **Second finding:** Rates held steady near 6.5% across 30-year fixed loans. '
        '```python\nprint("hello")\n```\n'
        'Visit [report](https://example.com/report) for every single table and breakdown across all twelve cities '
        'including zip-level medians, days on market, pending ratios, and historical five-year comparisons.'
    )
    spoken = summarize_for_spoken_callback(long_md, max_chars=220)
    assert '##' not in spoken
    assert '**' not in spoken
    assert 'https://' not in spoken
    assert spoken.endswith('The full details are in your chat.')
    assert len(spoken) <= 220

    preview = format_ring_preview(long_md, max_chars=90)
    assert len(preview) <= 90
    assert '**' not in preview


@pytest.mark.asyncio
async def test_frontdesk_decide_fails_open_when_unconfigured(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv('EXTERNAL_AGENT_VOICE_FRONTDESK_BASE_URL', raising=False)
    monkeypatch.delenv('OPENAI_BASE_URL', raising=False)
    monkeypatch.delenv('OPENAI_API_BASE', raising=False)
    monkeypatch.delenv('EXTERNAL_AGENT_VOICE_FRONTDESK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    decision = await frontdesk_decide('Hello?', agent_name='Gaia')
    assert decision == FrontdeskDecision(action='live', text='')


def test_voice_turn_frontdesk_defaults_off_and_never_bypasses_agent(voice_callback_env, monkeypatch: pytest.MonkeyPatch):
    agent = voice_callback_env['agent']
    monkeypatch.delenv('EXTERNAL_AGENT_VOICE_FRONTDESK_ENABLED', raising=False)
    frontdesk_calls = {'count': 0}

    async def _should_not_call_frontdesk(*args, **kwargs):
        frontdesk_calls['count'] += 1
        return FrontdeskDecision(action='delegate', text='unexpected')

    async def _live_stream(*args, **kwargs):
        yield ExternalAgentEvent(type='delta', text='Direct from agent.')
        yield ExternalAgentEvent(type='done', text='Direct from agent.')

    monkeypatch.setattr(external_agents_router, 'frontdesk_decide', _should_not_call_frontdesk)
    monkeypatch.setattr(external_agents_router, 'stream_external_agent_turn_events', _live_stream)

    client = TestClient(voice_callback_env['app'])
    resp = client.post(
        f'/v1/external-agents/{agent.id}/voice-turn?stream=false&include_audio=false',
        files={'file': ('clip.wav', _make_wav_bytes(), 'audio/wav')},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert frontdesk_calls['count'] == 0
    assert body['delegated'] is False
    assert body['routing_mode'] == 'live_agent'
    assert body['reply_text'] == 'Direct from agent.'
    assert body['ai_message_id']
    assert body['audio_url'].startswith(f'/v1/external-agents/{agent.id}/voice-audio/')


@pytest.mark.asyncio
async def test_voice_turn_frontdesk_delegate_runs_background_and_rings(
    voice_callback_env,
    monkeypatch: pytest.MonkeyPatch,
):
    agent = voice_callback_env['agent']
    gate = asyncio.Event()

    async def _fake_decide(*args, **kwargs):
        return FrontdeskDecision(action='delegate', text="Got it, I'm researching that and will call you back.")

    async def _slow_stream(*args, **kwargs) -> AsyncIterator[ExternalAgentEvent]:
        await gate.wait()
        yield ExternalAgentEvent(type='delta', text='Deep analysis complete: ')
        yield ExternalAgentEvent(type='done', text='Deep analysis complete: all 3 comps look strong.')

    monkeypatch.setattr(external_agents_router, 'frontdesk_decide', _fake_decide)
    monkeypatch.setattr(external_agents_router, 'stream_external_agent_turn_events', _slow_stream)

    transport = httpx.ASGITransport(app=voice_callback_env['app'])
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        resp = await client.post(
            f'/v1/external-agents/{agent.id}/voice-turn?stream=true&include_audio=false&frontdesk=true',
            files={'file': ('clip.wav', _make_wav_bytes(), 'audio/wav')},
        )
        assert resp.status_code == 200
        frames = _parse_sse(resp.text)
        events = [name for name, _ in frames]
        assert 'delegated' in events
        assert 'done' in events
        delegated_payload = dict(frames)['delegated']
        assert delegated_payload['delegated'] is True
        assert delegated_payload['routing_mode'] == 'frontdesk_delegate'
        assert delegated_payload['job_id']
        assert delegated_payload['audio_url']

        # Release the slow background job and wait for background tasks to finish.
        gate.set()
        for _ in range(50):
            if not external_agents_router._BACKGROUND_VOICE_TASKS:
                break
            await asyncio.sleep(0.02)

        inbox = await client.get('/v1/approvals/watch-inbox')
        assert inbox.status_code == 200
        rings = inbox.json()['pending_rings']
        assert len(rings) == 1
        ring = rings[0]
        assert ring['reason'] == 'callback_ready'
        assert ring['agent_id'] == agent.id
        assert ring['audio_url'].startswith(f'/v1/external-agents/{agent.id}/voice-audio/')
        assert ring['message_id']
        assert ring['chat_session_id']
        assert 'all 3 comps look strong' in ring['reply_text']

        audio_resp = await client.get(ring['audio_url'])
        assert audio_resp.status_code == 200
        assert audio_resp.content.startswith(b'AUDIO:')


@pytest.mark.asyncio
async def test_voice_turn_live_timeout_detaches_without_restarting_stream(
    voice_callback_env,
    monkeypatch: pytest.MonkeyPatch,
):
    agent = voice_callback_env['agent']
    starts = {'count': 0}
    release = asyncio.Event()

    async def _fake_decide(*args, **kwargs):
        return FrontdeskDecision(action='live', text='')

    async def _slow_live_stream(*args, **kwargs) -> AsyncIterator[ExternalAgentEvent]:
        starts['count'] += 1
        yield ExternalAgentEvent(type='tool', tool_name='calendar_events', text='Checking calendar...')
        await release.wait()
        yield ExternalAgentEvent(type='done', text='You have two meetings tomorrow at 9 AM and 2 PM.')

    monkeypatch.setattr(external_agents_router, 'frontdesk_decide', _fake_decide)
    monkeypatch.setattr(external_agents_router, 'stream_external_agent_turn_events', _slow_live_stream)

    transport = httpx.ASGITransport(app=voice_callback_env['app'])
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        t0 = time.monotonic()
        resp = await client.post(
            f'/v1/external-agents/{agent.id}/voice-turn?stream=true&include_audio=false&detach_after_seconds=0.15',
            files={'file': ('clip.wav', _make_wav_bytes(), 'audio/wav')},
        )
        elapsed = time.monotonic() - t0
        assert resp.status_code == 200
        assert elapsed < 2.0
        frames = _parse_sse(resp.text)
        events = [name for name, _ in frames]
        assert 'tool' in events
        assert 'delegated' in events
        delegated_payload = dict(frames)['delegated']
        assert delegated_payload['delegated'] is True
        assert delegated_payload['routing_mode'] == 'detached_timeout'

        # Finish the exact same upstream stream without restarting it.
        release.set()
        for _ in range(50):
            if not external_agents_router._BACKGROUND_VOICE_TASKS:
                break
            await asyncio.sleep(0.02)

        assert starts['count'] == 1
        inbox = await client.get('/v1/approvals/watch-inbox')
        rings = inbox.json()['pending_rings']
        assert len(rings) == 1
        assert rings[0]['reason'] == 'callback_ready'
        assert 'two meetings tomorrow' in rings[0]['reply_text']
        assert rings[0]['audio_url']
