"""Unit and mock-adapter E2E tests for Option A chat/voice routing, 3-step TTS, and /voice-turn."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import math
import struct
import subprocess
import threading
from typing import Any, Optional
import uuid
import wave

from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.api_core.exceptions import NotFound
from google.cloud import firestore
import pytest

import database.chat as chat_db
import database.external_agents as external_agents_db
import database.helpers as db_helpers
import database.voice_preferences as voice_preferences
from dependencies import get_current_user_id
from models.chat import Message, SendMessageRequest
from models.external_agent import (
    ExternalAgentCreate,
    ExternalAgentDiscoveredMetadata,
)
import routers.chat as chat_router
import routers.external_agents as external_agents_router
import utils.chat_turn as chat_turn
from utils.external_agents import (
    RemindAgentAdapter,
    create_external_agent_adapter,
    synthesize_external_agent_speech,
)
import utils.external_agents.voice as agent_voice
from utils.other import endpoints as auth_endpoints


class _FakeSnap:
    def __init__(self, doc_id: str, data: dict[str, Any] | None):
        self.id = doc_id
        self._data = dict(data) if data is not None else None
        self.exists = data is not None

    def to_dict(self) -> dict[str, Any] | None:
        return dict(self._data) if self._data is not None else None


class _FakeDocRef:
    def __init__(self, store: dict[tuple[str, ...], dict[str, Any]], path: tuple[str, ...]):
        self._store = store
        self._path = path
        self.id = path[-1]

    def get(self) -> _FakeSnap:
        return _FakeSnap(self.id, self._store.get(self._path))

    def set(self, data: dict[str, Any], merge: bool = False) -> None:
        if merge and self._path in self._store:
            self._store[self._path] = {**self._store[self._path], **dict(data)}
        else:
            self._store[self._path] = dict(data)

    def update(self, values: dict[str, Any]) -> None:
        if self._path not in self._store:
            raise NotFound(f'Document {self._path} does not exist')
        current = dict(self._store[self._path])
        for key, val in values.items():
            if isinstance(val, firestore.ArrayUnion):
                existing = list(current.get(key) or [])
                for item in val.values:
                    if item not in existing:
                        existing.append(item)
                current[key] = existing
            elif isinstance(val, firestore.Increment):
                current[key] = (current.get(key) or 0) + val.value
            else:
                current[key] = val
        self._store[self._path] = current

    def delete(self) -> None:
        self._store.pop(self._path, None)

    def collection(self, name: str) -> '_FakeCollection':
        return _FakeCollection(self._store, self._path + (name,))


class _FakeQuery:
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

    def where(self, field_path: str | None = None, op_string: str | None = None, value: Any = None, *, filter: Any = None) -> '_FakeQuery':
        if filter is not None:
            field_path = filter.field_path
            op_string = filter.op_string
            value = filter.value
        assert field_path is not None and op_string is not None
        return _FakeQuery(
            self._store,
            self._prefix,
            self._filters + [(field_path, op_string, value)],
            self._order_specs,
            self._limit,
        )

    def order_by(self, field_path: str, direction: Any = None) -> '_FakeQuery':
        return _FakeQuery(
            self._store,
            self._prefix,
            self._filters,
            self._order_specs + [(field_path, direction)],
            self._limit,
        )

    def limit(self, count: int) -> '_FakeQuery':
        return _FakeQuery(self._store, self._prefix, self._filters, self._order_specs, count)

    def select(self, field_paths: Any) -> '_FakeQuery':
        return self

    def start_after(self, snapshot: Any) -> '_FakeQuery':
        return self

    def stream(self) -> list[_FakeSnap]:
        depth = len(self._prefix) + 1
        items: list[tuple[str, dict[str, Any]]] = []
        for path, data in list(self._store.items()):
            if len(path) != depth or path[:-1] != self._prefix:
                continue
            matched = True
            for field_path, op_string, expected in self._filters:
                actual = data.get(field_path)
                if op_string == '==' and actual != expected:
                    matched = False
                    break
            if matched:
                items.append((path[-1], dict(data)))

        for field_path, direction in reversed(self._order_specs):
            reverse = direction == firestore.Query.DESCENDING
            if field_path == '__name__':
                items.sort(key=lambda pair: pair[0], reverse=reverse)
            else:
                epoch = datetime.min.replace(tzinfo=timezone.utc)
                items.sort(
                    key=lambda pair: (
                        pair[1].get(field_path) is not None,
                        pair[1].get(field_path) if pair[1].get(field_path) is not None else epoch,
                    ),
                    reverse=reverse,
                )

        if self._limit is not None:
            items = items[: self._limit]
        return [_FakeSnap(doc_id, data) for doc_id, data in items]


class _FakeCollection(_FakeQuery):
    def document(self, doc_id: str) -> _FakeDocRef:
        return _FakeDocRef(self._store, self._prefix + (doc_id,))

    def add(self, data: dict[str, Any]) -> tuple[Any, _FakeDocRef]:
        doc_id = str(data.get('id') or uuid.uuid4())
        ref = self.document(doc_id)
        ref.set(data)
        return None, ref


class _FakeFirestore:
    def __init__(self) -> None:
        self._store: dict[tuple[str, ...], dict[str, Any]] = {}

    def collection(self, name: str) -> _FakeCollection:
        return _FakeCollection(self._store, (name,))

    def get_all(self, refs: list[_FakeDocRef]) -> list[_FakeSnap]:
        return [ref.get() for ref in refs]


class _MockHttpServer:
    def __init__(self, handler_fn):
        self.requests: list[dict[str, Any]] = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def _handle(self, method: str) -> None:
                length = int(self.headers.get('Content-Length', '0') or '0')
                raw_body = self.rfile.read(length) if length > 0 else b''
                parsed_body: Any = raw_body
                if raw_body and 'application/json' in (self.headers.get('Content-Type') or '').lower():
                    try:
                        parsed_body = json.loads(raw_body.decode('utf-8'))
                    except json.JSONDecodeError:
                        parsed_body = raw_body
                req_record = {
                    'method': method,
                    'path': self.path,
                    'headers': {k.lower(): v for k, v in self.headers.items()},
                    'body': parsed_body,
                    'raw_body': raw_body,
                }
                parent.requests.append(req_record)
                result = handler_fn(req_record)
                status, headers, body = result
                if isinstance(body, (dict, list)):
                    payload = json.dumps(body).encode('utf-8')
                elif isinstance(body, str):
                    payload = body.encode('utf-8')
                else:
                    payload = body
                self.send_response(status)
                for key, val in headers.items():
                    self.send_header(key, val)
                self.send_header('Connection', 'close')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                if payload:
                    self.wfile.write(payload)

            def do_GET(self) -> None:  # noqa: N802
                self._handle('GET')

            def do_POST(self) -> None:  # noqa: N802
                self._handle('POST')

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.base_url = f'http://127.0.0.1:{self._server.server_port}'
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> '_MockHttpServer':
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


@pytest.fixture(autouse=True)
def _allow_local_mock_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('OMI_EXTERNAL_AGENTS_ALLOW_LOOPBACK', 'true')
    monkeypatch.setenv('OMI_EXTERNAL_AGENTS_ALLOW_PRIVATE_NETS', 'true')


def _make_sine_wav_bytes(duration_s: float = 0.25, sample_rate: int = 16000, freq: float = 440.0) -> bytes:
    n_samples = int(duration_s * sample_rate)
    samples = [int(12000 * math.sin(2.0 * math.pi * freq * i / sample_rate)) for i in range(n_samples)]
    pcm = struct.pack(f'<{n_samples}h', *samples)
    buf = BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _make_ogg_opus_bytes(duration_s: float = 0.25) -> bytes:
    wav_bytes = _make_sine_wav_bytes(duration_s=duration_s)
    proc = subprocess.run(
        [
            'ffmpeg',
            '-hide_banner',
            '-loglevel',
            'error',
            '-f',
            'wav',
            '-i',
            'pipe:0',
            '-c:a',
            'libopus',
            '-b:a',
            '24k',
            '-f',
            'ogg',
            'pipe:1',
        ],
        input=wav_bytes,
        capture_output=True,
        check=True,
    )
    assert proc.stdout.startswith(b'OggS')
    return proc.stdout


def _make_gemini_tts_sse_body(duration_s: float = 0.15, sample_rate: int = 24000) -> str:
    n_samples = int(duration_s * sample_rate)
    pcm = struct.pack(f'<{n_samples}h', *[int(8000 * math.sin(2.0 * math.pi * 330.0 * i / sample_rate)) for i in range(n_samples)])
    payload = {
        'candidates': [
            {
                'content': {
                    'role': 'model',
                    'parts': [
                        {
                            'inlineData': {
                                'mimeType': f'audio/L16;codec=pcm;rate={sample_rate}',
                                'data': base64.b64encode(pcm).decode('ascii'),
                            }
                        }
                    ],
                }
            }
        ]
    }
    return f"data: {json.dumps(payload, separators=(',', ':'))}\n\n"


def _parse_omi_chat_sse(raw_text: str) -> list[tuple[str, Any]]:
    frames: list[tuple[str, Any]] = []
    for block in raw_text.split('\n\n'):
        line = block.strip('\r\n')
        if not line.strip():
            continue
        if line.startswith('done: '):
            encoded = line.removeprefix('done: ').strip()
            frames.append(('done', json.loads(base64.b64decode(encoded).decode('utf-8'))))
        elif line.startswith('message: '):
            encoded = line.removeprefix('message: ').strip()
            frames.append(('message', json.loads(base64.b64decode(encoded).decode('utf-8'))))
        elif line.startswith('data: '):
            frames.append(('data', line.removeprefix('data: ').replace('__CRLF__', '\n')))
        elif line.startswith('think: '):
            frames.append(('think', line.removeprefix('think: ').replace('__CRLF__', '\n')))
        elif line.startswith('error: '):
            frames.append(('error', line.removeprefix('error: ')))
    return frames


def _parse_named_sse(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.split('\n\n'):
        if not block.strip():
            continue
        event_name = 'message'
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith('event:'):
                event_name = line[6:].strip()
            elif line.startswith('data:'):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((event_name, json.loads('\n'.join(data_lines))))
    return events


@pytest.fixture
def env_setup(monkeypatch: pytest.MonkeyPatch) -> _FakeFirestore:
    monkeypatch.setenv('ENCRYPTION_SECRET', 'test_external_agents_routing_secret_at_least_48_chars')
    fake_db = _FakeFirestore()
    monkeypatch.setattr(external_agents_db, 'get_firestore_client', lambda: fake_db)
    monkeypatch.setattr(chat_db, 'db', fake_db)
    monkeypatch.setattr(chat_db, 'get_firestore_client', lambda: fake_db)
    monkeypatch.setattr(db_helpers.redis_db, 'get_user_data_protection_level', lambda uid: 'standard')
    monkeypatch.setattr(db_helpers.redis_db, 'set_user_data_protection_level', lambda uid, level: None)
    monkeypatch.setattr(voice_preferences, 'get_data_plane_firestore_client', lambda: fake_db)
    # Bypass Firestore-dependent quota/product/background side effects in unit tests.
    monkeypatch.setattr(chat_turn, 'enforce_chat_quota', lambda *a, **kw: None)
    monkeypatch.setattr(chat_turn, '_record_chat_quota_question', lambda *a, **kw: None)
    monkeypatch.setattr(chat_turn, '_release_chat_quota_question_best_effort', lambda *a, **kw: asyncio.sleep(0))
    monkeypatch.setattr(chat_turn, 'record_product_event', lambda *a, **kw: None)
    monkeypatch.setattr(chat_turn, 'cohort_enabled', lambda *a, **kw: False)
    monkeypatch.setattr(chat_turn, 'try_acquire_goal_extraction_lock', lambda *a, **kw: False)
    monkeypatch.setattr(chat_turn, 'get_available_app_by_id', lambda *a, **kw: None)
    monkeypatch.setattr(chat_router, 'enforce_chat_quota', lambda *a, **kw: None)
    monkeypatch.setattr(chat_router, 'record_chat_quota_question_best_effort', lambda *a, **kw: None)
    monkeypatch.setattr(chat_router, 'try_consume_budget', lambda uid, ms: (True, ms, 600_000))
    monkeypatch.setattr(chat_router, 'get_prerecorded_service', lambda lang: ('parakeet', 'en', 'parakeet'))
    monkeypatch.setattr(chat_router, 'resolve_voice_message_language', lambda uid, lang: lang or 'en')
    monkeypatch.setattr(external_agents_router, 'resolve_voice_message_language', lambda uid, lang: lang or 'en')
    external_agents_router.clear_external_agent_caches()
    return fake_db


def _build_test_client(uid: str = 'uid-routing-1') -> TestClient:
    app = FastAPI()
    app.include_router(chat_router.router)
    app.include_router(external_agents_router.router)
    app.dependency_overrides[get_current_user_id] = lambda: uid
    app.dependency_overrides[auth_endpoints.get_current_user_uid] = lambda: uid
    for route in app.routes:
        dependant = getattr(route, 'dependant', None)
        if dependant is None:
            continue
        for dep in dependant.dependencies:
            if dep.call is not None and dep.call not in app.dependency_overrides:
                if getattr(dep.call, '__name__', '').startswith('rate_limit') or 'with_rate_limit' in repr(dep.call):
                    app.dependency_overrides[dep.call] = lambda: uid
    return TestClient(app)


def test_option_a_main_thread_mirroring_and_continuation(env_setup: _FakeFirestore) -> None:
    turn_counter = {'n': 0}

    def handle(req: dict[str, Any]):
        if req['path'] == '/turns':
            turn_counter['n'] += 1
            body = req['body']
            if turn_counter['n'] == 1:
                assert body['thread_mode'] == 'main'
                assert 'external_thread_id' not in body
                sse = (
                    'event: status\ndata: {"text":"Checking your notes..."}\n\n'
                    'event: tool\ndata: {"name":"search_notes","status":"running","text":"Searching notes"}\n\n'
                    'event: delta\ndata: {"text":"Hello "}\n\n'
                    'event: delta\ndata: {"text":"from harness!"}\n\n'
                    'event: done\ndata: {"text":"Hello from harness!","external_thread_id":"harness-thread-42"}\n\n'
                )
                return 200, {'Content-Type': 'text/event-stream'}, sse
            assert body['thread_mode'] == 'main'
            assert body['external_thread_id'] == 'harness-thread-42'
            sse = (
                'event: delta\ndata: {"text":"Continued reply"}\n\n'
                'event: done\ndata: {"text":"Continued reply","external_thread_id":"harness-thread-42"}\n\n'
            )
            return 200, {'Content-Type': 'text/event-stream'}, sse
        return 404, {'Content-Type': 'application/json'}, {'error': 'not found'}

    uid = 'uid-routing-1'
    with _MockHttpServer(handle) as mock_agent:
        record = external_agents_db.create_external_agent(
            uid,
            ExternalAgentCreate(
                name='Ops Harness',
                adapter='remind_agent',
                endpoint_url=mock_agent.base_url,
                thread_mode='main',
            ),
        )
        client = _build_test_client(uid)

        r1 = client.post(f'/v2/messages?external_agent_id={record.id}', json={'text': 'First question'})
        assert r1.status_code == 200
        frames1 = _parse_omi_chat_sse(r1.text)
        assert ('think', 'Checking your notes...') in frames1
        assert ('think', 'Searching notes') in frames1
        assert [val for kind, val in frames1 if kind == 'data'] == ['Hello ', 'from harness!']
        done1 = [val for kind, val in frames1 if kind == 'done'][0]
        assert done1['text'] == 'Hello from harness!'
        assert done1['external_agent_id'] == record.id
        assert done1['external_thread_id'] == 'harness-thread-42'
        session_id = done1['chat_session_id']
        assert session_id

        stored_session = chat_db.get_chat_session_by_id(uid, session_id)
        assert stored_session is not None
        assert stored_session['external_agent_id'] == record.id
        assert stored_session['external_thread_id'] == 'harness-thread-42'

        mirrored = chat_db.get_messages(uid, limit=10, chat_session_id=session_id)
        assert len(mirrored) == 2
        senders = {m['sender']: m for m in mirrored}
        assert senders['human']['text'] == 'First question'
        assert senders['human']['external_agent_id'] == record.id
        assert senders['human']['external_thread_id'] == 'harness-thread-42'
        assert senders['ai']['text'] == 'Hello from harness!'
        assert senders['ai']['external_agent_id'] == record.id
        assert senders['ai']['external_thread_id'] == 'harness-thread-42'

        r2 = client.post(f'/v2/messages?external_agent_id={record.id}', json={'text': 'Follow up'})
        assert r2.status_code == 200
        done2 = [val for kind, val in _parse_omi_chat_sse(r2.text) if kind == 'done'][0]
        assert done2['chat_session_id'] == session_id
        assert done2['external_thread_id'] == 'harness-thread-42'
        assert done2['text'] == 'Continued reply'
        assert len(chat_db.get_messages(uid, limit=10, chat_session_id=session_id)) == 4


def test_option_a_dedicated_and_new_thread_modes(env_setup: _FakeFirestore) -> None:
    seen_bodies: list[dict[str, Any]] = []

    def handle(req: dict[str, Any]):
        if req['path'] == '/turns':
            body = req['body']
            seen_bodies.append(body)
            n = len(seen_bodies)
            thread_id = body.get('external_thread_id') or f'thread-{n}'
            sse = f'event: done\ndata: {{"text":"reply-{n}","external_thread_id":"{thread_id}"}}\n\n'
            return 200, {'Content-Type': 'text/event-stream'}, sse
        return 404, {'Content-Type': 'application/json'}, {}

    uid = 'uid-modes'
    with _MockHttpServer(handle) as mock_agent:
        record = external_agents_db.create_external_agent(
            uid,
            ExternalAgentCreate(
                name='Dedicated Agent',
                adapter='remind_agent',
                endpoint_url=mock_agent.base_url,
                thread_mode='dedicated',
            ),
        )
        client = _build_test_client(uid)

        # Turn 1 creates dedicated session + thread-1
        r1 = client.post(f'/v2/messages?external_agent_id={record.id}', json={'text': 'Dedicated turn 1'})
        done1 = [v for k, v in _parse_omi_chat_sse(r1.text) if k == 'done'][0]
        dedicated_sid = done1['chat_session_id']
        assert done1['external_thread_id'] == 'thread-1'

        # Turn 2 targeting explicit chat_session_id continues thread-1
        r2 = client.post(
            f'/v2/messages?external_agent_id={record.id}&chat_session_id={dedicated_sid}',
            json={'text': 'Dedicated turn 2'},
        )
        done2 = [v for k, v in _parse_omi_chat_sse(r2.text) if k == 'done'][0]
        assert done2['chat_session_id'] == dedicated_sid
        assert done2['external_thread_id'] == 'thread-1'
        assert seen_bodies[1]['thread_mode'] == 'dedicated'
        assert seen_bodies[1]['external_thread_id'] == 'thread-1'

        # Turn 3 with per-turn thread_mode=new omits old external_thread_id and creates a fresh session
        r3 = client.post(
            f'/v2/messages?external_agent_id={record.id}&thread_mode=new',
            json={'text': 'Fresh topic'},
        )
        done3 = [v for k, v in _parse_omi_chat_sse(r3.text) if k == 'done'][0]
        assert done3['chat_session_id'] != dedicated_sid
        assert done3['external_thread_id'] == 'thread-3'
        assert seen_bodies[2]['thread_mode'] == 'new'
        assert 'external_thread_id' not in seen_bodies[2]


def test_option_a_stateless_openai_adapter_mirroring_and_history(env_setup: _FakeFirestore) -> None:
    captured_payloads: list[dict[str, Any]] = []

    def handle(req: dict[str, Any]):
        if req['path'] == '/v1/chat/completions':
            captured_payloads.append(req['body'])
            n = len(captured_payloads)
            sse = (
                f'data: {json.dumps({"choices": [{"delta": {"content": f"OpenAI answer {n}"}}]})}\n\n'
                f'data: {json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]})}\n\n'
                'data: [DONE]\n\n'
            )
            return 200, {'Content-Type': 'text/event-stream'}, sse
        return 404, {'Content-Type': 'application/json'}, {}

    uid = 'uid-openai'
    with _MockHttpServer(handle) as mock_openai:
        record = external_agents_db.create_external_agent(
            uid,
            ExternalAgentCreate(
                name='Stateless OpenAI',
                adapter='openai',
                endpoint_url=mock_openai.base_url,
                model='gpt-test',
                thread_mode='main',
            ),
        )
        client = _build_test_client(uid)

        r1 = client.post(f'/v2/messages?external_agent_id={record.id}', json={'text': 'Remember blue'})
        done1 = [v for k, v in _parse_omi_chat_sse(r1.text) if k == 'done'][0]
        assert done1['text'] == 'OpenAI answer 1'
        assert captured_payloads[0]['messages'] == [{'role': 'user', 'content': 'Remember blue'}]

        r2 = client.post(f'/v2/messages?external_agent_id={record.id}', json={'text': 'What color?'})
        done2 = [v for k, v in _parse_omi_chat_sse(r2.text) if k == 'done'][0]
        assert done2['chat_session_id'] == done1['chat_session_id']
        assert captured_payloads[1]['messages'] == [
            {'role': 'user', 'content': 'Remember blue'},
            {'role': 'assistant', 'content': 'OpenAI answer 1'},
            {'role': 'user', 'content': 'What color?'},
        ]

        # thread_mode=new does not leak prior history
        r3 = client.post(
            f'/v2/messages?external_agent_id={record.id}',
            json={'text': 'Clean slate', 'thread_mode': 'new'},
        )
        done3 = [v for k, v in _parse_omi_chat_sse(r3.text) if k == 'done'][0]
        assert done3['chat_session_id'] != done1['chat_session_id']
        assert captured_payloads[2]['messages'] == [{'role': 'user', 'content': 'Clean slate'}]


def test_default_agent_routing_and_builtin_chat_preservation(
    env_setup: _FakeFirestore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    builtin_calls: list[dict[str, Any]] = []

    async def fake_execute_chat_stream(uid, messages, app, *, callback_data=None, chat_session=None, **kwargs):
        builtin_calls.append(
            {
                'uid': uid,
                'last_text': messages[-1].text if messages else None,
                'chat_session_id': chat_session.id if chat_session else None,
            }
        )
        callback_data['answer'] = 'Built-in reMIND reply'
        yield 'data: Built-in reMIND reply'
        yield None

    monkeypatch.setattr(chat_turn, 'execute_chat_stream', fake_execute_chat_stream)

    external_calls: list[str] = []

    def handle(req: dict[str, Any]):
        if req['path'] == '/turns':
            external_calls.append(req['body']['prompt'])
            return 200, {'Content-Type': 'text/event-stream'}, 'event: done\ndata: {"text":"Default external reply","external_thread_id":"ext-main"}\n\n'
        return 404, {'Content-Type': 'application/json'}, {}

    uid = 'uid-default-vs-builtin'
    client = _build_test_client(uid)

    # 1. No external agents configured -> built-in chat runs untouched
    r_no_agent = client.post('/v2/messages', json={'text': 'Plain built-in question'})
    assert r_no_agent.status_code == 200
    assert [v for k, v in _parse_omi_chat_sse(r_no_agent.text) if k == 'done'][0]['text'] == 'Built-in reMIND reply'
    assert len(builtin_calls) == 1

    with _MockHttpServer(handle) as mock_agent:
        default_agent = external_agents_db.create_external_agent(
            uid,
            ExternalAgentCreate(
                name='Default Agent',
                adapter='remind_agent',
                endpoint_url=mock_agent.base_url,
                is_default=True,
            ),
        )

        # 2. Default external agent active + plugin_id unset -> routes to default external agent
        r_default = client.post('/v2/messages', json={'text': 'Should hit default external'})
        assert r_default.status_code == 200
        done_ext = [v for k, v in _parse_omi_chat_sse(r_default.text) if k == 'done'][0]
        assert done_ext['text'] == 'Default external reply'
        assert done_ext['external_agent_id'] == default_agent.id
        assert external_calls == ['Should hit default external']
        assert len(builtin_calls) == 1

        # 3. plugin_id set -> routes to built-in plugin chat, NOT external agent
        r_plugin = client.post('/v2/messages?plugin_id=mentor', json={'text': 'Plugin question'})
        assert r_plugin.status_code == 200
        assert [v for k, v in _parse_omi_chat_sse(r_plugin.text) if k == 'done'][0]['text'] == 'Built-in reMIND reply'
        assert len(builtin_calls) == 2
        assert len(external_calls) == 1

        # 4. Explicit external_agent_id=builtin -> selects built-in chat even with default external agent,
        # and does not write into the external agent's mirrored session.
        r_builtin = client.post('/v2/messages?external_agent_id=builtin', json={'text': 'Explicit built-in'})
        assert r_builtin.status_code == 200
        assert [v for k, v in _parse_omi_chat_sse(r_builtin.text) if k == 'done'][0]['text'] == 'Built-in reMIND reply'
        assert len(builtin_calls) == 3
        assert builtin_calls[-1]['chat_session_id'] != done_ext['chat_session_id']
        assert len(external_calls) == 1

        # 5. Unknown explicit external_agent_id -> 404
        r_404 = client.post('/v2/messages?external_agent_id=does-not-exist', json={'text': 'Nope'})
        assert r_404.status_code == 404


def test_v2_voice_messages_external_agent_and_builtin_preservation(
    env_setup: _FakeFirestore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wav_bytes = _make_sine_wav_bytes()

    def fake_retrieve(files, uid):
        return [f'/tmp/{uid}_fake.wav']

    def fake_decode(paths):
        return paths

    monkeypatch.setattr(chat_router, 'retrieve_file_paths', fake_retrieve)
    monkeypatch.setattr(chat_router, 'decode_files_to_wav', fake_decode)
    monkeypatch.setattr(chat_router, 'read_wav_duration_ms', lambda path: 250)
    monkeypatch.setattr(chat_router, '_cleanup_temp_voice_wavs', lambda paths, uid: None)
    monkeypatch.setattr(
        chat_router,
        'transcribe_voice_message_segment',
        lambda path, uid, lang='en': ('Check my deployment status', 'en'),
    )

    builtin_voice_called = {'count': 0}

    async def fake_builtin_voice_stream(path, uid, language='en', platform=None):
        builtin_voice_called['count'] += 1
        user_msg = Message(
            id=str(uuid.uuid4()),
            text='Built-in voice prompt',
            created_at=datetime.now(timezone.utc),
            sender='human',
            type='text',
        )
        ai_msg = Message(
            id=str(uuid.uuid4()),
            text='Built-in voice reply',
            created_at=datetime.now(timezone.utc),
            sender='ai',
            type='text',
        )
        yield f"message: {base64.b64encode(user_msg.model_dump_json().encode()).decode()}\n\n"
        yield f"done: {base64.b64encode(ai_msg.model_dump_json().encode()).decode()}\n\n"

    monkeypatch.setattr(chat_router, 'process_voice_message_segment_stream', fake_builtin_voice_stream)

    def handle(req: dict[str, Any]):
        if req['path'] == '/turns':
            assert req['body']['prompt'] == 'Check my deployment status'
            return (
                200,
                {'Content-Type': 'text/event-stream'},
                'event: delta\ndata: {"text":"All green!"}\n\n'
                'event: done\ndata: {"text":"All green!","external_thread_id":"voice-thread-7"}\n\n',
            )
        return 404, {'Content-Type': 'application/json'}, {}

    uid = 'uid-voice-msg'
    client = _build_test_client(uid)

    # Without external agents -> uses built-in process_voice_message_segment_stream
    r_builtin = client.post(
        '/v2/voice-messages',
        files=[('files', ('clip.wav', wav_bytes, 'audio/wav'))],
    )
    assert r_builtin.status_code == 200
    assert builtin_voice_called['count'] == 1

    with _MockHttpServer(handle) as mock_agent:
        agent = external_agents_db.create_external_agent(
            uid,
            ExternalAgentCreate(
                name='Voice Ops',
                adapter='remind_agent',
                endpoint_url=mock_agent.base_url,
                is_default=True,
            ),
        )

        # Default external agent intercepts /v2/voice-messages when plugin_id is unset
        r_ext = client.post(
            '/v2/voice-messages',
            files=[('files', ('clip.wav', wav_bytes, 'audio/wav'))],
        )
        assert r_ext.status_code == 200
        frames = _parse_omi_chat_sse(r_ext.text)
        msg_frame = [v for k, v in frames if k == 'message'][0]
        done_frame = [v for k, v in frames if k == 'done'][0]
        assert msg_frame['text'] == 'Check my deployment status'
        assert done_frame['text'] == 'All green!'
        assert done_frame['external_agent_id'] == agent.id
        assert done_frame['external_thread_id'] == 'voice-thread-7'
        assert builtin_voice_called['count'] == 1

        # Explicit external_agent_id=builtin still reaches built-in voice stream
        r_override = client.post(
            '/v2/voice-messages',
            files=[('files', ('clip.wav', wav_bytes, 'audio/wav'))],
            data={'external_agent_id': 'builtin'},
        )
        assert r_override.status_code == 200
        assert builtin_voice_called['count'] == 2


def test_external_agent_chat_error_redacts_secrets_and_urls(env_setup: _FakeFirestore) -> None:
    secret_val = 'Bearer top_secret_routing_token_xyz'

    def handle(req: dict[str, Any]):
        return 502, {'Content-Type': 'application/json'}, {'error': f'Failed using {secret_val} at http://10.9.9.9:8080/secret'}

    uid = 'uid-redact'
    with _MockHttpServer(handle) as mock_agent:
        agent = external_agents_db.create_external_agent(
            uid,
            ExternalAgentCreate(
                name='Failing Agent',
                adapter='remind_agent',
                endpoint_url=mock_agent.base_url,
                auth_header=secret_val,
            ),
        )
        client = _build_test_client(uid)
        resp = client.post(f'/v2/messages?external_agent_id={agent.id}', json={'text': 'Trigger failure'})
        assert resp.status_code == 200
        assert 'top_secret_routing_token_xyz' not in resp.text
        assert mock_agent.base_url not in resp.text
        frames = _parse_omi_chat_sse(resp.text)
        assert any(k == 'error' for k, _ in frames)
        assert any(k == 'done' for k, _ in frames)


def test_three_step_tts_resolution_all_paths(
    env_setup: _FakeFirestore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid = 'uid-tts'
    voice_preferences.set_assistant_voice(uid, 'Zephyr')

    # Step 1: Adapter-native TTS pass-through
    native_mp3 = b'ID3-native-adapter-audio-bytes'
    native_tts_requests: list[dict[str, Any]] = []
    native_mode = {'status': 200}

    def agent_handler(req: dict[str, Any]):
        if req['path'] == '/tts/speak':
            native_tts_requests.append(req['body'])
            if native_mode['status'] == 200:
                return 200, {'Content-Type': 'audio/mpeg'}, native_mp3
            return native_mode['status'], {'Content-Type': 'application/json'}, {'error': 'unsupported'}
        return 404, {'Content-Type': 'application/json'}, {}

    # Mock reMIND local tts-kokoro (Gemini SSE -> ffmpeg MP3)
    kokoro_voices_seen: list[str] = []
    kokoro_reject_voice = {'name': None}

    def kokoro_handler(req: dict[str, Any]):
        voice = req['body']['generationConfig']['speechConfig']['voiceConfig']['voice']
        kokoro_voices_seen.append(voice)
        if kokoro_reject_voice['name'] and voice == kokoro_reject_voice['name']:
            return 400, {'Content-Type': 'application/json'}, {'error': {'code': 400, 'message': 'bad voice'}}
        return 200, {'Content-Type': 'text/event-stream'}, _make_gemini_tts_sse_body()

    # Mock external OpenAI /v1/audio/speech endpoint
    openai_tts_requests: list[dict[str, Any]] = []

    def openai_tts_handler(req: dict[str, Any]):
        openai_tts_requests.append(req['body'])
        if req['body'].get('voice') == 'rejected_voice':
            return 400, {'Content-Type': 'application/json'}, {'error': 'unknown voice'}
        return 200, {'Content-Type': 'audio/mpeg'}, b'ID3-openai-tts-bytes'

    with (
        _MockHttpServer(agent_handler) as mock_agent,
        _MockHttpServer(kokoro_handler) as mock_kokoro,
        _MockHttpServer(openai_tts_handler) as mock_openai_tts,
    ):
        monkeypatch.setenv(
            'OMI_GEMINI_TTS_URL',
            f'{mock_kokoro.base_url}/v1beta/models/gemini-3.8-flash-lite-tts:streamGenerateContent?alt=sse',
        )
        monkeypatch.delenv('TTS_EXTERNAL_URL', raising=False)
        monkeypatch.delenv('OMI_TTS_SPEECH_URL', raising=False)
        monkeypatch.delenv('TTS_MODE', raising=False)

        record = external_agents_db.create_external_agent(
            uid,
            ExternalAgentCreate(
                name='Voice Agent',
                adapter='remind_agent',
                endpoint_url=mock_agent.base_url,
                voice_override_id='af_bella',
            ),
        )
        adapter = create_external_agent_adapter(record, uid=uid)
        assert isinstance(adapter, RemindAgentAdapter)

        discovered_native = ExternalAgentDiscoveredMetadata(
            native_tts=True,
            voice_id='discovered_voice',
            source='manifest',
            reachable=True,
        )

        # Path 1: native_tts=True -> adapter.speak succeeds
        res1 = asyncio.run(
            synthesize_external_agent_speech(
                uid,
                'Hello from step one',
                record,
                adapter,
                discovered=discovered_native,
            )
        )
        assert res1.source == 'adapter_native'
        assert res1.audio == native_mp3
        assert res1.content_type == 'audio/mpeg'
        assert res1.voice_id == 'af_bella'
        assert native_tts_requests[-1]['voice_id'] == 'af_bella'
        assert kokoro_voices_seen == []

        # Path 1 -> 2 fallback: native_tts=True but adapter.speak returns 501 -> falls back to tts-kokoro with voice_override_id
        native_mode['status'] = 501
        res2 = asyncio.run(
            synthesize_external_agent_speech(
                uid,
                'Fallback to agent voice',
                record,
                adapter,
                discovered=discovered_native,
            )
        )
        assert res2.source == 'remind_agent_voice'
        assert res2.voice_id == 'af_bella'
        assert res2.content_type == 'audio/mpeg'
        assert len(res2.audio) > 100
        assert kokoro_voices_seen == ['af_bella']

        # Path 2 -> 3 fallback: agent voice rejected -> falls back to reMIND global default voice ('Zephyr')
        kokoro_reject_voice['name'] = 'af_bella'
        res3 = asyncio.run(
            synthesize_external_agent_speech(
                uid,
                'Fallback to global default',
                record,
                adapter,
                discovered=ExternalAgentDiscoveredMetadata(native_tts=False, source='manifest'),
            )
        )
        assert res3.source == 'remind_default_voice'
        assert res3.voice_id == 'Zephyr'
        assert res3.content_type == 'audio/mpeg'
        assert kokoro_voices_seen[-2:] == ['af_bella', 'Zephyr']

        # Path 3 direct: no native_tts, no voice_override_id, no discovered voice_id -> straight to global default
        record_no_voice = external_agents_db.create_external_agent(
            uid,
            ExternalAgentCreate(
                name='Plain Agent',
                adapter='openai',
                endpoint_url=mock_agent.base_url,
            ),
        )
        res3_direct = asyncio.run(
            synthesize_external_agent_speech(
                uid,
                'Direct global default',
                record_no_voice,
                create_external_agent_adapter(record_no_voice, uid=uid),
                discovered=ExternalAgentDiscoveredMetadata(native_tts=False, voice_id=None, source='default'),
            )
        )
        assert res3_direct.source == 'remind_default_voice'
        assert res3_direct.voice_id == 'Zephyr'

        # Path 2 via external /v1/audio/speech (TTS_MODE=external + TTS_EXTERNAL_URL)
        monkeypatch.setenv('TTS_MODE', 'external')
        monkeypatch.setenv('TTS_EXTERNAL_URL', mock_openai_tts.base_url)
        monkeypatch.setenv('TTS_EXTERNAL_VOICE', 'alloy')
        res_ext = asyncio.run(
            synthesize_external_agent_speech(
                uid,
                'External speech test',
                record_no_voice,
                create_external_agent_adapter(record_no_voice, uid=uid),
                discovered=ExternalAgentDiscoveredMetadata(native_tts=False, voice_id='nova', source='manifest'),
            )
        )
        assert res_ext.source == 'remind_agent_voice'
        assert res_ext.voice_id == 'nova'
        assert res_ext.audio == b'ID3-openai-tts-bytes'
        assert openai_tts_requests[-1]['voice'] == 'nova'

        # Path 2 -> 3 fallback on external /v1/audio/speech uses TTS_EXTERNAL_VOICE ('alloy')
        res_ext_fallback = asyncio.run(
            synthesize_external_agent_speech(
                uid,
                'External speech fallback',
                record_no_voice,
                create_external_agent_adapter(record_no_voice, uid=uid),
                discovered=ExternalAgentDiscoveredMetadata(native_tts=False, voice_id='rejected_voice', source='manifest'),
            )
        )
        assert res_ext_fallback.source == 'remind_default_voice'
        assert res_ext_fallback.voice_id == 'alloy'
        assert openai_tts_requests[-1]['voice'] == 'alloy'


def test_voice_turn_endpoint_wav_json_and_opus_sse_e2e(
    env_setup: _FakeFirestore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid = 'uid-voice-turn'
    other_uid = 'uid-other-user'
    stt_calls: list[dict[str, Any]] = []
    stt_response = {'text': 'Status report on sector seven'}

    def fake_transcribe_pcm_bytes(audio_bytes, uid_arg, *, language='en', encoding='linear16', sample_rate=16000, channels=1):
        stt_calls.append({'len': len(audio_bytes), 'sample_rate': sample_rate, 'channels': channels, 'language': language})
        return stt_response['text'], 'en'

    monkeypatch.setattr(external_agents_router, 'transcribe_pcm_bytes', fake_transcribe_pcm_bytes)

    native_audio = b'ID3-codec-reply-audio'
    turn_bodies: list[dict[str, Any]] = []

    def agent_handler(req: dict[str, Any]):
        if req['path'] == '/agent.json':
            return 200, {'Content-Type': 'application/json'}, {
                'name': 'Codec Ops',
                'voice_id': 'codec_voice',
                'capabilities': {'streaming': True, 'native_tts': True, 'threads': True},
            }
        if req['path'] == '/turns':
            turn_bodies.append(req['body'])
            thread_id = req['body'].get('external_thread_id') or 'codec-thread-99'
            sse = (
                'event: status\ndata: {"text":"Opening codec channel..."}\n\n'
                'event: tool\ndata: {"name":"telemetry","status":"running","text":"Reading telemetry"}\n\n'
                'event: delta\ndata: {"text":"Sector seven "}\n\n'
                'event: delta\ndata: {"text":"is clear."}\n\n'
                f'event: done\ndata: {{"text":"Sector seven is clear.","external_thread_id":"{thread_id}"}}\n\n'
            )
            return 200, {'Content-Type': 'text/event-stream'}, sse
        if req['path'] == '/tts/speak':
            return 200, {'Content-Type': 'audio/mpeg'}, native_audio
        return 404, {'Content-Type': 'application/json'}, {}

    with _MockHttpServer(agent_handler) as mock_agent:
        agent = external_agents_db.create_external_agent(
            uid,
            ExternalAgentCreate(
                name='Codec Ops',
                adapter='remind_agent',
                endpoint_url=mock_agent.base_url,
                thread_mode='main',
            ),
        )
        client = _build_test_client(uid)
        other_client = _build_test_client(other_uid)

        # 1. WAV multipart upload -> JSON response
        wav_bytes = _make_sine_wav_bytes()
        r_json = client.post(
            f'/v1/external-agents/{agent.id}/voice-turn',
            files={'file': ('watch.wav', wav_bytes, 'audio/wav')},
            data={'language': 'en'},
        )
        assert r_json.status_code == 200
        payload = r_json.json()
        assert payload['agent_id'] == agent.id
        assert payload['transcript'] == 'Status report on sector seven'
        assert payload['reply_text'] == 'Sector seven is clear.'
        assert payload['external_thread_id'] == 'codec-thread-99'
        assert payload['tts_source'] == 'adapter_native'
        assert payload['tts_voice_id'] == 'codec_voice'
        assert payload['audio_content_type'] == 'audio/mpeg'
        assert base64.b64decode(payload['audio_base64']) == native_audio
        assert payload['audio_url'].startswith(f'/v1/external-agents/{agent.id}/voice-audio/')

        # Owner can fetch cached audio_url; other user gets 404
        r_audio = client.get(payload['audio_url'])
        assert r_audio.status_code == 200
        assert r_audio.content == native_audio
        assert r_audio.headers['content-type'].startswith('audio/mpeg')
        assert other_client.get(payload['audio_url']).status_code == 404

        # Mirrored pair persisted in chat_sessions
        mirrored = chat_db.get_messages(uid, limit=10, chat_session_id=payload['chat_session_id'])
        assert len(mirrored) == 2

        # 2. Real Ogg/Opus clip (raw binary body) -> SSE response, continuing codec-thread-99
        opus_bytes = _make_ogg_opus_bytes()
        r_sse = client.post(
            f'/v1/external-agents/{agent.id}/voice-turn?stream=true',
            content=opus_bytes,
            headers={'Content-Type': 'audio/ogg'},
        )
        assert r_sse.status_code == 200
        assert r_sse.headers['content-type'].startswith('text/event-stream')
        events = _parse_named_sse(r_sse.text)
        event_names = [name for name, _ in events]
        assert event_names == ['transcript', 'status', 'tool', 'delta', 'delta', 'audio', 'done']
        done_payload = events[-1][1]
        assert done_payload['external_thread_id'] == 'codec-thread-99'
        assert done_payload['chat_session_id'] == payload['chat_session_id']
        assert done_payload['reply_text'] == 'Sector seven is clear.'
        assert base64.b64decode(done_payload['audio_base64']) == native_audio
        assert turn_bodies[1]['external_thread_id'] == 'codec-thread-99'
        assert stt_calls[-1]['sample_rate'] == 16000
        assert stt_calls[-1]['channels'] == 1
        assert stt_calls[-1]['len'] > 0

        # 3. Edge cases: unknown agent -> 404, empty audio -> 400, silence -> 422 / SSE error
        assert client.post('/v1/external-agents/unknown-id/voice-turn', content=wav_bytes).status_code == 404
        assert client.post(f'/v1/external-agents/{agent.id}/voice-turn', content=b'').status_code == 400

        stt_response['text'] = None
        assert client.post(
            f'/v1/external-agents/{agent.id}/voice-turn',
            content=wav_bytes,
            headers={'Content-Type': 'audio/wav'},
        ).status_code == 422

        r_silent_sse = client.post(
            f'/v1/external-agents/{agent.id}/voice-turn?stream=true',
            content=wav_bytes,
            headers={'Content-Type': 'audio/wav'},
        )
        assert r_silent_sse.status_code == 200
        silent_events = _parse_named_sse(r_silent_sse.text)
        assert silent_events[0][0] == 'error'
        assert silent_events[0][1]['error'] == 'no_speech'


def test_get_messages_isolates_external_agents_and_builtin_chat(
    env_setup: _FakeFirestore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_execute_chat_stream(uid, messages, app, *, callback_data=None, chat_session=None, **kwargs):
        callback_data['answer'] = 'Built-in reply'
        yield 'data: Built-in reply'
        yield None

    monkeypatch.setattr(chat_turn, 'execute_chat_stream', fake_execute_chat_stream)

    def handle(req: dict[str, Any]):
        if req['path'] == '/turns':
            prompt = req['body']['prompt']
            tid = req['body'].get('external_thread_id') or f'thr-{abs(hash(prompt)) % 10000}'
            reply = f'Echo: {prompt}'
            sse = f'event: done\ndata: {json.dumps({"text": reply, "external_thread_id": tid})}\n\n'
            return 200, {'Content-Type': 'text/event-stream'}, sse
        return 404, {'Content-Type': 'application/json'}, {}

    uid = 'uid-history-isolation'
    client = _build_test_client(uid)

    # Seed one built-in turn before any external agent exists
    r_builtin = client.post('/v2/messages', json={'text': 'Builtin question'})
    assert r_builtin.status_code == 200

    with _MockHttpServer(handle) as mock_agent:
        gaia = external_agents_db.create_external_agent(
            uid,
            ExternalAgentCreate(
                name='Gaia',
                adapter='remind_agent',
                endpoint_url=mock_agent.base_url,
                is_default=True,
                thread_mode='dedicated',
            ),
        )
        freya = external_agents_db.create_external_agent(
            uid,
            ExternalAgentCreate(
                name='Freya',
                adapter='remind_agent',
                endpoint_url=mock_agent.base_url,
                is_default=False,
                thread_mode='dedicated',
            ),
        )

        # Send one turn to Gaia; leave Freya untouched
        r_gaia = client.post(f'/v2/messages?external_agent_id={gaia.id}', json={'text': 'Gaia only prompt'})
        assert r_gaia.status_code == 200

        # 1. GET /v2/messages with Gaia returns ONLY Gaia's mirrored messages
        gaia_msgs = client.get(f'/v2/messages?external_agent_id={gaia.id}').json()
        gaia_texts = {m['text'] for m in gaia_msgs}
        assert gaia_texts == {'Gaia only prompt', 'Echo: Gaia only prompt'}

        # 2. GET /v2/messages with Freya (no session yet) returns [] — never Gaia or built-in
        freya_msgs = client.get(f'/v2/messages?external_agent_id={freya.id}').json()
        assert freya_msgs == []

        # 3. GET /v2/messages with builtin returns ONLY built-in messages — never Gaia
        builtin_msgs = client.get('/v2/messages?external_agent_id=builtin').json()
        builtin_texts = {m['text'] for m in builtin_msgs}
        assert 'Builtin question' in builtin_texts
        assert 'Built-in reply' in builtin_texts
        assert 'Gaia only prompt' not in builtin_texts
        assert 'Echo: Gaia only prompt' not in builtin_texts

        # 4. GET /v2/messages with no external_agent_id follows default external agent (Gaia)
        default_msgs = client.get('/v2/messages').json()
        assert {m['text'] for m in default_msgs} == {'Gaia only prompt', 'Echo: Gaia only prompt'}

        # 5. Send one turn to Freya -> Freya returns only Freya's messages, Gaia still only Gaia's
        r_freya = client.post(f'/v2/messages?external_agent_id={freya.id}', json={'text': 'Freya only prompt'})
        assert r_freya.status_code == 200
        assert {m['text'] for m in client.get(f'/v2/messages?external_agent_id={freya.id}').json()} == {
            'Freya only prompt',
            'Echo: Freya only prompt',
        }
        assert {m['text'] for m in client.get(f'/v2/messages?external_agent_id={gaia.id}').json()} == {
            'Gaia only prompt',
            'Echo: Gaia only prompt',
        }
