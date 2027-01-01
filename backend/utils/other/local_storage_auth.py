"""Authentication and HMAC URL signing for ``/_local/storage``."""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import json
import os
from pathlib import PurePosixPath
import time
from typing import Any, Awaitable, Callable, Mapping, MutableMapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import anyio

LOCAL_STORAGE_AUTH_ENV = 'OMI_LOCAL_STORAGE_AUTH'
LOCAL_STORAGE_SIGNING_SECRET_ENV = 'OMI_LOCAL_STORAGE_SIGNING_SECRET'
LOCAL_STORAGE_URL_TTL_ENV = 'OMI_LOCAL_STORAGE_URL_TTL_SECONDS'
DEFAULT_URL_TTL_SECONDS = 3600

_SIGNING_PURPOSE = b'omi-local-storage-url-v1'
_EXP_PARAM = 'exp'
_SIG_PARAM = 'sig'

_DIRECT_OWNER_BUCKETS_ENV = (
    ('BUCKET_SPEECH_PROFILES', 'speech-profiles'),
    ('BUCKET_MEMORIES_RECORDINGS', 'memories-recordings'),
    ('BUCKET_CHAT_FILES', 'chat-files'),
    ('BUCKET_SCREEN_FRAMES', 'screen-frames'),
)

_PRIVATE_CLOUD_SYNC_PREFIXES = frozenset(
    {
        'chunks',
        'audio',
        'merged',
        'playback',
        'diagnostics',
        'raw-mobile-batch',
        'raw-live',
        'audio-outbox',
        'raw-sync',
        'record-wal',
    }
)
_AUDIO_DERIVED_PREFIXES = frozenset({'merged', 'playback', 'syncing', 'chunks', 'audio'})
_CANONICAL_AUDIO_PREFIXES = frozenset({'source', 'packs', 'index'})

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


def _parse_bool(raw: str | None) -> bool | None:
    if raw is None or not raw.strip():
        return None
    value = raw.strip().lower()
    if value in {'1', 'true', 'yes', 'on'}:
        return True
    if value in {'0', 'false', 'no', 'off'}:
        return False
    return None


def local_storage_auth_enabled(environ: Mapping[str, str] | None = None) -> bool:
    source = os.environ if environ is None else environ
    explicit = _parse_bool(source.get(LOCAL_STORAGE_AUTH_ENV))
    if explicit is not None:
        return explicit
    if (source.get(LOCAL_STORAGE_SIGNING_SECRET_ENV) or '').strip():
        return True
    if (source.get('OMI_AUTH_JWT_SECRET') or '').strip():
        return True
    return (source.get('OMI_AUTH_MODE') or '').strip().lower() == 'native'


def signing_key_from_env(environ: Mapping[str, str] | None = None) -> bytes | None:
    source = os.environ if environ is None else environ
    raw = (
        (source.get(LOCAL_STORAGE_SIGNING_SECRET_ENV) or '').strip()
        or (source.get('OMI_AUTH_JWT_SECRET') or '').strip()
    )
    if not raw:
        return None
    return hmac.new(raw.encode('utf-8'), _SIGNING_PURPOSE, hashlib.sha256).digest()


def default_url_ttl_seconds(environ: Mapping[str, str] | None = None) -> int:
    source = os.environ if environ is None else environ
    raw = (source.get(LOCAL_STORAGE_URL_TTL_ENV) or '').strip()
    if not raw:
        return DEFAULT_URL_TTL_SECONDS
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_URL_TTL_SECONDS
    return max(1, parsed)


def normalize_storage_rel_path(rel_path: str) -> str | None:
    if not rel_path or '\x00' in rel_path or '\\' in rel_path:
        return None
    stripped = rel_path.lstrip('/')
    if not stripped or stripped.startswith('/') or '//' in stripped:
        return None
    parts = stripped.split('/')
    if len(parts) < 2:
        return None
    for part in parts:
        if not part or part in {'.', '..'} or part.startswith('.'):
            return None
    return PurePosixPath(*parts).as_posix()


