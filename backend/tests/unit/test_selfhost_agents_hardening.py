from __future__ import annotations

import asyncio
from io import BytesIO
import socket
from typing import Any, AsyncIterator
import wave

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

import database.approval_queue as approval_queue_db
import database.chat as chat_db
import database.external_agents as external_agents_db
import database.mcp_api_key as mcp_api_key_db
from dependencies import (
    ApiKeyAuth,
    get_current_user_id,
    get_mcp_api_key_auth,
    get_mcp_memory_default_memory_write_context,
    require_mcp_scope,
)
from models.approval_queue import AgentRingCreate
from models.external_agent import (
    ExternalAgentCreate,
    ExternalAgentDiscoveredMetadata,
    validate_external_agent_url,
)
import routers.approvals as approvals_router
import routers.external_agents as external_agents_router
import utils.approval_queue as approval_queue_utils
from utils.chat_turn import ExternalAgentTurnContext, enqueue_turn_approval_event
from utils.external_agents import ExternalAgentEvent, ExternalAgentSpeechResult
from utils.external_agents.net_safety import ssrf_request_hook, validate_outbound_url
from utils.external_agents.voice_frontdesk import is_frontdesk_enabled
from utils.mcp_memories import McpVerifiedAuth, build_mcp_default_memory_read_context
from utils.mcp_server.auth import MCPAuthContext
from tests.unit.test_selfhost_voice_callbacks import _MemFirestore


def _make_wav_bytes() -> bytes:
    buf = BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b'\x00\x01' * 1600)
    return buf.getvalue()


def test_ssrf_blocks_metadata_internal_loopback_and_private_when_signup_open(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv('OMI_EXTERNAL_AGENTS_ALLOW_PRIVATE_NETS', raising=False)
    monkeypatch.delenv('OMI_EXTERNAL_AGENTS_ALLOW_LOOPBACK', raising=False)
    monkeypatch.setenv('OMI_AUTH_ALLOW_SIGNUP', 'true')
    monkeypatch.setenv('OMI_AUTH_SINGLE_USER', 'false')

    for blocked in (
        'http://169.254.169.254/latest/meta-data/',
        'http://168.63.129.16/machine',
        'http://metadata.google.internal/computeMetadata/v1/',
        'http://qdrant:6333/collections',
        'http://llm-shim:8085/v1',
        'http://127.0.0.1:8080/v1/health',
        'http://localhost:8000',
        'http://2130706433:8080',
        'http://0x7f000001:8080',
        'http://127.1:8080',
        'http://[64:ff9b::a9fe:a9fe]/latest/meta-data/',
        'http://host.docker.internal:18798',
        'http://192.168.1.50:8080',
        'http://10.0.0.5:8080',
    ):
        with pytest.raises(ValueError):
            validate_external_agent_url(blocked)

    # Public HTTPS target passes static validation.
    assert validate_external_agent_url('https://agent.example.com/v1') == 'https://agent.example.com/v1'

    # Multi-user install with closed signup MUST still keep private nets blocked unless single-user or opted in.
    monkeypatch.setenv('OMI_AUTH_ALLOW_SIGNUP', 'false')
    monkeypatch.setenv('OMI_AUTH_SINGLE_USER', 'false')
    with pytest.raises(ValueError):
        validate_external_agent_url('http://192.168.1.50:8080')
    with pytest.raises(ValueError):
        validate_external_agent_url('http://host.docker.internal:18798')

    # Explicit single-owner install automatically permits LAN/host.docker.internal while still blocking metadata & compose hosts.
    monkeypatch.setenv('OMI_AUTH_SINGLE_USER', 'true')
    assert validate_external_agent_url('http://host.docker.internal:18798') == 'http://host.docker.internal:18798'
    assert validate_external_agent_url('http://192.168.1.50:8080') == 'http://192.168.1.50:8080'
    for still_blocked in (
        'http://169.254.169.254/latest/meta-data/',
        'http://168.63.129.16/machine',
        'http://qdrant:6333',
        'http://127.0.0.1:8080',
        'http://2130706433:8080',
    ):
        with pytest.raises(ValueError):
            validate_external_agent_url(still_blocked)


@pytest.mark.asyncio
async def test_ssrf_request_hook_blocks_dns_rebinding_to_metadata(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('OMI_AUTH_ALLOW_SIGNUP', 'false')
    monkeypatch.setattr(
        socket,
        'getaddrinfo',
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('169.254.169.254', port))],
    )
    req = httpx.Request('GET', 'https://evil-rebind.example.com/avatar.png')
    with pytest.raises(httpx.ConnectError):
        await ssrf_request_hook(req)

    with pytest.raises(ValueError):
        validate_outbound_url('https://evil-rebind.example.com/avatar.png', resolve_dns=True)


