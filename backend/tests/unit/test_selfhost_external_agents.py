"""Unit tests for External Agent registry, encryption-at-rest, discovery, probe, and avatar cache."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import threading
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

import app_roles
from app_roles import AppRole
import database.external_agents as external_agents_db
from database.external_agents import (
    ExternalAgentCryptoError,
    decrypt_auth_header,
    encrypt_auth_header,
    parse_auth_header,
)
from dependencies import get_current_user_id
from routers import external_agents as external_agents_router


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


def _make_sample_png_bytes(width: int = 640, height: int = 400, color: tuple[int, int, int] = (20, 120, 220)) -> bytes:
    img = Image.new('RGB', (width, height), color=color)
    buf = BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


class _LocalMockServer:
    def __init__(self, routes: dict[str, Any]):
        self.routes = routes
        self.requests: list[dict[str, Any]] = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parent.requests.append(
                    {
                        'path': self.path,
                        'headers': {k.lower(): v for k, v in self.headers.items()},
                    }
                )
                entry = parent.routes.get(self.path)
                if entry is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                if callable(entry):
                    status, content_type, body = entry(self.headers)
                else:
                    status, content_type, body = entry
                if isinstance(body, (dict, list)):
                    raw = json.dumps(body).encode('utf-8')
                elif isinstance(body, str):
                    raw = body.encode('utf-8')
                else:
                    raw = body
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.base_url = f'http://127.0.0.1:{self._server.server_port}'
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> '_LocalMockServer':
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


@pytest.fixture
def fake_db(monkeypatch: pytest.MonkeyPatch) -> _FakeFirestore:
    monkeypatch.setenv('ENCRYPTION_SECRET', 'test_external_agents_encryption_secret_at_least_48_chars')
    monkeypatch.setenv('OMI_EXTERNAL_AGENTS_ALLOW_LOOPBACK', 'true')
    monkeypatch.setenv('OMI_EXTERNAL_AGENTS_ALLOW_PRIVATE_NETS', 'true')
    db = _FakeFirestore()
    monkeypatch.setattr(external_agents_db, 'get_firestore_client', lambda: db)
    external_agents_router.clear_external_agent_caches()
    return db


@pytest.fixture
def client_factory(fake_db: _FakeFirestore):
    def _make(uid: str = 'uid-owner-1') -> TestClient:
        app = FastAPI()
        app.include_router(external_agents_router.router)
        app.dependency_overrides[get_current_user_id] = lambda: uid
        return TestClient(app)

    return _make


def test_auth_header_encryption_at_rest_and_fail_closed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('ENCRYPTION_SECRET', 'test_external_agents_encryption_secret_at_least_48_chars')
    secret = 'Bearer super-secret-agent-token-999'

    ct1 = encrypt_auth_header(secret, 'uid-a')
    ct2 = encrypt_auth_header(secret, 'uid-a')
    assert ct1 is not None and ct2 is not None
    assert ct1.startswith('enc:v1:')
    assert ct1 != ct2
    assert secret not in ct1
    assert 'super-secret' not in ct1
    assert decrypt_auth_header(ct1, 'uid-a') == secret
    assert decrypt_auth_header(ct2, 'uid-a') == secret

    # Cross-user decryption fails closed.
    with pytest.raises(ExternalAgentCryptoError):
        decrypt_auth_header(ct1, 'uid-b')

    # Tampered ciphertext fails closed.
    tampered = ct1[:-2] + ('AA' if not ct1.endswith('AA') else 'BB')
    with pytest.raises(ExternalAgentCryptoError):
        decrypt_auth_header(tampered, 'uid-a')

    # Placeholder secret is rejected.
    monkeypatch.setenv('ENCRYPTION_SECRET', 'change-me-to-at-least-48-random-characters-for-encryption')
    with pytest.raises(ExternalAgentCryptoError):
        encrypt_auth_header(secret, 'uid-a')

    assert parse_auth_header('Bearer abc123') == {'Authorization': 'Bearer abc123'}
    assert parse_auth_header('X-API-Key: key-456') == {'X-API-Key': 'key-456'}


def test_crud_secret_isolation_and_single_default(fake_db: _FakeFirestore, client_factory):
    client = client_factory('uid-1')
    secret_val = 'Bearer top-secret-openai-key-xyz'

    create_resp = client.post(
        '/v1/external-agents',
        json={
            'name': 'Local OpenAI',
            'adapter': 'openai',
            'endpoint_url': 'http://127.0.0.1:11434/',
            'auth_header': secret_val,
            'model': 'qwen2.5:14b',
            'is_default': True,
            'thread_mode': 'dedicated',
            'voice_override_id': 'af_heart',
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    agent_id = created['id']

    # Response never leaks plaintext or encrypted secret, and has zero MCP permission fields.
    assert secret_val not in create_resp.text
    assert 'auth_header' not in created
    assert 'auth_header_encrypted' not in created
    assert 'scopes' not in created
    assert created['has_auth_header'] is True
    assert created['endpoint_url'] == 'http://127.0.0.1:11434'
    assert created['adapter'] == 'openai'
    assert created['model'] == 'qwen2.5:14b'
    assert created['is_default'] is True
    assert created['thread_mode'] == 'dedicated'
    assert created['effective_voice_id'] == 'af_heart'
    assert created['discovered']['source'] == 'default'
    assert created['discovered']['features'] == ['chat']
    assert created['discovered']['native_tts'] is False
    assert created['discovered']['threads'] is False
    assert created['discovered']['approvals'] is False

    # Verify raw Firestore doc stores encrypted ciphertext, never plaintext.
    raw_doc = fake_db._store[('users', 'uid-1', 'external_agents', agent_id)]
    assert raw_doc['auth_header_encrypted'].startswith('enc:v1:')
    assert secret_val not in json.dumps(raw_doc, default=str)
    assert decrypt_auth_header(raw_doc['auth_header_encrypted'], 'uid-1') == secret_val

    # Creating a second default agent clears is_default on the first.
    second_resp = client.post(
        '/v1/external-agents',
        json={
            'name': 'Second OpenAI',
            'adapter': 'openai',
            'endpoint_url': 'http://127.0.0.1:11435',
            'is_default': True,
        },
    )
    assert second_resp.status_code == 201
    second_id = second_resp.json()['id']

    listed = client.get('/v1/external-agents')
    assert listed.status_code == 200
    assert secret_val not in listed.text
    by_id = {item['id']: item for item in listed.json()}
    assert by_id[agent_id]['is_default'] is False
    assert by_id[second_id]['is_default'] is True

    # PATCH without auth_header preserves stored secret.
    patch_resp = client.patch(
        f'/v1/external-agents/{agent_id}',
        json={'name': 'Renamed OpenAI', 'thread_mode': 'new', 'is_default': True},
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    assert patched['name'] == 'Renamed OpenAI'
    assert patched['thread_mode'] == 'new'
    assert patched['is_default'] is True
    assert patched['has_auth_header'] is True
    assert secret_val not in patch_resp.text
    assert decrypt_auth_header(fake_db._store[('users', 'uid-1', 'external_agents', agent_id)]['auth_header_encrypted'], 'uid-1') == secret_val

    # PATCH with clear_auth_header clears secret.
    clear_resp = client.patch(f'/v1/external-agents/{agent_id}', json={'clear_auth_header': True})
    assert clear_resp.status_code == 200
    assert clear_resp.json()['has_auth_header'] is False
    assert fake_db._store[('users', 'uid-1', 'external_agents', agent_id)]['auth_header_encrypted'] is None

    # Another user cannot see or delete uid-1's agents.
    other_client = client_factory('uid-2')
    assert other_client.get('/v1/external-agents').json() == []
    assert other_client.get(f'/v1/external-agents/{agent_id}').status_code == 404
    assert other_client.delete(f'/v1/external-agents/{agent_id}').status_code == 404

    # Owner can delete; second delete returns 404.
    assert client.delete(f'/v1/external-agents/{agent_id}').status_code == 204
    assert client.delete(f'/v1/external-agents/{agent_id}').status_code == 404


def test_url_validation_rejects_bad_schemes_and_embedded_credentials(client_factory):
    client = client_factory('uid-1')
    for bad_url in (
        'file:///etc/passwd',
        'ftp://example.com/agent',
        'http://user:pass@127.0.0.1:9000',
        'not-a-url',
    ):
        resp = client.post(
            '/v1/external-agents',
            json={'name': 'Bad', 'adapter': 'openai', 'endpoint_url': bad_url},
        )
        assert resp.status_code == 422, bad_url


def test_remind_agent_live_discovery_caching_overrides_and_test_probe(client_factory):
    expected_secret = 'Bearer agent-contract-token-42'
    avatar_png = _make_sample_png_bytes(640, 400)

    def _manifest_handler(headers):
        if headers.get('Authorization') != expected_secret:
            return 401, 'application/json', {'error': 'unauthorized'}
        return (
            200,
            'application/json',
            {
                'display_name': 'Atlas',
                'avatar_url': '/portrait.png',
                'voice_id': 'am_michael',
                'capabilities': {
                    'streaming': True,
                    'native_tts': True,
                    'threads': True,
                    'approvals': False,
                },
            },
        )

    def _avatar_handler(headers):
        if headers.get('Authorization') != expected_secret:
            return 401, 'text/plain', 'unauthorized'
        return 200, 'image/png', avatar_png

    with _LocalMockServer({'/agent.json': _manifest_handler, '/portrait.png': _avatar_handler}) as mock_srv:
        client = client_factory('uid-1')
        create_resp = client.post(
            '/v1/external-agents',
            json={
                'name': 'Atlas',
                'adapter': 'remind-agent',  # hyphen alias normalizes to remind_agent
                'endpoint_url': mock_srv.base_url,
                'auth_header': expected_secret,
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        created = create_resp.json()
        agent_id = created['id']
        assert created['adapter'] == 'remind_agent'
        assert expected_secret not in create_resp.text
        assert created['discovered']['source'] == 'manifest'
        assert created['discovered']['reachable'] is True
        assert created['discovered']['streaming'] is True
        assert created['discovered']['native_tts'] is True
        assert created['discovered']['threads'] is True
        assert created['discovered']['approvals'] is False
        assert created['discovered']['features'] == ['chat', 'streaming', 'native_tts', 'threads']
        assert created['effective_voice_id'] == 'am_michael'
        assert created['effective_avatar_url'] == f'{mock_srv.base_url}/portrait.png'
        assert created['avatar_thumbnail_path'] == f'/v1/external-agents/{agent_id}/avatar'

        manifest_hits_after_create = sum(1 for req in mock_srv.requests if req['path'] == '/agent.json')
        assert manifest_hits_after_create == 1

        # Second GET uses TTL cache (no new manifest hit).
        list_resp = client.get('/v1/external-agents')
        assert list_resp.status_code == 200
        assert sum(1 for req in mock_srv.requests if req['path'] == '/agent.json') == 1

        # ?refresh=true bypasses cache and fetches again.
        refresh_resp = client.get('/v1/external-agents?refresh=true')
        assert refresh_resp.status_code == 200
        assert sum(1 for req in mock_srv.requests if req['path'] == '/agent.json') == 2

        # /test probes live, returns ok, status_code, latency_ms, and discovered features.
        test_resp = client.post(f'/v1/external-agents/{agent_id}/test')
        assert test_resp.status_code == 200
        test_body = test_resp.json()
        assert expected_secret not in test_resp.text
        assert test_body['ok'] is True
        assert test_body['status_code'] == 200
        assert test_body['latency_ms'] >= 0
        assert test_body['probe_url'] == f'{mock_srv.base_url}/agent.json'
        assert test_body['features'] == ['chat', 'streaming', 'native_tts', 'threads']
        assert sum(1 for req in mock_srv.requests if req['path'] == '/agent.json') == 3

        # /avatar fetches, resizes to watch-safe 240x240 PNG, and caches.
        avatar_resp = client.get(f'/v1/external-agents/{agent_id}/avatar')
        assert avatar_resp.status_code == 200
        assert avatar_resp.headers['content-type'].startswith('image/png')
        with Image.open(BytesIO(avatar_resp.content)) as rendered:
            assert rendered.size == (240, 240)
            assert rendered.format == 'PNG'
        assert sum(1 for req in mock_srv.requests if req['path'] == '/portrait.png') == 1

        # Second avatar request served from cache.
        avatar_resp2 = client.get(f'/v1/external-agents/{agent_id}/avatar')
        assert avatar_resp2.status_code == 200
        assert sum(1 for req in mock_srv.requests if req['path'] == '/portrait.png') == 1

        # Voice and avatar overrides take precedence; cross-origin avatar fetch does NOT send agent auth header.
        with _LocalMockServer({'/cdn/custom.png': (200, 'image/png', _make_sample_png_bytes(500, 500, (10, 200, 40)))}) as cdn_srv:
            override_resp = client.patch(
                f'/v1/external-agents/{agent_id}',
                json={
                    'voice_override_id': 'bf_emma',
                    'avatar_override_url': f'{cdn_srv.base_url}/cdn/custom.png',
                },
            )
            assert override_resp.status_code == 200
            overridden = override_resp.json()
            assert overridden['effective_voice_id'] == 'bf_emma'
            assert overridden['effective_avatar_url'] == f'{cdn_srv.base_url}/cdn/custom.png'

            cdn_avatar_resp = client.get(f'/v1/external-agents/{agent_id}/avatar')
            assert cdn_avatar_resp.status_code == 200
            assert len(cdn_srv.requests) == 1
            assert 'authorization' not in cdn_srv.requests[0]['headers']


def test_remind_agent_discovery_fallback_and_failed_probe(client_factory):
    secret = 'Bearer fail-case-secret-77'
    with _LocalMockServer({'/agent.json': (500, 'text/plain', 'upstream boom')}) as broken_srv:
        client = client_factory('uid-1')
        create_resp = client.post(
            '/v1/external-agents',
            json={
                'name': 'Broken Agent',
                'adapter': 'remind_agent',
                'endpoint_url': broken_srv.base_url,
                'auth_header': secret,
            },
        )
        assert create_resp.status_code == 201
        body = create_resp.json()
        agent_id = body['id']
        assert body['discovered']['source'] == 'fallback'
        assert body['discovered']['reachable'] is False
        assert body['discovered']['features'] == ['chat']
        assert 'HTTP 500' in (body['discovered']['error'] or '')
        assert secret not in create_resp.text

        test_resp = client.post(f'/v1/external-agents/{agent_id}/test')
        assert test_resp.status_code == 200
        result = test_resp.json()
        assert result['ok'] is False
        assert result['status_code'] == 500
        assert result['features'] == ['chat']
        assert secret not in test_resp.text

        # Avatar returns 404 when neither override nor discovered avatar exists.
        assert client.get(f'/v1/external-agents/{agent_id}/avatar').status_code == 404


def test_openai_test_probe_forwards_custom_auth_header(client_factory):
    def _models_handler(headers):
        if headers.get('X-API-Key') != 'my-custom-key':
            return 401, 'application/json', {'error': 'bad key'}
        return 200, 'application/json', {'data': [{'id': 'gpt-local'}]}

    with _LocalMockServer({'/v1/models': _models_handler}) as openai_srv:
        client = client_factory('uid-1')
        create_resp = client.post(
            '/v1/external-agents',
            json={
                'name': 'OpenAI Server',
                'adapter': 'openai',
                'endpoint_url': f'{openai_srv.base_url}/v1/chat/completions',
                'auth_header': 'X-API-Key: my-custom-key',
                'model': 'gpt-local',
            },
        )
        assert create_resp.status_code == 201
        agent_id = create_resp.json()['id']

        probe_resp = client.post(f'/v1/external-agents/{agent_id}/test')
        assert probe_resp.status_code == 200
        probe = probe_resp.json()
        assert probe['ok'] is True
        assert probe['status_code'] == 200
        assert probe['probe_url'] == f'{openai_srv.base_url}/v1/models'
        assert probe['features'] == ['chat']
        assert 'my-custom-key' not in probe_resp.text


def test_external_agents_router_mounted_in_app_roles():
    api_keys = {m.key for m in app_roles.mounts_for(AppRole.API)}
    all_keys = {m.key for m in app_roles.mounts_for(AppRole.ALL)}
    assert 'external_agents.router' in api_keys
    assert 'external_agents.router' in all_keys