def compute_signature(rel_path: str, exp: int, key: bytes) -> str:
    payload = f'{rel_path}\n{int(exp)}'.encode('utf-8')
    digest = hmac.new(key, payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b'=').decode('ascii')


def _resolve_expiration(expiration: Any, *, now: int, environ: Mapping[str, str] | None = None) -> int:
    if expiration is None:
        return now + default_url_ttl_seconds(environ)
    if isinstance(expiration, datetime.timedelta):
        return now + int(expiration.total_seconds())
    if isinstance(expiration, datetime.datetime):
        return int(expiration.timestamp())
    if isinstance(expiration, (int, float)):
        if expiration > 1_000_000_000:
            return int(expiration)
        return now + int(expiration)
    return now + default_url_ttl_seconds(environ)


def sign_local_storage_url(
    url: str,
    rel_path: str,
    *,
    expiration: Any = None,
    now: int | None = None,
    environ: Mapping[str, str] | None = None,
) -> str:
    if not local_storage_auth_enabled(environ):
        return url
    normalized = normalize_storage_rel_path(rel_path)
    if normalized is None:
        raise ValueError(f'Unsafe local storage path: {rel_path!r}')
    key = signing_key_from_env(environ)
    if key is None:
        raise RuntimeError(
            f'{LOCAL_STORAGE_SIGNING_SECRET_ENV} or OMI_AUTH_JWT_SECRET is required when local storage auth is enabled'
        )
    now_ts = int(time.time()) if now is None else int(now)
    exp = _resolve_expiration(expiration, now=now_ts, environ=environ)
    sig = compute_signature(normalized, exp, key)

    parsed = urlsplit(url)
    query_items = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k not in {_EXP_PARAM, _SIG_PARAM}]
    query_items.append((_EXP_PARAM, str(exp)))
    query_items.append((_SIG_PARAM, sig))
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query_items), parsed.fragment))