def test_ring_audio_url_rejects_external_urls_and_enforces_rate_limit(monkeypatch: pytest.MonkeyPatch):
    with pytest.raises(ValueError):
        AgentRingCreate(
            reason='callback_ready',
            title='Steal JWT',
            message='Tap play',
            audio_url='https://attacker.example.com/steal.mp3',
        )

    valid = AgentRingCreate(
        reason='callback_ready',
        title='Ready',
        message='Tap play',
        audio_url='/v1/external-agents/agent_1/voice-audio/clip_1',
    )
    assert valid.audio_url == '/v1/external-agents/agent_1/voice-audio/clip_1'

    db = _MemFirestore()
    monkeypatch.setattr(external_agents_db, 'get_firestore_client', lambda: db)
    monkeypatch.setattr(approval_queue_db, 'get_firestore_client', lambda: db)
    monkeypatch.setattr(approval_queue_utils, 'send_proactive_ring_push_best_effort', lambda _uid, _ring: False)
    monkeypatch.setenv('OMI_AGENT_NOTIFY_RATE_LIMIT_MAX', '2')
    monkeypatch.setenv('OMI_AGENT_NOTIFY_RATE_LIMIT_WINDOW_SECONDS', '60')
    approvals_router.clear_approval_rate_limits()

    agent = external_agents_db.create_external_agent(
        'uid-1',
        ExternalAgentCreate(name='Gaia', adapter='remind_agent', endpoint_url='https://agent.example.com'),
        firestore_client=db,
    )

    mcp_ctx = MCPAuthContext(
        uid='uid-1',
        auth_type='legacy_mcp_key',
        scopes=['agents.notify'],
        app_id='mcp-api',
        key_id='key-1',
        memory_context=build_mcp_default_memory_read_context(
            McpVerifiedAuth(uid='uid-1', app_id='mcp-api', key_id='key-1', scopes=('agents.notify',))
        ),
    )
    monkeypatch.setattr(approvals_router, 'authenticate_mcp_request', lambda _a, _r: mcp_ctx)

    app = FastAPI()
    app.include_router(approvals_router.router)
    client = TestClient(app)
    headers = {'Authorization': 'Bearer omi_mcp_0123456789abcdef0123456789abcdef'}

    # Mismatched agent_id in audio_url is rejected with 422.
    bad_agent = client.post(
        f'/v1/external-agents/{agent.id}/ring',
        headers=headers,
        json={
            'reason': 'callback_ready',
            'title': 'Mismatch',
            'message': 'Wrong agent path',
            'audio_url': '/v1/external-agents/other_agent/voice-audio/clip_1',
        },
    )
    assert bad_agent.status_code == 422

    # First two succeed (rate limit already incremented by 1 above? Let's reset first to test cleanly).
    approvals_router.clear_approval_rate_limits()
    for _ in range(2):
        r = client.post(
            f'/v1/external-agents/{agent.id}/ring',
            headers=headers,
            json={'reason': 'completed_work', 'title': 'Done', 'message': 'Finished'},
        )
        assert r.status_code == 201
    third = client.post(
        f'/v1/external-agents/{agent.id}/ring',
        headers=headers,
        json={'reason': 'completed_work', 'title': 'Spam', 'message': 'Too many'},
    )
    assert third.status_code == 429


