"""Unit tests for ExternalAgentAdapter, OpenAICompatibleAdapter, and RemindAgentAdapter."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import time
from typing import Any, Callable

import pytest

from database.external_agents import encrypt_auth_header
from models.external_agent import ExternalAgentRecord
from utils.external_agents import (
    ExternalAgentAudio,
    ExternalAgentAuthError,
    ExternalAgentCancelledError,
    ExternalAgentEvent,
    ExternalAgentProtocolError,
    ExternalAgentTimeoutError,
    ExternalAgentUpstreamError,
    OpenAICompatibleAdapter,
    RemindAgentAdapter,
    create_external_agent_adapter,
    resolve_openai_chat_completions_url,
    safe_error_for_chat,
    sanitize_error_message,
)


class _StreamingMockServer:
    """Local threaded HTTP server supporting chunked SSE, delays, and binary responses."""

    def __init__(self, handlers: dict[tuple[str, str], Callable[[BaseHTTPRequestHandler, bytes], None]]):
        self.handlers = handlers
        self.requests: list[dict[str, Any]] = []
        self.stream_closed = threading.Event()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def _dispatch(self, method: str) -> None:
                length = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(length) if length > 0 else b''
                parent.requests.append(
                    {
                        'method': method,
                        'path': self.path,
                        'headers': {k.lower(): v for k, v in self.headers.items()},
                        'body': body,
                    }
                )
                handler = parent.handlers.get((method, self.path))
                if handler is None:
                    raw = b'not found'
                    self.send_response(404)
                    self.send_header('Content-Type', 'text/plain')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                try:
                    handler(self, body)
                except (BrokenPipeError, ConnectionResetError):
                    parent.stream_closed.set()

            def do_GET(self) -> None:  # noqa: N802
                self._dispatch('GET')

            def do_POST(self) -> None:  # noqa: N802
                self._dispatch('POST')

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self._server.daemon_threads = True
        self.base_url = f'http://127.0.0.1:{self._server.server_port}'
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> '_StreamingMockServer':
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


def _send_bytes(handler: BaseHTTPRequestHandler, status: int, content_type: str, data: bytes, extra_headers: dict[str, str] | None = None) -> None:
    handler.send_response(status)
    handler.send_header('Content-Type', content_type)
    handler.send_header('Content-Length', str(len(data)))
    for k, v in (extra_headers or {}).items():
        handler.send_header(k, v)
    handler.end_headers()
    handler.wfile.write(data)


def _send_sse(
    handler: BaseHTTPRequestHandler,
    chunks: list[tuple[float, bytes]],
    *,
    status: int = 200,
    extra_headers: dict[str, str] | None = None,
) -> None:
    handler.send_response(status)
    handler.send_header('Content-Type', 'text/event-stream; charset=utf-8')
    handler.send_header('Cache-Control', 'no-cache')
    handler.send_header('Connection', 'close')
    for k, v in (extra_headers or {}).items():
        handler.send_header(k, v)
    handler.end_headers()
    for delay, payload in chunks:
        if delay > 0:
            time.sleep(delay)
        handler.wfile.write(payload)
        handler.wfile.flush()


def _unused_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def test_openai_url_resolution():
    assert resolve_openai_chat_completions_url('http://127.0.0.1:11434') == 'http://127.0.0.1:11434/v1/chat/completions'
    assert resolve_openai_chat_completions_url('http://127.0.0.1:11434/') == 'http://127.0.0.1:11434/v1/chat/completions'
    assert resolve_openai_chat_completions_url('http://127.0.0.1:11434/v1') == 'http://127.0.0.1:11434/v1/chat/completions'
    assert (
        resolve_openai_chat_completions_url('http://127.0.0.1:11434/v1/chat/completions')
        == 'http://127.0.0.1:11434/v1/chat/completions'
    )
    assert (
        resolve_openai_chat_completions_url('http://127.0.0.1:8080/custom/chat/completions')
        == 'http://127.0.0.1:8080/custom/chat/completions'
    )


@pytest.mark.asyncio
async def test_openai_adapter_streaming_headers_exact_url_and_thread_propagation():
    secret = 'Bearer openai-secret-token-xyz'

    def _chat_handler(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        if handler.headers.get('Authorization') != secret:
            _send_bytes(handler, 401, 'application/json', b'{"error":"unauthorized"}')
            return
        chunks = [
            (0.0, b': keep-alive\n\n'),
            (
                0.0,
                b'data: {"choices":[{"delta":{"reasoning_content":"step 1"},"finish_reason":null}]}\n\n',
            ),
            (
                0.0,
                b'data: {"choices":[{"delta":{"tool_calls":[{"function":{"name":"lookup_notes"}}]},"finish_reason":null}]}\n\n',
            ),
            (
                0.0,
                b'data: {"choices":[{"delta":{"content":"Hello"},"finish_reason":null}]}\n\n',
            ),
            (
                0.0,
                b'data: {"choices":[{"delta":{"content":" world!"},"finish_reason":"stop"}]}\n\n',
            ),
            (0.0, b'data: [DONE]\n\n'),
        ]
        _send_sse(handler, chunks, extra_headers={'X-External-Thread-Id': 'openai-thr-99'})

    with _StreamingMockServer({('POST', '/v1/chat/completions'): _chat_handler}) as srv:
        adapter = OpenAICompatibleAdapter(
            srv.base_url,
            auth_headers={'Authorization': secret},
            model='qwen2.5:14b',
        )

        meta = await adapter.discover()
        assert meta.source == 'default'
        assert meta.chat is True
        assert meta.streaming is True
        assert meta.native_tts is False
        assert meta.threads is False
        assert meta.approvals is False
        assert await adapter.speak('hello') is None

        events: list[ExternalAgentEvent] = []
        async for ev in adapter.stream_turn(
            'Summarize my notes',
            session_id='sess-123',
            external_thread_id='prev-thr-7',
            thread_mode='dedicated',
            metadata={
                'uid': 'uid-42',
                'system_prompt': 'Be concise.',
                'history': [{'role': 'user', 'content': 'Hi'}, {'role': 'assistant', 'content': 'Hello'}],
            },
        ):
            events.append(ev)

        assert [e.type for e in events] == ['status', 'tool', 'delta', 'delta', 'done']
        assert events[0].text == 'Thinking...'
        assert events[1].tool_name == 'lookup_notes'
        assert events[1].tool_status == 'running'
        assert events[2].text == 'Hello'
        assert events[3].text == ' world!'
        assert events[4].text == 'Hello world!'
        assert events[4].external_thread_id == 'openai-thr-99'
        assert events[4].finish_reason == 'stop'

        assert len(srv.requests) == 1
        req = srv.requests[0]
        assert req['headers']['authorization'] == secret
        assert req['headers']['x-session-id'] == 'prev-thr-7'
        assert req['headers']['x-user-id'] == 'uid-42'
        sent = json.loads(req['body'].decode('utf-8'))
        assert sent['stream'] is True
        assert sent['model'] == 'qwen2.5:14b'
        assert sent['user'] == 'uid-42'
        assert sent['messages'] == [
            {'role': 'system', 'content': 'Be concise.'},
            {'role': 'user', 'content': 'Hi'},
            {'role': 'assistant', 'content': 'Hello'},
            {'role': 'user', 'content': 'Summarize my notes'},
        ]

        # thread_mode='new' must NOT reuse prior external_thread_id on X-Session-Id.
        events_new = [
            ev
            async for ev in adapter.stream_turn(
                'Fresh start',
                session_id='sess-new-1',
                external_thread_id='prev-thr-7',
                thread_mode='new',
            )
        ]
        assert events_new[-1].type == 'done'
        assert srv.requests[1]['headers']['x-session-id'] == 'sess-new-1'

    # Exact /chat/completions endpoint and non-streaming JSON fallback.
    def _custom_json_handler(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        resp_body = json.dumps(
            {
                'conversation_id': 'conv-json-1',
                'choices': [{'message': {'role': 'assistant', 'content': 'Direct JSON reply'}, 'finish_reason': 'stop'}],
            }
        ).encode('utf-8')
        _send_bytes(handler, 200, 'application/json', resp_body)

    with _StreamingMockServer({('POST', '/custom/chat/completions'): _custom_json_handler}) as custom_srv:
        adapter = OpenAICompatibleAdapter(f'{custom_srv.base_url}/custom/chat/completions')
        events = [ev async for ev in adapter.stream_turn('Ping', session_id='sess-json')]
        assert [(e.type, e.text) for e in events] == [('delta', 'Direct JSON reply'), ('done', 'Direct JSON reply')]
        assert events[-1].external_thread_id == 'conv-json-1'
        sent = json.loads(custom_srv.requests[0]['body'].decode('utf-8'))
        assert 'model' not in sent


@pytest.mark.asyncio
async def test_remind_agent_adapter_discover_stream_thread_and_tts():
    secret = 'Bearer remind-contract-token-99'
    sample_mp3 = b'ID3\x03\x00\x00\x00\x00\x00\x0fFAKE-MP3-AUDIO-DATA'

    def _manifest_handler(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        if handler.headers.get('Authorization') != secret:
            _send_bytes(handler, 401, 'application/json', b'{"error":"denied"}')
            return
        payload = json.dumps(
            {
                'display_name': 'Atlas',
                'avatar_url': '/assets/atlas.png',
                'voice_id': 'am_michael',
                'capabilities': {
                    'streaming': True,
                    'native_tts': True,
                    'threads': True,
                    'approvals': True,
                },
            }
        ).encode('utf-8')
        _send_bytes(handler, 200, 'application/json', payload)

    def _turns_handler(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        if handler.headers.get('Authorization') != secret:
            _send_bytes(handler, 401, 'application/json', b'{"error":"denied"}')
            return
        req_json = json.loads(body.decode('utf-8'))
        returned_thread = req_json.get('external_thread_id') or 'remind-thr-created-1'
        chunks = [
            (0.0, b': heartbeat\n\n'),
            (0.0, b'event: status\ndata: {"text":"Checking calendar..."}\n\n'),
            (0.0, b'event: tool\ndata: {"name":"calendar_list","status":"running","text":"Listing events"}\n\n'),
            (0.0, b'event: tool\ndata: {"name":"calendar_list","status":"done"}\n\n'),
            (0.0, b'event: delta\ndata: {"text":"You have "}\n\n'),
            (0.0, b'data: {"type":"delta","text":"2 meetings today."}\n\n'),
            (0.0, b'event: future_unknown\ndata: {"ignored":true}\n\n'),
            (
                0.0,
                f'event: done\ndata: {json.dumps({"external_thread_id": returned_thread, "finish_reason": "stop", "metadata": {"tokens": 12}})}\n\n'.encode(
                    'utf-8'
                ),
            ),
        ]
        _send_sse(handler, chunks)

    def _tts_handler(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        if handler.headers.get('Authorization') != secret:
            _send_bytes(handler, 401, 'application/json', b'{"error":"denied"}')
            return
        req_json = json.loads(body.decode('utf-8'))
        if req_json.get('voice_id') == 'unsupported':
            _send_bytes(handler, 501, 'text/plain', b'not implemented')
            return
        _send_bytes(handler, 200, 'audio/mpeg; charset=binary', sample_mp3)

    with _StreamingMockServer(
        {
            ('GET', '/agent.json'): _manifest_handler,
            ('POST', '/turns'): _turns_handler,
            ('POST', '/tts/speak'): _tts_handler,
        }
    ) as srv:
        adapter = RemindAgentAdapter(srv.base_url, auth_headers={'Authorization': secret})

        meta = await adapter.discover()
        assert meta.source == 'manifest'
        assert meta.reachable is True
        assert meta.display_name == 'Atlas'
        assert meta.avatar_url == f'{srv.base_url}/assets/atlas.png'
        assert meta.voice_id == 'am_michael'
        assert meta.native_tts is True
        assert meta.threads is True
        assert meta.approvals is True
        assert meta.features == ['chat', 'streaming', 'native_tts', 'threads', 'approvals']

        # First turn with thread_mode='new' omits old thread id and receives newly created thread id.
        events = [
            ev
            async for ev in adapter.stream_turn(
                'What is on my schedule?',
                session_id='sess-r-1',
                external_thread_id='stale-thread-id',
                thread_mode='new',
                metadata={'source': 'watch'},
            )
        ]
        assert [e.type for e in events] == ['status', 'tool', 'tool', 'delta', 'delta', 'done']
        assert events[0].text == 'Checking calendar...'
        assert events[1].tool_name == 'calendar_list'
        assert events[1].tool_status == 'running'
        assert events[2].tool_status == 'done'
        assert events[3].text == 'You have '
        assert events[4].text == '2 meetings today.'
        assert events[5].text == 'You have 2 meetings today.'
        assert events[5].external_thread_id == 'remind-thr-created-1'
        assert events[5].finish_reason == 'stop'
        assert events[5].metadata == {'tokens': 12}

        turn_req = next(r for r in srv.requests if r['path'] == '/turns')
        turn_body = json.loads(turn_req['body'].decode('utf-8'))
        assert turn_body['prompt'] == 'What is on my schedule?'
        assert turn_body['session_id'] == 'sess-r-1'
        assert turn_body['thread_mode'] == 'new'
        assert 'external_thread_id' not in turn_body
        assert turn_body['metadata'] == {'source': 'watch'}

        # Follow-up turn in 'main' mode propagates stored external_thread_id.
        followup = [
            ev
            async for ev in adapter.stream_turn(
                'Move the second one',
                session_id='sess-r-1',
                external_thread_id='remind-thr-created-1',
                thread_mode='main',
            )
        ]
        assert followup[-1].external_thread_id == 'remind-thr-created-1'
        turn_reqs = [r for r in srv.requests if r['path'] == '/turns']
        assert json.loads(turn_reqs[1]['body'].decode('utf-8'))['external_thread_id'] == 'remind-thr-created-1'

        # Native TTS pass-through returns audio bytes and normalized content-type.
        audio = await adapter.speak('You have 2 meetings today.', voice_id='am_michael')
        assert isinstance(audio, ExternalAgentAudio)
        assert audio.audio == sample_mp3
        assert audio.content_type == 'audio/mpeg'

        tts_req = next(r for r in srv.requests if r['path'] == '/tts/speak')
        assert json.loads(tts_req['body'].decode('utf-8')) == {
            'text': 'You have 2 meetings today.',
            'voice_id': 'am_michael',
        }

        # 501 / empty text returns None so caller falls through cleanly.
        assert await adapter.speak('Fallback test', voice_id='unsupported') is None
        assert await adapter.speak('   ') is None


@pytest.mark.asyncio
async def test_timeouts_errors_cancellation_and_no_secret_or_url_leakage():
    secret = 'Bearer super-secret-never-leak-777'

    def _slow_stream(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        _send_sse(
            handler,
            [
                (0.0, b'event: delta\ndata: {"text":"partial"}\n\n'),
                (1.5, b'event: done\ndata: {}\n\n'),
            ],
        )

    def _leaky_error_stream(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        leaky = (
            f'Upstream failed at http://10.42.0.9:9001/internal/run with '
            f'Authorization: {secret} and token super-secret-never-leak-777'
        )
        _send_sse(
            handler,
            [(0.0, f'event: error\ndata: {json.dumps({"message": leaky})}\n\n'.encode('utf-8'))],
        )

    def _cancelled_error_stream(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        _send_sse(handler, [(0.0, b'event: error\ndata: {"code":"cancelled","message":"aborted"}\n\n')])

    def _http_502_leaky(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        _send_bytes(
            handler,
            502,
            'text/plain',
            f'bad gateway to http://internal.box:8080 using {secret}'.encode('utf-8'),
        )

    def _http_401(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        _send_bytes(handler, 401, 'application/json', b'{"error":"invalid token"}')

    def _bad_tts_json(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        _send_bytes(handler, 200, 'application/json', b'{"error":"not audio"}')

    def _slow_cancellable_stream(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        _send_sse(
            handler,
            [
                (0.0, b'data: {"choices":[{"delta":{"content":"first"},"finish_reason":null}]}\n\n'),
                (2.0, b'data: {"choices":[{"delta":{"content":"second"},"finish_reason":"stop"}]}\n\n'),
            ],
        )

    with _StreamingMockServer(
        {
            ('POST', '/turns'): _slow_stream,
            ('GET', '/agent.json'): _http_502_leaky,
            ('POST', '/tts/speak'): _bad_tts_json,
            ('POST', '/v1/chat/completions'): _slow_cancellable_stream,
        }
    ) as srv:
        # 1. Read timeout during streaming raises ExternalAgentTimeoutError with zero URL/secret leak.
        slow_adapter = RemindAgentAdapter(
            srv.base_url,
            auth_headers={'Authorization': secret},
            stream_timeout=0.2,
        )
        seen: list[ExternalAgentEvent] = []
        with pytest.raises(ExternalAgentTimeoutError) as exc_info:
            async for ev in slow_adapter.stream_turn('Hello'):
                seen.append(ev)
        assert [e.text for e in seen] == ['partial']
        msg = str(exc_info.value)
        assert '127.0.0.1' not in msg
        assert secret not in msg
        assert 'super-secret-never-leak-777' not in msg
        assert exc_info.value.retryable is True

        # 2. Discover fallback on 502 never leaks body/URL/secret; raise_on_error raises typed error.
        fallback = await slow_adapter.discover()
        assert fallback.source == 'fallback'
        assert fallback.reachable is False
        assert fallback.error and 'HTTP 502' in fallback.error
        assert 'internal.box' not in fallback.error
        assert secret not in fallback.error

        with pytest.raises(ExternalAgentUpstreamError) as disc_exc:
            await slow_adapter.discover(raise_on_error=True)
        assert disc_exc.value.status_code == 502
        assert disc_exc.value.retryable is True
        assert 'internal.box' not in str(disc_exc.value)
        assert secret not in str(disc_exc.value)

        # 3. Non-audio TTS payload rejected cleanly.
        with pytest.raises(ExternalAgentProtocolError):
            await slow_adapter.speak('hello')

        # 4. Mid-stream asyncio task cancellation closes cleanly and propagates CancelledError.
        openai_adapter = OpenAICompatibleAdapter(
            srv.base_url,
            auth_headers={'Authorization': secret},
            stream_timeout=5.0,
        )
        got_first = asyncio.Event()

        async def _consume() -> None:
            async for ev in openai_adapter.stream_turn('cancel me'):
                if ev.type == 'delta' and ev.text == 'first':
                    got_first.set()

        task = asyncio.create_task(_consume())
        await asyncio.wait_for(got_first.wait(), timeout=2.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert safe_error_for_chat(asyncio.CancelledError()) == 'External agent request was cancelled.'

    # 5. Leaky SSE error event is scrubbed of both URLs and auth secrets.
    with _StreamingMockServer({('POST', '/turns'): _leaky_error_stream}) as err_srv:
        adapter = RemindAgentAdapter(err_srv.base_url, auth_headers={'Authorization': secret})
        with pytest.raises(ExternalAgentUpstreamError) as err_exc:
            async for _ in adapter.stream_turn('trigger error'):
                pass
        safe_msg = str(err_exc.value)
        assert '10.42.0.9' not in safe_msg
        assert 'http://' not in safe_msg
        assert secret not in safe_msg
        assert 'super-secret-never-leak-777' not in safe_msg
        assert '[redacted' in safe_msg

    # 6. Explicit upstream cancellation event maps to ExternalAgentCancelledError.
    with _StreamingMockServer({('POST', '/turns'): _cancelled_error_stream}) as cancel_srv:
        adapter = RemindAgentAdapter(cancel_srv.base_url)
        with pytest.raises(ExternalAgentCancelledError):
            async for _ in adapter.stream_turn('cancel upstream'):
                pass

    # 7. HTTP 401 maps to ExternalAgentAuthError without leaking URL or credentials.
    with _StreamingMockServer({('POST', '/v1/chat/completions'): _http_401}) as auth_srv:
        adapter = OpenAICompatibleAdapter(auth_srv.base_url, auth_headers={'Authorization': secret})
        with pytest.raises(ExternalAgentAuthError) as auth_exc:
            async for _ in adapter.stream_turn('unauthorized'):
                pass
        assert auth_exc.value.status_code == 401
        assert auth_exc.value.retryable is False
        assert '127.0.0.1' not in str(auth_exc.value)
        assert secret not in str(auth_exc.value)

    # 8. Unreachable port maps to retryable connection error without leaking host/port.
    closed_port = _unused_local_port()
    dead_adapter = OpenAICompatibleAdapter(
        f'http://127.0.0.1:{closed_port}',
        auth_headers={'Authorization': secret},
        connect_timeout=1.0,
    )
    with pytest.raises(ExternalAgentUpstreamError) as conn_exc:
        async for _ in dead_adapter.stream_turn('ping'):
            pass
    assert conn_exc.value.code == 'connection'
    assert conn_exc.value.retryable is True
    assert str(closed_port) not in str(conn_exc.value)
    assert '127.0.0.1' not in str(conn_exc.value)
    assert secret not in str(conn_exc.value)


@pytest.mark.asyncio
async def test_edge_cases_json_fallback_rate_limit_malformed_sse_and_tts_errors():
    secret = 'Bearer edge-case-secret-555'

    def _openai_no_done_sentinel(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        _send_sse(
            handler,
            [(0.0, b'data: {"choices":[{"delta":{"content":"Clean EOF"},"finish_reason":"stop"}]}\n\n')],
        )

    def _openai_malformed_sse(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        _send_sse(handler, [(0.0, b'data: {not-valid-json\n\n')])

    def _openai_429(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        _send_bytes(handler, 429, 'application/json', b'{"error":"slow down"}')

    def _remind_json_turn(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        payload = json.dumps({'text': 'Sync JSON answer', 'external_thread_id': 'thr-sync-8'}).encode('utf-8')
        _send_bytes(handler, 200, 'application/json', payload)

    def _tts_cases(handler: BaseHTTPRequestHandler, body: bytes) -> None:
        req = json.loads(body.decode('utf-8'))
        voice = req.get('voice_id')
        if voice == 'missing':
            _send_bytes(handler, 404, 'text/plain', b'missing')
            return
        if voice == 'no-content':
            handler.send_response(204)
            handler.send_header('Content-Length', '0')
            handler.end_headers()
            return
        if voice == 'denied':
            _send_bytes(handler, 401, 'text/plain', b'denied')
            return
        if voice == 'slow':
            time.sleep(0.6)
            _send_bytes(handler, 200, 'audio/wav', b'RIFF....WAVE')
            return
        _send_bytes(handler, 200, 'audio/wav', b'RIFF....WAVE')

    with _StreamingMockServer(
        {
            ('POST', '/v1/chat/completions'): _openai_no_done_sentinel,
            ('POST', '/bad/chat/completions'): _openai_malformed_sse,
            ('POST', '/rate/chat/completions'): _openai_429,
            ('POST', '/turns'): _remind_json_turn,
            ('POST', '/tts/speak'): _tts_cases,
        }
    ) as srv:
        # OpenAI SSE clean EOF without [DONE] still yields done.
        eof_adapter = OpenAICompatibleAdapter(srv.base_url)
        events = [ev async for ev in eof_adapter.stream_turn('hi')]
        assert [(e.type, e.text) for e in events] == [('delta', 'Clean EOF'), ('done', 'Clean EOF')]
        assert events[-1].finish_reason == 'stop'

        # Malformed OpenAI SSE JSON raises ExternalAgentProtocolError.
        bad_adapter = OpenAICompatibleAdapter(f'{srv.base_url}/bad/chat/completions')
        with pytest.raises(ExternalAgentProtocolError):
            async for _ in bad_adapter.stream_turn('hi'):
                pass

        # HTTP 429 maps to retryable ExternalAgentUpstreamError.
        rate_adapter = OpenAICompatibleAdapter(f'{srv.base_url}/rate/chat/completions')
        with pytest.raises(ExternalAgentUpstreamError) as rate_exc:
            async for _ in rate_adapter.stream_turn('hi'):
                pass
        assert rate_exc.value.status_code == 429
        assert rate_exc.value.retryable is True

        # RemindAgent non-streaming JSON fallback and TTS edge cases.
        remind = RemindAgentAdapter(srv.base_url, auth_headers={'Authorization': secret}, tts_timeout=0.2)
        json_events = [ev async for ev in remind.stream_turn('status?')]
        assert [(e.type, e.text) for e in json_events] == [
            ('delta', 'Sync JSON answer'),
            ('done', 'Sync JSON answer'),
        ]
        assert json_events[-1].external_thread_id == 'thr-sync-8'

        wav = await remind.speak('hello', voice_id='default')
        assert wav is not None and wav.content_type == 'audio/wav' and wav.audio == b'RIFF....WAVE'
        assert await remind.speak('hello', voice_id='missing') is None
        assert await remind.speak('hello', voice_id='no-content') is None

        with pytest.raises(ExternalAgentAuthError) as tts_auth_exc:
            await remind.speak('hello', voice_id='denied')
        assert secret not in str(tts_auth_exc.value)
        assert '127.0.0.1' not in str(tts_auth_exc.value)

        with pytest.raises(ExternalAgentTimeoutError) as tts_to_exc:
            await remind.speak('hello', voice_id='slow')
        assert secret not in str(tts_to_exc.value)
        assert '127.0.0.1' not in str(tts_to_exc.value)


def test_factory_and_sanitizer(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('ENCRYPTION_SECRET', 'test_external_agents_encryption_secret_at_least_48_chars')
    now = datetime.now(timezone.utc)
    secret = 'X-API-Key: key-456'
    encrypted = encrypt_auth_header(secret, 'uid-factory-1')

    openai_record = ExternalAgentRecord(
        id='agent-1',
        name='Local LLM',
        adapter='openai',
        endpoint_url='http://127.0.0.1:11434',
        auth_header_encrypted=encrypted,
        model='llama3.2',
        created_at=now,
        updated_at=now,
    )
    openai_adapter = create_external_agent_adapter(openai_record, uid='uid-factory-1')
    assert isinstance(openai_adapter, OpenAICompatibleAdapter)
    assert openai_adapter.model == 'llama3.2'
    assert openai_adapter._merge_headers({}) == {'X-API-Key': 'key-456'}

    remind_record = ExternalAgentRecord(
        id='agent-2',
        name='Atlas',
        adapter='remind_agent',
        endpoint_url='http://127.0.0.1:9900',
        auth_header_encrypted=encrypted,
        created_at=now,
        updated_at=now,
    )
    remind_adapter = create_external_agent_adapter(remind_record, uid='uid-factory-1')
    assert isinstance(remind_adapter, RemindAgentAdapter)

    # Wrong user fails closed with ExternalAgentAuthError.
    with pytest.raises(ExternalAgentAuthError):
        create_external_agent_adapter(remind_record, uid='uid-wrong-user')

    cleaned = sanitize_error_message(
        'Failed calling https://internal.example.local:8443/turns with Bearer tok_abc123',
        secrets=('Bearer tok_abc123',),
        urls=('https://internal.example.local:8443',),
    )
    assert 'internal.example.local' not in cleaned
    assert 'tok_abc123' not in cleaned
    assert 'https://' not in cleaned