def verify_signature(
    rel_path: str,
    *,
    exp_raw: str | None,
    sig_raw: str | None,
    now: int | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    if not exp_raw or not sig_raw:
        return False
    normalized = normalize_storage_rel_path(rel_path)
    if normalized is None:
        return False
    try:
        exp = int(exp_raw)
    except ValueError:
        return False
    now_ts = int(time.time()) if now is None else int(now)
    if exp < now_ts:
        return False
    key = signing_key_from_env(environ)
    if key is None:
        return False
    expected = compute_signature(normalized, exp, key)
    return hmac.compare_digest(expected, sig_raw)


def _configured_bucket(source: Mapping[str, str], env_name: str, default_name: str) -> set[str]:
    names = {default_name} if default_name else set()
    configured = (source.get(env_name) or '').strip()
    if configured:
        names.add(configured)
    return names


def owner_uid_for_rel_path(rel_path: str, environ: Mapping[str, str] | None = None) -> str | None:
    normalized = normalize_storage_rel_path(rel_path)
    if normalized is None:
        return None
    parts = normalized.split('/')
    bucket, rest = parts[0], parts[1:]
    source = os.environ if environ is None else environ

    for env_name, default_name in _DIRECT_OWNER_BUCKETS_ENV:
        if bucket in _configured_bucket(source, env_name, default_name):
            return rest[0] if len(rest) >= 2 else None

    if bucket in _configured_bucket(source, 'BUCKET_PRIVATE_CLOUD_SYNC', 'omi-private-cloud-sync'):
        if len(rest) >= 3 and rest[0] in _PRIVATE_CLOUD_SYNC_PREFIXES:
            return rest[1]
        return None

    if bucket in _configured_bucket(source, 'BUCKET_AUDIO_DERIVED', 'audio-derived'):
        if len(rest) >= 3 and rest[0] in _AUDIO_DERIVED_PREFIXES:
            return rest[1]
        if len(rest) >= 2 and rest[0] not in _AUDIO_DERIVED_PREFIXES:
            return rest[0]
        return None

    if bucket in _configured_bucket(source, 'BUCKET_TEMPORAL_SYNC_LOCAL', 'sync-temporal'):
        if len(rest) >= 3 and rest[0] == 'syncing':
            return rest[1]
        return None

    if bucket in _configured_bucket(source, 'BUCKET_CANONICAL_AUDIO', ''):
        if len(rest) >= 3 and rest[0] in _CANONICAL_AUDIO_PREFIXES:
            return rest[1]
        return None

    return None


def _route_rel_path(scope: Scope) -> str:
    path = str(scope.get('path') or '')
    root_path = str(scope.get('root_path') or '')
    if root_path and path.startswith(root_path):
        if path == root_path:
            return ''
        if path[len(root_path)] == '/':
            return path[len(root_path) :]
    return path


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get('headers') or ():
        if key.lower() == name:
            return value.decode('latin-1')
    return None


def _verify_bearer_token(token: str) -> str | None:
    try:
        from utils import selfhost_auth
    except ImportError:
        selfhost_auth = None
    if selfhost_auth is not None and selfhost_auth.is_enabled():
        decoded = selfhost_auth.verify_id_token(token)
    else:
        from firebase_admin import auth as firebase_auth

        decoded = firebase_auth.verify_id_token(token)
    uid = decoded.get('uid') or decoded.get('sub') or decoded.get('user_id')
    return str(uid) if uid else None


async def _send_json_error(
    send: Send,
    status: int,
    detail: str,
    *,
    www_authenticate: str | None = None,
) -> None:
    body = json.dumps({'detail': detail}).encode('utf-8')
    headers: list[tuple[bytes, bytes]] = [
        (b'content-type', b'application/json'),
        (b'content-length', str(len(body)).encode('ascii')),
        (b'cache-control', b'no-store'),
    ]
    if www_authenticate:
        headers.append((b'www-authenticate', www_authenticate.encode('ascii')))
    await send({'type': 'http.response.start', 'status': status, 'headers': headers})
    await send({'type': 'http.response.body', 'body': body, 'more_body': False})


class AuthenticatedLocalStorage:
    """ASGI wrapper gating mounted ``/_local/storage`` files via HMAC URLs or owner Bearer JWT."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        token_verifier: Callable[[str], str | None] | None = None,
    ):
        self.app = app
        self._token_verifier = token_verifier or _verify_bearer_token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get('type') != 'http':
            await self.app(scope, receive, send)
            return

        method = str(scope.get('method') or 'GET').upper()
        if method not in {'GET', 'HEAD'}:
            await _send_json_error(send, 405, 'Method not allowed')
            return

        rel_path = normalize_storage_rel_path(_route_rel_path(scope))
        if rel_path is None:
            await _send_json_error(send, 403, 'Forbidden')
            return

        if not local_storage_auth_enabled():
            await self.app(scope, receive, send)
            return

        query_bytes = scope.get('query_string') or b''
        query_params = dict(parse_qsl(query_bytes.decode('latin-1'), keep_blank_values=True))
        exp_raw = query_params.get(_EXP_PARAM)
        sig_raw = query_params.get(_SIG_PARAM)

        if exp_raw is not None or sig_raw is not None:
            if verify_signature(rel_path, exp_raw=exp_raw, sig_raw=sig_raw):
                await self.app(scope, receive, send)
                return

        auth_header = (_header(scope, b'authorization') or '').strip()
        if auth_header.lower().startswith('bearer '):
            token = auth_header[7:].strip()
            if not token:
                await _send_json_error(send, 401, 'Invalid authentication token', www_authenticate='Bearer')
                return
            try:
                uid = await anyio.to_thread.run_sync(self._token_verifier, token)
            except Exception:
                await _send_json_error(send, 401, 'Invalid authentication token', www_authenticate='Bearer')
                return
            if not uid:
                await _send_json_error(send, 401, 'Invalid authentication token', www_authenticate='Bearer')
                return
            owner_uid = owner_uid_for_rel_path(rel_path)
            if owner_uid and hmac.compare_digest(uid, owner_uid):
                await self.app(scope, receive, send)
                return
            await _send_json_error(send, 403, 'Forbidden')
            return

        if exp_raw is not None or sig_raw is not None:
            await _send_json_error(send, 401, 'Invalid or expired storage signature', www_authenticate='Bearer')
            return

        await _send_json_error(send, 401, 'Authentication required', www_authenticate='Bearer')