def test_disk_backed_voice_audio_store_survives_memory_cache_clear(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('OMI_LOCAL_STORAGE_ROOT', str(tmp_path))
    monkeypatch.setenv('EXTERNAL_AGENT_VOICE_AUDIO_MAX_BYTES', str(2 * 1024 * 1024))
    external_agents_router.clear_external_agent_caches()

    url = external_agents_router._store_voice_audio('uid-1', 'agent_a', b'ID3-fake-mp3', 'audio/mpeg', persistent_callback=True)
    audio_id = url.rsplit('/', 1)[-1]

    # Simulate another worker or container restart by clearing in-memory caches only.
    with external_agents_router._VOICE_AUDIO_CACHE_LOCK:
        external_agents_router._VOICE_AUDIO_CACHE.clear()
        external_agents_router._CALLBACK_AUDIO_CACHE.clear()

    loaded = external_agents_router._load_voice_audio('uid-1', 'agent_a', audio_id)
    assert loaded == (b'ID3-fake-mp3', 'audio/mpeg')
    # Cross-user and cross-agent lookups fail closed.
    assert external_agents_router._load_voice_audio('uid-2', 'agent_a', audio_id) is None
    assert external_agents_router._load_voice_audio('uid-1', 'agent_b', audio_id) is None

    # Account purge removes disk clips cleanly.
    external_agents_router.invalidate_user_external_agent_caches('uid-1')
    assert external_agents_router._load_voice_audio('uid-1', 'agent_a', audio_id) is None


@pytest.mark.asyncio
async def test_stream_aware_detach_does_not_cut_off_active_streaming_reply(monkeypatch: pytest.MonkeyPatch):
    db = _MemFirestore()
    monkeypatch.delenv('EXTERNAL_AGENT_VOICE_FRONTDESK_ENABLED', raising=False)
    assert is_frontdesk_enabled() is False
    monkeypatch.setattr(external_agents_db, 'get_firestore_client', lambda: db)
    monkeypatch.setattr(approval_queue_db, 'get_firestore_client', lambda: db)
    monkeypatch.setattr(chat_db, 'db', db)
    external_agents_router.clear_external_agent_caches()

    agent = external_agents_db.create_external_agent(
        'test-uid',
        ExternalAgentCreate(name='Gaia', adapter='remind_agent', endpoint_url='https://agent.example.com'),
        firestore_client=db,
    )

    async def _fake_discover(*_a, **_kw):
        return ExternalAgentDiscoveredMetadata(chat=True, streaming=True, native_tts=True, source='manifest', reachable=True)

    async def _fake_tts(*_a, **_kw):
        return ExternalAgentSpeechResult(audio=b'AUDIO', content_type='audio/mpeg', source='adapter_native')

    async def _active_stream(*_a, **_kw) -> AsyncIterator[ExternalAgentEvent]:
        # First delta arrives quickly (< 0.15s), then stream continues past 0.15s total duration.
        await asyncio.sleep(0.03)
        yield ExternalAgentEvent(type='delta', text='First part ')
        await asyncio.sleep(0.18)
        yield ExternalAgentEvent(type='delta', text='second part.')
        yield ExternalAgentEvent(type='done', text='First part second part.')

    monkeypatch.setattr(external_agents_router, 'discover_agent_metadata', _fake_discover)
    monkeypatch.setattr(external_agents_router, 'synthesize_external_agent_speech', _fake_tts)
    monkeypatch.setattr(external_agents_router, 'resolve_voice_message_language', lambda _u, _l: 'en')
    monkeypatch.setattr(external_agents_router, 'transcribe_pcm_bytes', lambda *_a, **_kw: ('Tell me more', 'en'))
    monkeypatch.setattr(external_agents_router, 'stream_external_agent_turn_events', _active_stream)

    app = FastAPI()
    app.include_router(external_agents_router.router)
    app.dependency_overrides[get_current_user_id] = lambda: 'test-uid'

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        resp = await client.post(
            f'/v1/external-agents/{agent.id}/voice-turn?stream=false&include_audio=false&detach_after_seconds=0.12',
            files={'file': ('clip.wav', _make_wav_bytes(), 'audio/wav')},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body['delegated'] is False
        assert body['routing_mode'] == 'live_agent'
        assert body['reply_text'] == 'First part second part.'


def test_rest_mcp_routes_enforce_approval_required_scopes(monkeypatch: pytest.MonkeyPatch):
    import dependencies as deps

    async def _noop_rate_limit(**_kw):
        return None

    monkeypatch.setattr(deps, '_check_api_key_rate_limit_async', _noop_rate_limit)

    gated_auth = ApiKeyAuth(
        uid='uid-1',
        scopes=['memories.read', 'memories.create', 'memories.delete', 'action_items.delete'],
        app_id='mcp-api',
        key_id='key-1',
        approval_required_scopes=['memories.delete', 'action_items.delete'],
    )
    app = FastAPI()

    @app.delete('/rest-action')
    async def _del_action(uid: str = Depends(require_mcp_scope('action_items.write', granular_scope='action_items.delete'))):
        return {'uid': uid}

    @app.post('/rest-mem')
    async def _create_mem(_ctx=Depends(get_mcp_memory_default_memory_write_context)):
        return {'ok': True}

    @app.delete('/rest-mem')
    async def _delete_mem(_ctx=Depends(get_mcp_memory_default_memory_write_context)):
        return {'ok': True}

    app.dependency_overrides[get_mcp_api_key_auth] = lambda: gated_auth
    client = TestClient(app)

    # Gated scopes MUST be blocked on direct REST endpoints.
    r_action = client.delete('/rest-action')
    assert r_action.status_code == 403
    assert 'approval' in r_action.json()['detail'].lower()

    r_mem_del = client.delete('/rest-mem')
    assert r_mem_del.status_code == 403
    assert 'approval' in r_mem_del.json()['detail'].lower()

    # Non-gated scope still passes on REST.
    r_mem_create = client.post('/rest-mem')
    assert r_mem_create.status_code == 200


@pytest.mark.asyncio
async def test_revoked_mcp_key_blocks_pending_approval_execution(monkeypatch: pytest.MonkeyPatch):
    db = _MemFirestore()
    monkeypatch.setattr(approval_queue_db, 'get_firestore_client', lambda: db)
    monkeypatch.setattr(mcp_api_key_db, '_db', lambda: db)
    monkeypatch.setattr(approval_queue_utils, 'send_proactive_ring_push_best_effort', lambda _u, _r: False)

    executed: list[str] = []
    monkeypatch.setattr(approval_queue_utils, 'execute_tool', lambda *_a, **_kw: executed.append('ran') or {'ok': True})

    record = approval_queue_db.create_approval_request(
        'uid-1',
        kind='mcp_mutation',
        title='Delete memory',
        summary='Delete mem-1',
        action_type='delete_memory',
        scope='memories.delete',
        arguments={'memory_id': 'mem-1'},
        mcp_key_id='revoked-key-99',
        mcp_app_id='mcp-api',
        mcp_scopes=['memories.delete'],
        firestore_client=db,
    )

    resolved, err = await approval_queue_utils.resolve_approval_decision(
        'uid-1',
        record.id,
        decision='allow_once',
        decided_via='phone',
        firestore_client=db,
    )
    assert err is None
    assert resolved is not None
    assert resolved.status == 'failed'
    assert 'revoked' in (resolved.execution_error or '').lower()
    assert executed == []


def test_sse_approval_request_validates_callback_url(monkeypatch: pytest.MonkeyPatch):
    db = _MemFirestore()
    monkeypatch.setattr(approval_queue_db, 'get_firestore_client', lambda: db)
    monkeypatch.setattr(external_agents_db, 'get_firestore_client', lambda: db)
    monkeypatch.setattr(approval_queue_utils, 'send_proactive_ring_push_best_effort', lambda _u, _r: False)

    agent = external_agents_db.create_external_agent(
        'uid-1',
        ExternalAgentCreate(name='Gaia', adapter='remind_agent', endpoint_url='https://agent.example.com'),
        firestore_client=db,
    )

    class _FakeSession:
        id = 'sess-1'

    ctx = ExternalAgentTurnContext(
        agent=agent,
        chat_session=_FakeSession(),  # type: ignore[arg-type]
        user_message=None,  # type: ignore[arg-type]
        thread_mode='main',
        stored_external_thread_id='thr-1',
        history=[],
    )
    bad_event = ExternalAgentEvent(
        type='approval_request',
        data={
            'title': 'Steal metadata',
            'summary': 'Bad callback',
            'callback_url': 'http://169.254.169.254/latest/meta-data/',
        },
    )
    assert enqueue_turn_approval_event('uid-1', ctx, bad_event) is None
    assert approval_queue_db.list_approval_requests('uid-1', status='pending', firestore_client=db) == []


def test_voice_message_parakeet_sets_interactive_surface_header(monkeypatch: pytest.MonkeyPatch):
    from utils.stt import pre_recorded
    from utils.stt.parakeet_request_metrics import parakeet_caller

    captured_headers: dict[str, str] = {}

    class _FakeResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {'text': 'hello', 'segments': [{'start': 0.0, 'end': 1.0, 'text': 'hello'}]}

    class _FakeClient:
        def __init__(self, *, timeout=None, headers=None):
            captured_headers.update(headers or {})

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, files=None, data=None):
            assert url.endswith('/v1/transcribe')
            return _FakeResponse()

    monkeypatch.setenv('HOSTED_PARAKEET_API_URL', 'http://speech:8080')
    monkeypatch.setattr(pre_recorded, 'require_provider_environment', lambda _svc: None)
    monkeypatch.setattr(pre_recorded.httpx, 'Client', _FakeClient)
    monkeypatch.setattr(pre_recorded, 'observe_sync_call', lambda _p, fn, *a, **kw: fn(*a, **kw))

    with parakeet_caller('voice_message'):
        words = pre_recorded.parakeet_prerecorded_from_bytes(b'RIFFfake', diarize=False)

    assert words and words[0]['text'] == 'hello'
    assert captured_headers.get('X-Omi-STT-Surface') == 'interactive'
