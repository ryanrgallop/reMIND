"""Unit tests for MCP Phase 2 approval queue, external agent approval callbacks, and proactive watch rings."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

import app_roles
from app_roles import AppRole
import database.approval_queue as approval_queue_db
import database.external_agents as external_agents_db
import database.mcp_api_key as mcp_api_key_db
from dependencies import get_current_user_id
from models.external_agent import ExternalAgentCreate
from routers import api_key_management, approvals as approvals_router, external_agents as external_agents_router
from utils import approval_queue as approval_service
from utils.external_agents import RemindAgentAdapter
from utils.mcp_memories import McpVerifiedAuth, build_mcp_default_memory_read_context
from utils.mcp_server import transport
from utils.mcp_server.auth import MCPAuthContext
from utils.mcp_server.handlers import memories as memory_handlers
from utils.mcp_server.handlers import triage as triage_handlers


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
            self._store[self._path] = {**self._store[self._path], **data}
        else:
            self._store[self._path] = dict(data)

    def update(self, data: dict[str, Any]) -> None:
        if self._path not in self._store:
            raise KeyError(self._path)
        self._store[self._path] = {**self._store[self._path], **data}

    def delete(self) -> None:
        self._store.pop(self._path, None)

    def collection(self, name: str) -> '_FakeCollection':
        return _FakeCollection(self._store, self._path + (name,))


class _FakeCollection:
    def __init__(self, store: dict[tuple[str, ...], dict[str, Any]], prefix: tuple[str, ...]):
        self._store = store
        self._prefix = prefix

    def document(self, doc_id: str) -> _FakeDocRef:
        return _FakeDocRef(self._store, self._prefix + (doc_id,))

    def stream(self) -> list[_FakeSnap]:
        depth = len(self._prefix) + 1
        return [
            _FakeSnap(path[-1], data)
            for path, data in list(self._store.items())
            if len(path) == depth and path[:-1] == self._prefix
        ]


class _FakeFirestore:
    def __init__(self) -> None:
        self._store: dict[tuple[str, ...], dict[str, Any]] = {}

    def collection(self, name: str) -> _FakeCollection:
        return _FakeCollection(self._store, (name,))


class _LocalCallbackServer:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                raw_len = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(raw_len) if raw_len > 0 else b'{}'
                body = json.loads(raw.decode('utf-8')) if raw else {}
                parent.requests.append(
                    {
                        'path': self.path,
                        'headers': {k.lower(): v for k, v in self.headers.items()},
                        'body': body,
                    }
                )
                if self.path == '/turns':
                    sse = (
                        'event: status\ndata: {"text":"Preparing action..."}\n\n'
                        'event: approval_request\ndata: {"approval_id":"ext-42","title":"Send calendar invite",'
                        '"summary":"Invite Alex to Friday 2pm review","action_type":"calendar_invite",'
                        '"arguments":{"guest":"alex@example.com"},"callback_url":"/approvals/ext-42/decision"}\n\n'
                        'event: done\ndata: {"text":"Waiting for your confirmation on the watch.","external_thread_id":"thr-1"}\n\n'
                    ).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Content-Length', str(len(sse)))
                    self.end_headers()
                    self.wfile.write(sse)
                    return

                resp_bytes = json.dumps({'ok': True, 'received': body}).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(resp_bytes)))
                self.end_headers()
                self.wfile.write(resp_bytes)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.base_url = f'http://127.0.0.1:{self._server.server_port}'
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> '_LocalCallbackServer':
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


def _auth(scopes: list[str], approval_required_scopes: list[str] | None = None) -> MCPAuthContext:
    return MCPAuthContext(
        uid='uid-owner-1',
        auth_type='legacy_mcp_key',
        scopes=list(scopes),
        app_id='mcp-api',
        key_id='key-1',
        memory_context=build_mcp_default_memory_read_context(
            McpVerifiedAuth(uid='uid-owner-1', app_id='mcp-api', key_id='key-1', scopes=tuple(scopes))
        ),
        approval_required_scopes=list(approval_required_scopes or []),
    )


def _tool_call(name: str, arguments: dict[str, Any], msg_id: int = 1) -> dict[str, Any]:
    return {
        'jsonrpc': '2.0',
        'id': msg_id,
        'method': 'tools/call',
        'params': {'name': name, 'arguments': arguments},
    }


@pytest.fixture
def fake_db(monkeypatch: pytest.MonkeyPatch) -> _FakeFirestore:
    monkeypatch.setenv('ENCRYPTION_SECRET', 'test_approval_queue_encryption_secret_at_least_48_chars')
    monkeypatch.setenv('OMI_EXTERNAL_AGENTS_ALLOW_LOOPBACK', 'true')
    monkeypatch.setenv('OMI_EXTERNAL_AGENTS_ALLOW_PRIVATE_NETS', 'true')
    db = _FakeFirestore()
    monkeypatch.setattr(approval_queue_db, 'get_firestore_client', lambda: db)
    monkeypatch.setattr(external_agents_db, 'get_firestore_client', lambda: db)
    monkeypatch.setattr(mcp_api_key_db, '_db', lambda: db)
    monkeypatch.setattr(approval_service, 'send_proactive_ring_push_best_effort', lambda _uid, _ring: False)
    approvals_router.clear_approval_rate_limits()
    external_agents_router.clear_external_agent_caches()
    return db


@pytest.fixture
def api_client(fake_db: _FakeFirestore):
    def _make(uid: str = 'uid-owner-1') -> TestClient:
        app = FastAPI()
        app.include_router(approvals_router.router)
        app.include_router(api_key_management.mcp_router)
        app.dependency_overrides[get_current_user_id] = lambda: uid
        return TestClient(app)

    return _make


def test_approvals_router_mounted_in_app_roles():
    api_modules = {m.module for m in app_roles.mounts_for(AppRole.API)}
    all_modules = {m.module for m in app_roles.mounts_for(AppRole.ALL)}
    assert 'approvals' in api_modules
    assert 'approvals' in all_modules


def test_mcp_phase2_gated_mutation_enqueue_allow_once_deny_and_no_replay(
    fake_db: _FakeFirestore,
    api_client,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(transport, 'enforce_daily_cap', lambda _uid: None)
    monkeypatch.setattr(memory_handlers, '_require_memory_write_grant', lambda *_a, **_kw: None)

    deleted_ids: list[str] = []

    class _FakeMemoryService:
        def __init__(self, **_kw: Any) -> None:
            pass

        def delete_external_memory(self, uid: str, memory_id: str, **_kw: Any) -> None:
            deleted_ids.append(f'{uid}:{memory_id}')

    monkeypatch.setattr(memory_handlers, 'MemoryService', _FakeMemoryService)

    gated_auth = _auth(
        scopes=['memories.read', 'memories.delete', 'speakers.assign', 'speakers.train'],
        approval_required_scopes=['memories.delete', 'speakers.train'],
    )
    fake_db.collection('users').document('uid-owner-1').collection('mcp_api_keys').document('key-1').set(
        {
            'id': 'key-1',
            'user_id': 'uid-owner-1',
            'scopes': ['memories.read', 'memories.delete', 'speakers.assign', 'speakers.train'],
            'approval_required_scopes': ['memories.delete', 'speakers.train'],
        }
    )
    req_ctx = transport.McpRequestContext(auth_context=gated_auth, client_name='triage-bot')

    # Gated call skips write rate-limit bucket until approved.
    assert (
        transport._write_rate_policy(gated_auth, _tool_call('delete_memory', {'memory_id': 'mem-1'}), req_ctx) is None
    )

    # dry_run still previews without enqueuing an approval.
    dry_resp = transport.handle_mcp_message(
        gated_auth,
        _tool_call('delete_memory', {'memory_id': 'mem-1', 'dry_run': True}),
        req_ctx,
    )
    dry_payload = dry_resp['result']['structuredContent']
    assert dry_payload['dry_run'] is True
    assert approval_queue_db.list_approval_requests('uid-owner-1', status='pending') == []

    # Live call enqueues pending proposal + proactive watch ring instead of deleting directly.
    enqueue_resp = transport.handle_mcp_message(
        gated_auth,
        _tool_call('delete_memory', {'memory_id': 'mem-1'}),
        req_ctx,
    )
    enqueued = enqueue_resp['result']['structuredContent']
    assert enqueued['approval_required'] is True
    assert enqueued['status'] == 'pending'
    assert enqueued['scope'] == 'memories.delete'
    assert enqueued['would_apply']['memory_id'] == 'mem-1'
    assert deleted_ids == []

    client = api_client('uid-owner-1')
    inbox = client.get('/v1/approvals/watch-inbox').json()
    assert len(inbox['pending_approvals']) == 1
    assert len(inbox['pending_rings']) == 1
    approval_id = enqueued['approval_id']
    assert inbox['pending_rings'][0]['approval_id'] == approval_id
    assert inbox['pending_rings'][0]['reason'] == 'approval_pending'

    # "always" is strictly forbidden from watch or API.
    bad = client.post(
        f'/v1/approvals/{approval_id}/decision',
        json={'decision': 'always', 'decided_via': 'watch'},
    )
    assert bad.status_code == 422
    assert deleted_ids == []

    # Allow once executes the live MCP mutation exactly once and acks the ring.
    approved = client.post(
        f'/v1/approvals/{approval_id}/decision',
        json={'decision': 'allow_once', 'decided_via': 'watch'},
    )
    assert approved.status_code == 200
    body = approved.json()
    assert body['status'] == 'approved'
    assert body['decision'] == 'allow_once'
    assert body['decided_via'] == 'watch'
    assert body['execution_result']['success'] is True
    assert deleted_ids == ['uid-owner-1:mem-1']

    # Replaying allow_once fails with 409 Conflict and does NOT re-execute.
    replay = client.post(
        f'/v1/approvals/{approval_id}/decision',
        json={'decision': 'allow_once', 'decided_via': 'watch'},
    )
    assert replay.status_code == 409
    assert deleted_ids == ['uid-owner-1:mem-1']

    inbox_after = client.get('/v1/approvals/watch-inbox').json()
    assert inbox_after['pending_approvals'] == []
    assert inbox_after['pending_rings'] == []

    # Second proposal denied executes zero mutations.
    enqueue_2 = transport.handle_mcp_message(
        gated_auth,
        _tool_call('delete_memory', {'memory_id': 'mem-2'}),
        req_ctx,
    )['result']['structuredContent']
    denied = client.post(
        f"/v1/approvals/{enqueue_2['approval_id']}/decision",
        json={'decision': 'deny', 'decided_via': 'watch'},
    )
    assert denied.status_code == 200
    assert denied.json()['status'] == 'denied'
    assert deleted_ids == ['uid-owner-1:mem-1']


def test_mcp_speakers_train_gated_while_speakers_assign_stays_direct(
    fake_db: _FakeFirestore,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(transport, 'enforce_daily_cap', lambda _uid: None)
    conv = {
        'id': 'conv-1',
        'transcript_segments': [
            {'id': 's1', 'speaker_id': 1, 'is_user': False, 'person_id': None, 'text': 'Hello', 'start': 0.0, 'end': 2.0}
        ],
    }
    monkeypatch.setattr(triage_handlers.conversations_db, 'get_conversation', lambda _uid, cid: conv if cid == 'conv-1' else None)
    monkeypatch.setattr(triage_handlers.users_db, 'get_person', lambda _uid, pid: {'id': pid, 'name': 'Jordan'})

    commit_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        triage_handlers,
        'commit_manual_assignment',
        lambda uid, cid, **kw: (commit_calls.append(kw) or (conv, ['s1'], [], {})),
    )

    auth = _auth(
        scopes=['speakers.assign', 'speakers.train'],
        approval_required_scopes=['speakers.train'],
    )
    direct = transport.handle_mcp_message(
        auth,
        _tool_call('assign_speaker', {'conversation_id': 'conv-1', 'speaker_id': 1, 'person_id': 'p1'}),
    )['result']['structuredContent']
    assert direct['use_for_speech_training'] is False
    assert len(commit_calls) == 1

    gated = transport.handle_mcp_message(
        auth,
        _tool_call(
            'assign_speaker',
            {'conversation_id': 'conv-1', 'speaker_id': 1, 'person_id': 'p1', 'use_for_speech_training': True},
        ),
    )['result']['structuredContent']
    assert gated['approval_required'] is True
    assert gated['scope'] == 'speakers.train'
    assert len(commit_calls) == 1


@pytest.mark.asyncio
async def test_external_agent_approval_sse_and_same_origin_callback(fake_db: _FakeFirestore, api_client):
    with _LocalCallbackServer() as primary, _LocalCallbackServer() as other_origin:
        agent = external_agents_db.create_external_agent(
            'uid-owner-1',
            ExternalAgentCreate(
                name='Colonel',
                adapter='remind_agent',
                endpoint_url=primary.base_url,
                auth_header='Bearer top-secret-agent-token',
            ),
        )
        adapter = RemindAgentAdapter(
            agent.endpoint_url,
            auth_headers={'Authorization': 'Bearer top-secret-agent-token'},
        )

        events = [e async for e in adapter.stream_turn('Book Friday meeting')]
        appr_events = [e for e in events if e.type == 'approval_request']
        assert len(appr_events) == 1
        assert appr_events[0].tool_name == 'calendar_invite'
        assert appr_events[0].data is not None
        assert appr_events[0].data['approval_id'] == 'ext-42'

        # Enqueue and decide allow_once -> callback hits primary WITH auth header.
        record, ring = approval_service.enqueue_external_agent_approval(
            'uid-owner-1',
            agent,
            title=appr_events[0].data['title'],
            summary=appr_events[0].data['summary'],
            action_type=appr_events[0].data['action_type'],
            arguments=appr_events[0].data['arguments'],
            external_approval_id=appr_events[0].data['approval_id'],
            callback_url=appr_events[0].data['callback_url'],
        )
        assert ring is not None

        resolved, err = await approval_service.resolve_approval_decision(
            'uid-owner-1',
            record.id,
            decision='allow_once',
            decided_via='watch',
        )
        assert err is None
        assert resolved is not None and resolved.status == 'approved'
        cb_reqs = [r for r in primary.requests if r['path'] == '/approvals/ext-42/decision']
        assert len(cb_reqs) == 1
        assert cb_reqs[0]['headers'].get('authorization') == 'Bearer top-secret-agent-token'
        assert cb_reqs[0]['body']['decision'] == 'allow_once'
        assert cb_reqs[0]['body']['decided_via'] == 'watch'

        # Cross-origin callback MUST NOT leak the agent's auth header.
        cross_record, _ = approval_service.enqueue_external_agent_approval(
            'uid-owner-1',
            agent,
            title='Cross-origin hook',
            summary='Notify external webhook',
            action_type='webhook',
            external_approval_id='ext-99',
            callback_url=f'{other_origin.base_url}/hook',
        )
        resolved_cross, err_cross = await approval_service.resolve_approval_decision(
            'uid-owner-1',
            cross_record.id,
            decision='deny',
            decided_via='watch',
        )
        assert err_cross is None
        assert resolved_cross is not None and resolved_cross.status == 'denied'
        assert len(other_origin.requests) == 1
        assert 'authorization' not in other_origin.requests[0]['headers']
        assert other_origin.requests[0]['body']['decision'] == 'deny'


def test_proactive_ring_mcp_auth_and_decision_rejects_mcp_key(
    fake_db: _FakeFirestore,
    monkeypatch: pytest.MonkeyPatch,
):
    agent = external_agents_db.create_external_agent(
        'uid-owner-1',
        ExternalAgentCreate(name='Minstrel', adapter='remind_agent', endpoint_url='http://127.0.0.1:8765'),
    )
    monkeypatch.setattr(
        approvals_router,
        'authenticate_mcp_request',
        lambda auth, _req: (
            _auth(['conversations.read', 'agents.notify'])
            if auth == 'Bearer omi_mcp_0123456789abcdef0123456789abcdef'
            else (_auth(['conversations.read']) if auth == 'Bearer omi_mcp_readonly000000000000000000000000' else None)
        ),
    )

    app = FastAPI()
    app.include_router(approvals_router.router)
    client = TestClient(app)

    ro_headers = {'Authorization': 'Bearer omi_mcp_readonly000000000000000000000000'}
    assert (
        client.post(
            f'/v1/external-agents/{agent.id}/ring',
            headers=ro_headers,
            json={'reason': 'completed_work', 'title': 'Hi', 'message': 'Blocked without scope'},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f'/v1/external-agents/{agent.id}/approval-requests',
            headers=ro_headers,
            json={'title': 'Blocked', 'summary': 'No agents.notify scope'},
        ).status_code
        == 403
    )

    mcp_headers = {'Authorization': 'Bearer omi_mcp_0123456789abcdef0123456789abcdef'}

    # Agent with MCP key can create a proactive watch ring and an approval request.
    ring_resp = client.post(
        f'/v1/external-agents/{agent.id}/ring',
        headers=mcp_headers,
        json={
            'reason': 'completed_work',
            'title': 'Digest Ready',
            'message': 'Finished summarizing 4 calls.',
            'priority': 'normal',
        },
    )
    assert ring_resp.status_code == 201
    ring_id = ring_resp.json()['id']

    appr_resp = client.post(
        f'/v1/external-agents/{agent.id}/approval-requests',
        headers=mcp_headers,
        json={
            'title': 'Archive thread',
            'summary': 'Archive 3 stale leads',
            'action_type': 'archive_leads',
        },
    )
    assert appr_resp.status_code == 201
    appr_id = appr_resp.json()['id']

    # Agent can poll status of the approval it created.
    poll_resp = client.get(f'/v1/approvals/{appr_id}', headers=mcp_headers)
    assert poll_resp.status_code == 200
    assert poll_resp.json()['status'] == 'pending'

    # Agent with MCP key CANNOT approve its own request (requires user JWT).
    monkeypatch.setattr(
        approvals_router,
        'get_current_user_id',
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError('should fail auth')),
    )
    # Without user JWT override, FastAPI calls real get_current_user_id which rejects omi_mcp_ token.
    bad_decision = client.post(
        f'/v1/approvals/{appr_id}/decision',
        headers=mcp_headers,
        json={'decision': 'allow_once', 'decided_via': 'api'},
    )
    assert bad_decision.status_code in (401, 403)

    # User JWT can ack the proactive ring.
    app.dependency_overrides[get_current_user_id] = lambda: 'uid-owner-1'
    ack_resp = client.post(f'/v1/agent-rings/{ring_id}/ack', json={'status': 'acked'})
    assert ack_resp.status_code == 200
    assert ack_resp.json()['status'] == 'acked'


def test_expired_approval_returns_410_and_never_executes(fake_db: _FakeFirestore, api_client):
    past = datetime.now(timezone.utc) - timedelta(minutes=30)
    record = approval_queue_db.create_approval_request(
        'uid-owner-1',
        kind='mcp_mutation',
        title='Delete memory',
        summary='delete_memory(memory_id: m1)',
        action_type='delete_memory',
        scope='memories.delete',
        arguments={'memory_id': 'm1'},
        ttl_seconds=60,
        now=past,
    )
    client = api_client('uid-owner-1')
    resp = client.post(
        f'/v1/approvals/{record.id}/decision',
        json={'decision': 'allow_once', 'decided_via': 'watch'},
    )
    assert resp.status_code == 410


def test_mcp_key_approval_required_scopes_create_and_update(
    fake_db: _FakeFirestore,
    api_client,
    monkeypatch: pytest.MonkeyPatch,
):
    invalidated: list[str] = []
    monkeypatch.setattr(mcp_api_key_db.redis_db, 'invalidate_cached_mcp_api_key', lambda h: invalidated.append(h))

    client = api_client('uid-owner-1')
    created = client.post(
        '/v1/mcp/keys',
        json={
            'name': 'triage-with-approvals',
            'scopes': ['memories.read', 'memories.delete', 'speakers.assign', 'speakers.train'],
            'approval_required_scopes': ['memories.delete', 'speakers.train'],
        },
    )
    assert created.status_code == 200
    key_obj = created.json()
    assert key_obj['approval_required_scopes'] == ['memories.delete', 'speakers.train']

    updated = client.patch(
        f"/v1/mcp/keys/{key_obj['id']}/approval-scopes",
        json={'approval_required_scopes': ['memories.delete']},
    )
    assert updated.status_code == 200
    assert updated.json()['approval_required_scopes'] == ['memories.delete']
    assert len(invalidated) == 1
