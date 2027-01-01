"""Native self-hosted email/password + JWT authentication stored in Kor/Postgres.

Replaces the dev-only Firebase Auth emulator when ``OMI_AUTH_MODE=native`` (or
automatically when ``OMI_AUTH_JWT_SECRET`` is set without
``FIREBASE_AUTH_EMULATOR_HOST``). Always fails closed on missing, expired,
revoked, or tampered credentials.
"""

from __future__ import annotations

import base64
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import logging
import math
import os
import re
import secrets
import threading
import time
from typing import Any, Mapping, Optional
import uuid

from firebase_admin import auth as firebase_auth
from google.api_core.exceptions import AlreadyExists
import jwt

from database._client import get_firestore_client

logger = logging.getLogger(__name__)

USERS_COLLECTION = '_selfhost_auth_users'
EMAILS_COLLECTION = '_selfhost_auth_emails'
META_COLLECTION = '_selfhost_auth_meta'
SINGLE_USER_LOCK_DOC = 'single_user_lock'
REFRESH_TOKENS_SUBCOLLECTION = 'refresh_tokens'
REVOKED_FAMILIES_SUBCOLLECTION = 'revoked_refresh_families'

_REFRESH_TOKEN_PREFIX = 'rt1'
_JWT_ALGORITHM = 'HS256'
_MIN_JWT_SECRET_LEN = 32
_MAX_PASSWORD_BYTES = 1024
_REFRESH_ROTATION_GRACE_SECONDS = 30
_REFRESH_ROTATION_MAX_GRACE_REPLAYS = 2
_REFRESH_PRUNE_AGE_SECONDS = 86400
_REFRESH_PRUNE_BATCH_LIMIT = 50
_REFRESH_SESSION_LOCK = threading.Lock()
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
_UID_RE = re.compile(r'^[A-Za-z0-9_-]{8,128}$')

_DUMMY_SCRYPT_SALT = b'omi-selfhost-dummy-salt-v1'
_UNSET = object()
_IN_MEMORY_RATE_LOCK = threading.Lock()
_IN_MEMORY_RATE_WINDOWS: dict[str, deque[int]] = {}
_RATE_LIMIT_KEY_PREFIX = 'selfhost_auth:rl:'
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local cutoff = now_ms - window_ms
redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)
local count = redis.call('ZCARD', key)
if count >= limit then
  local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
  local oldest_ms = tonumber(oldest[2]) or now_ms
  local retry_ms = math.max(1000, (oldest_ms + window_ms) - now_ms)
  return {0, count, math.ceil(retry_ms / 1000)}
end
redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms + 1000)
return {1, count + 1, 0}
"""


class SelfhostAuthError(Exception):
    """Base error for self-hosted auth operations."""

    status_code: int = 400


class AuthConfigError(RuntimeError):
    """Raised when native self-hosted auth configuration is invalid."""


class SignupDisabledError(SelfhostAuthError):
    status_code = 403


class EmailAlreadyExistsError(SelfhostAuthError):
    status_code = 409


class InvalidCredentialsError(SelfhostAuthError):
    status_code = 401


class AccountDisabledError(SelfhostAuthError):
    status_code = 403


class InvalidRefreshTokenError(SelfhostAuthError):
    status_code = 401


class RateLimitExceededError(SelfhostAuthError):
    status_code = 429

    def __init__(self, message: str, *, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = max(1, int(retry_after))


@dataclass(frozen=True)
class RateLimitConfig:
    enabled: bool
    window_seconds: int
    login_ip_max: int
    login_email_max: int
    register_ip_max: int


@dataclass(frozen=True)
class SelfhostAuthConfig:
    enabled: bool
    jwt_secret: str
    allow_signup: bool
    single_user: bool
    access_ttl_seconds: int
    refresh_ttl_seconds: int
    issuer: str
    audience: str
    min_password_length: int


@dataclass
class SelfhostUserRecord:
    """Drop-in subset of ``firebase_admin.auth.UserRecord``."""

    uid: str
    email: Optional[str] = None
    email_verified: bool = True
    display_name: Optional[str] = None
    photo_url: Optional[str] = None
    phone_number: Optional[str] = None
    disabled: bool = False
    tokens_valid_after_timestamp: int = 0


def _parse_bool(raw: Optional[str], *, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in {'1', 'true', 'yes', 'on'}:
        return True
    if value in {'0', 'false', 'no', 'off'}:
        return False
    return default


def _parse_int(raw: Optional[str], *, default: int, minimum: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        parsed = int(raw.strip())
    except ValueError:
        return default
    return max(minimum, parsed)


def is_enabled(environ: Optional[Mapping[str, str]] = None) -> bool:
    """Return True when native self-hosted auth is active."""
    source = os.environ if environ is None else environ
    mode = (source.get('OMI_AUTH_MODE') or '').strip().lower()
    if mode == 'native':
        return True
    if mode == 'firebase':
        return False
    if mode:
        raise AuthConfigError(f"Unsupported OMI_AUTH_MODE={mode!r}; expected 'native' or 'firebase'")
    jwt_secret = (source.get('OMI_AUTH_JWT_SECRET') or '').strip()
    emulator_host = (source.get('FIREBASE_AUTH_EMULATOR_HOST') or '').strip()
    return bool(jwt_secret) and not bool(emulator_host)


def is_unlimited_selfhost(environ: Optional[Mapping[str, str]] = None) -> bool:
    """Return True when native self-hosted auth is active and OMI_SELFHOST_UNLIMITED is enabled."""
    source = os.environ if environ is None else environ
    try:
        auth_enabled = is_enabled(source)
    except AuthConfigError:
        return False
    return auth_enabled and _parse_bool(source.get('OMI_SELFHOST_UNLIMITED'), default=False)


def is_unlimited_selfhost_user(uid: Any, environ: Optional[Mapping[str, str]] = None) -> bool:
    """Return True when unlimited self-host entitlements apply to a non-empty user ID."""
    return isinstance(uid, str) and bool(uid.strip()) and is_unlimited_selfhost(environ)


def is_placeholder_secret(secret: str) -> bool:
    """Return True when a configured secret still uses a public placeholder value."""
    normalized = (secret or '').strip().lower()
    if not normalized:
        return False
    return normalized.startswith(('change-me', 'changeme'))


def load_config(environ: Optional[Mapping[str, str]] = None) -> SelfhostAuthConfig:
    source = os.environ if environ is None else environ
    enabled = is_enabled(source)
    jwt_secret = (source.get('OMI_AUTH_JWT_SECRET') or '').strip()
    if enabled and (len(jwt_secret) < _MIN_JWT_SECRET_LEN or is_placeholder_secret(jwt_secret)):
        raise AuthConfigError(
            f'OMI_AUTH_JWT_SECRET must be a strong non-placeholder secret of at least {_MIN_JWT_SECRET_LEN} characters '
            'when native auth is enabled (run ./scripts/init-env.sh to generate one)'
        )
    return SelfhostAuthConfig(
        enabled=enabled,
        jwt_secret=jwt_secret,
        allow_signup=_parse_bool(source.get('OMI_AUTH_ALLOW_SIGNUP'), default=True),
        single_user=_parse_bool(source.get('OMI_AUTH_SINGLE_USER'), default=False),
        access_ttl_seconds=_parse_int(source.get('OMI_AUTH_ACCESS_TTL_SECONDS'), default=3600, minimum=60),
        refresh_ttl_seconds=_parse_int(source.get('OMI_AUTH_REFRESH_TTL_SECONDS'), default=2592000, minimum=300),
        issuer=(source.get('OMI_AUTH_ISSUER') or 'omi-selfhost').strip() or 'omi-selfhost',
        audience=(source.get('OMI_AUTH_AUDIENCE') or 'omi-selfhost').strip() or 'omi-selfhost',
        min_password_length=_parse_int(source.get('OMI_AUTH_MIN_PASSWORD_LENGTH'), default=8, minimum=8),
    )


def validate_startup_config(environ: Optional[Mapping[str, str]] = None) -> SelfhostAuthConfig:
    """Validate configuration at server boot so misconfigurations fail fast."""
    source = os.environ if environ is None else environ
    cfg = load_config(source)
    if cfg.enabled:
        enc_secret = (source.get('ENCRYPTION_SECRET') or '').strip()
        if len(enc_secret.encode('utf-8')) < 32 or is_placeholder_secret(enc_secret):
            raise AuthConfigError(
                'ENCRYPTION_SECRET must be a strong non-placeholder secret of at least 32 bytes '
                'when native auth is enabled (run ./scripts/init-env.sh to generate one)'
            )
    return cfg


def load_rate_limit_config(environ: Optional[Mapping[str, str]] = None) -> RateLimitConfig:
    source = os.environ if environ is None else environ
    return RateLimitConfig(
        enabled=_parse_bool(source.get('OMI_AUTH_RATE_LIMIT_ENABLED'), default=True),
        window_seconds=_parse_int(source.get('OMI_AUTH_RATE_LIMIT_WINDOW_SECONDS'), default=60, minimum=1),
        login_ip_max=_parse_int(source.get('OMI_AUTH_RATE_LIMIT_LOGIN_MAX'), default=20, minimum=1),
        login_email_max=_parse_int(source.get('OMI_AUTH_RATE_LIMIT_LOGIN_EMAIL_MAX'), default=10, minimum=1),
        register_ip_max=_parse_int(source.get('OMI_AUTH_RATE_LIMIT_REGISTER_MAX'), default=10, minimum=1),
    )


def _default_redis_client() -> Any:
    try:
        from database import redis_db
    except Exception:
        return None
    return getattr(redis_db, 'r', None)


def reset_in_memory_rate_limits() -> None:
    with _IN_MEMORY_RATE_LOCK:
        _IN_MEMORY_RATE_WINDOWS.clear()


def _check_sliding_window_memory(bucket_key: str, *, limit: int, window_ms: int, now_ms: int) -> tuple[bool, int]:
    cutoff = now_ms - window_ms
    with _IN_MEMORY_RATE_LOCK:
        dq = _IN_MEMORY_RATE_WINDOWS.get(bucket_key)
        if dq is None:
            dq = deque()
            _IN_MEMORY_RATE_WINDOWS[bucket_key] = dq
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= limit:
            retry_ms = max(1000, (dq[0] + window_ms) - now_ms)
            return False, math.ceil(retry_ms / 1000)
        dq.append(now_ms)
        if len(_IN_MEMORY_RATE_WINDOWS) > 10000:
            stale = [k for k, v in _IN_MEMORY_RATE_WINDOWS.items() if not v or v[-1] <= cutoff]
            for k in stale:
                _IN_MEMORY_RATE_WINDOWS.pop(k, None)
        return True, 0


def _check_sliding_window(
    bucket_key: str,
    *,
    limit: int,
    window_seconds: int,
    redis_client: Any = _UNSET,
    now_ms: Optional[int] = None,
) -> tuple[bool, int]:
    ts_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    window_ms = max(1, int(window_seconds)) * 1000
    client = _default_redis_client() if redis_client is _UNSET else redis_client
    if client is not None:
        full_key = f'{_RATE_LIMIT_KEY_PREFIX}{bucket_key}'
        member = f'{ts_ms}:{secrets.token_hex(8)}'
        try:
            res = client.eval(_SLIDING_WINDOW_LUA, 1, full_key, ts_ms, window_ms, int(limit), member)
            allowed = bool(int(res[0]))
            retry_after = int(res[2]) if not allowed else 0
            return allowed, retry_after
        except Exception as exc:
            logger.warning('selfhost_auth rate limit Redis unavailable, falling back to in-memory: %s', exc)
    return _check_sliding_window_memory(bucket_key, limit=int(limit), window_ms=window_ms, now_ms=ts_ms)


def _normalize_client_ip(client_ip: Optional[str]) -> str:
    cleaned = (client_ip or '').strip()
    return cleaned or 'unknown'


def clear_login_email_rate_limit(email: str, *, redis_client: Any = _UNSET) -> None:
    norm_email = (email or '').strip().lower()
    if not norm_email:
        return
    bucket_key = f'login:email:{_email_doc_id(norm_email)}'
    with _IN_MEMORY_RATE_LOCK:
        _IN_MEMORY_RATE_WINDOWS.pop(bucket_key, None)
    client = _default_redis_client() if redis_client is _UNSET else redis_client
    if client is not None:
        try:
            client.delete(f'{_RATE_LIMIT_KEY_PREFIX}{bucket_key}')
        except Exception:
            pass


def enforce_login_rate_limit(
    client_ip: Optional[str],
    email: Optional[str] = None,
    *,
    environ: Optional[Mapping[str, str]] = None,
    redis_client: Any = _UNSET,
    now_ms: Optional[int] = None,
) -> None:
    cfg = load_rate_limit_config(environ)
    if not cfg.enabled:
        return
    ip = _normalize_client_ip(client_ip)
    allowed_ip, retry_ip = _check_sliding_window(
        f'login:ip:{ip}',
        limit=cfg.login_ip_max,
        window_seconds=cfg.window_seconds,
        redis_client=redis_client,
        now_ms=now_ms,
    )
    if not allowed_ip:
        raise RateLimitExceededError('Too many login attempts. Please try again later.', retry_after=retry_ip)

    norm_email = (email or '').strip().lower()
    if norm_email:
        allowed_email, retry_email = _check_sliding_window(
            f'login:email:{_email_doc_id(norm_email)}',
            limit=cfg.login_email_max,
            window_seconds=cfg.window_seconds,
            redis_client=redis_client,
            now_ms=now_ms,
        )
        if not allowed_email:
            raise RateLimitExceededError('Too many login attempts. Please try again later.', retry_after=retry_email)


def enforce_register_rate_limit(
    client_ip: Optional[str],
    *,
    environ: Optional[Mapping[str, str]] = None,
    redis_client: Any = _UNSET,
    now_ms: Optional[int] = None,
) -> None:
    cfg = load_rate_limit_config(environ)
    if not cfg.enabled:
        return
    ip = _normalize_client_ip(client_ip)
    allowed, retry_after = _check_sliding_window(
        f'register:ip:{ip}',
        limit=cfg.register_ip_max,
        window_seconds=cfg.window_seconds,
        redis_client=redis_client,
        now_ms=now_ms,
    )
    if not allowed:
        raise RateLimitExceededError(
            'Too many registration attempts. Please try again later.',
            retry_after=retry_after,
        )


def make_anonymous_firebase_credential() -> Any:
    """Return an anonymous Firebase Admin credential so no GCP ADC is ever loaded."""
    from firebase_admin import credentials
    from google.auth.credentials import AnonymousCredentials

    class _AnonymousSelfhostCredential(credentials.Base):
        def get_credential(self) -> AnonymousCredentials:
            return AnonymousCredentials()

    return _AnonymousSelfhostCredential()


def _invalid_id_token_error(message: str, cause: Optional[Exception] = None) -> Exception:
    try:
        return firebase_auth.InvalidIdTokenError(message, cause=cause)
    except TypeError:
        return firebase_auth.InvalidIdTokenError(message)


def _expired_id_token_error(message: str, cause: Exception) -> Exception:
    try:
        return firebase_auth.ExpiredIdTokenError(message, cause)
    except TypeError:
        return firebase_auth.ExpiredIdTokenError(message)


def _revoked_id_token_error(message: str) -> Exception:
    return firebase_auth.RevokedIdTokenError(message)


def _user_not_found_error(uid_or_email: str) -> Exception:
    msg = f'No user record found for {uid_or_email} (USER_NOT_FOUND)'
    try:
        return firebase_auth.UserNotFoundError(msg)
    except TypeError:
        return firebase_auth.UserNotFoundError(msg, None)


def normalize_email(email: str) -> str:
    normalized = (email or '').strip().lower()
    if not normalized or len(normalized) > 254 or not _EMAIL_RE.fullmatch(normalized):
        raise SelfhostAuthError('Invalid email address')
    return normalized


def validate_password(password: str, *, min_length: int = 8) -> None:
    if not isinstance(password, str) or len(password) < min_length:
        raise SelfhostAuthError(f'Password must be at least {min_length} characters')
    if len(password.encode('utf-8')) > _MAX_PASSWORD_BYTES:
        raise SelfhostAuthError('Password exceeds maximum length')


def _email_doc_id(email_normalized: str) -> str:
    return hashlib.sha256(email_normalized.encode('utf-8')).hexdigest()


def _token_hash(secret_part: str) -> str:
    return hashlib.sha256(secret_part.encode('utf-8')).hexdigest()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode('utf-8'),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    salt_b64 = base64.urlsafe_b64encode(salt).decode('ascii')
    dk_b64 = base64.urlsafe_b64encode(dk).decode('ascii')
    return f'scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_b64}${dk_b64}'


def verify_password(password: str, encoded_hash: str) -> bool:
    if not isinstance(password, str) or not encoded_hash:
        return False
    if len(password.encode('utf-8')) > _MAX_PASSWORD_BYTES:
        return False
    parts = encoded_hash.split('$')
    if len(parts) != 6 or parts[0] != 'scrypt':
        return False
    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = base64.urlsafe_b64decode(parts[4].encode('ascii'))
        expected = base64.urlsafe_b64decode(parts[5].encode('ascii'))
    except (ValueError, TypeError):
        return False
    derived = hashlib.scrypt(password.encode('utf-8'), salt=salt, n=n, r=r, p=p, dklen=len(expected))
    return hmac.compare_digest(derived, expected)


def _dummy_password_work(password: str) -> None:
    raw = (password or '')[:128].encode('utf-8')
    hashlib.scrypt(raw, salt=_DUMMY_SCRYPT_SALT, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_SCRYPT_DKLEN)


def _now_ts() -> int:
    return int(time.time())


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _db(firestore_client: Any = None) -> Any:
    return firestore_client if firestore_client is not None else get_firestore_client()


def _user_record_from_dict(data: Mapping[str, Any]) -> SelfhostUserRecord:
    return SelfhostUserRecord(
        uid=str(data['uid']),
        email=data.get('email'),
        email_verified=bool(data.get('email_verified', True)),
        display_name=data.get('display_name'),
        photo_url=data.get('photo_url'),
        phone_number=data.get('phone_number'),
        disabled=bool(data.get('disabled', False)),
        tokens_valid_after_timestamp=int(data.get('tokens_valid_after', 0)) * 1000,
    )


def has_any_users(*, firestore_client: Any = None) -> bool:
    client = _db(firestore_client)
    coll = client.collection(USERS_COLLECTION)
    if hasattr(coll, 'limit'):
        for snap in coll.limit(1).stream():
            if getattr(snap, 'exists', True):
                return True
        return False
    for doc_ref in coll.list_documents():
        if getattr(doc_ref.get(), 'exists', False):
            return True
    return False


def get_auth_mode_info(
    *,
    environ: Optional[Mapping[str, str]] = None,
    firestore_client: Any = None,
) -> dict[str, Any]:
    env = os.environ if environ is None else environ
    cfg = load_config(env)
    users_exist = has_any_users(firestore_client=firestore_client) if cfg.enabled else False
    can_register = cfg.enabled and cfg.allow_signup and (not cfg.single_user or not users_exist)
    google_oauth_configured = bool(
        (env.get('GOOGLE_CLIENT_ID') or '').strip()
        and (env.get('GOOGLE_CLIENT_SECRET') or '').strip()
        and (env.get('BASE_API_URL') or '').strip()
    )
    return {
        'mode': 'native' if cfg.enabled else 'firebase',
        'allow_signup': cfg.allow_signup,
        'single_user': cfg.single_user,
        'has_users': users_exist,
        'can_register': can_register,
        'google_oauth_configured': google_oauth_configured,
    }


def _issue_access_token(user: Mapping[str, Any], cfg: SelfhostAuthConfig, *, now: Optional[int] = None) -> tuple[str, int]:
    issued_at = _now_ts() if now is None else int(now)
    expires_at = issued_at + cfg.access_ttl_seconds
    uid = str(user['uid'])
    payload: dict[str, Any] = {
        'sub': uid,
        'uid': uid,
        'user_id': uid,
        'email': user.get('email'),
        'name': user.get('display_name'),
        'typ': 'access',
        'ver': int(user.get('token_version', 1)),
        'iss': cfg.issuer,
        'aud': cfg.audience,
        'iat': issued_at,
        'exp': expires_at,
        'jti': secrets.token_hex(16),
    }
    token = jwt.encode(payload, cfg.jwt_secret, algorithm=_JWT_ALGORITHM)
    if isinstance(token, bytes):
        token = token.decode('ascii')
    return token, expires_at


def _issue_refresh_token(
    uid: str,
    token_version: int,
    cfg: SelfhostAuthConfig,
    *,
    family_id: Optional[str] = None,
    session_kind: str = 'primary',
    now: Optional[int] = None,
    firestore_client: Any = None,
) -> str:
    client = _db(firestore_client)
    issued_at = _now_ts() if now is None else int(now)
    expires_at = issued_at + cfg.refresh_ttl_seconds
    secret_part = secrets.token_urlsafe(32)
    token_id = _token_hash(secret_part)
    fam = family_id or uuid.uuid4().hex
    (
        client.collection(USERS_COLLECTION)
        .document(uid)
        .collection(REFRESH_TOKENS_SUBCOLLECTION)
        .document(token_id)
        .set(
            {
                'uid': uid,
                'token_version': int(token_version),
                'family_id': fam,
                'session_kind': session_kind,
                'created_at': issued_at,
                'expires_at': expires_at,
                'revoked': False,
                'revoked_at': None,
            }
        )
    )
    return f'{_REFRESH_TOKEN_PREFIX}.{uid}.{secret_part}'


def _parse_refresh_token(refresh_token: str) -> tuple[str, str]:
    if not isinstance(refresh_token, str):
        raise InvalidRefreshTokenError('Invalid refresh token')
    parts = refresh_token.strip().split('.')
    if len(parts) != 3 or parts[0] != _REFRESH_TOKEN_PREFIX:
        raise InvalidRefreshTokenError('Invalid refresh token')
    uid, secret_part = parts[1], parts[2]
    if not _UID_RE.fullmatch(uid) or len(secret_part) < 20:
        raise InvalidRefreshTokenError('Invalid refresh token')
    return uid, secret_part


def _token_bundle(
    user: Mapping[str, Any],
    cfg: SelfhostAuthConfig,
    *,
    family_id: Optional[str] = None,
    session_kind: str = 'primary',
    now: Optional[int] = None,
    firestore_client: Any = None,
) -> dict[str, Any]:
    issued_at = _now_ts() if now is None else int(now)
    access_token, exp_ts = _issue_access_token(user, cfg, now=issued_at)
    refresh_token = _issue_refresh_token(
        str(user['uid']),
        int(user.get('token_version', 1)),
        cfg,
        family_id=family_id,
        session_kind=session_kind,
        now=issued_at,
        firestore_client=firestore_client,
    )
    expires_at_iso = datetime.fromtimestamp(exp_ts, tz=timezone.utc).isoformat()
    return {
        'uid': str(user['uid']),
        'email': user.get('email'),
        'display_name': user.get('display_name'),
        'access_token': access_token,
        'id_token': access_token,
        'refresh_token': refresh_token,
        'token_type': 'bearer',
        'expires_in': cfg.access_ttl_seconds,
        'expires_at': expires_at_iso,
    }


def _acquire_single_user_lock(client: Any, uid: str, now_iso: str) -> bool:
    """Atomically claim the single-user lock; raises SignupDisabledError if occupied."""
    lock_ref = client.collection(META_COLLECTION).document(SINGLE_USER_LOCK_DOC)
    try:
        lock_ref.create({'uid': uid, 'created_at': now_iso})
        return True
    except AlreadyExists:
        snap = lock_ref.get()
        data = snap.to_dict() if getattr(snap, 'exists', False) else None
        owner_uid = data.get('uid') if isinstance(data, dict) else None
        if owner_uid:
            owner_snap = client.collection(USERS_COLLECTION).document(str(owner_uid)).get()
            if getattr(owner_snap, 'exists', False):
                raise SignupDisabledError('Single-user mode: an account already exists') from None
        # Stale lock left behind by a deleted/incomplete owner; reclaim only if no users exist.
        if has_any_users(firestore_client=client):
            raise SignupDisabledError('Single-user mode: an account already exists') from None
        lock_ref.set({'uid': uid, 'created_at': now_iso})
        return True


def _release_single_user_lock(client: Any, uid: str) -> None:
    lock_ref = client.collection(META_COLLECTION).document(SINGLE_USER_LOCK_DOC)
    snap = lock_ref.get()
    if getattr(snap, 'exists', False):
        data = snap.to_dict() or {}
        if data.get('uid') == uid:
            lock_ref.delete()


def register_user(
    email: str,
    password: str,
    *,
    display_name: Optional[str] = None,
    bypass_signup_policy: bool = False,
    environ: Optional[Mapping[str, str]] = None,
    firestore_client: Any = None,
) -> dict[str, Any]:
    cfg = load_config(environ)
    if not cfg.enabled:
        raise AuthConfigError('Native self-hosted auth is not enabled')

    normalized_email = normalize_email(email)
    validate_password(password, min_length=cfg.min_password_length)
    clean_name = (display_name or '').strip() or None

    if not bypass_signup_policy and not cfg.allow_signup:
        raise SignupDisabledError('Signups are disabled on this server')

    client = _db(firestore_client)
    uid = uuid.uuid4().hex
    now_iso = _now_iso()
    now_ts = _now_ts()

    acquired_single_lock = False
    if cfg.single_user and not bypass_signup_policy:
        if has_any_users(firestore_client=client):
            raise SignupDisabledError('Single-user mode: an account already exists')
        acquired_single_lock = _acquire_single_user_lock(client, uid, now_iso)

    email_ref = client.collection(EMAILS_COLLECTION).document(_email_doc_id(normalized_email))
    try:
        email_ref.create({'uid': uid, 'email': normalized_email, 'created_at': now_iso})
    except AlreadyExists:
        if acquired_single_lock:
            _release_single_user_lock(client, uid)
        raise EmailAlreadyExistsError('An account with this email already exists') from None

    user_doc = {
        'uid': uid,
        'email': normalized_email,
        'email_verified': True,
        'display_name': clean_name,
        'photo_url': None,
        'phone_number': None,
        'password_hash': hash_password(password),
        'disabled': False,
        'token_version': 1,
        'tokens_valid_after': 0,
        'created_at': now_iso,
        'updated_at': now_iso,
    }
    try:
        client.collection(USERS_COLLECTION).document(uid).set(user_doc)
        # Seed the standard Omi user profile doc so GET /v1/users/profile succeeds immediately.
        profile_doc: dict[str, Any] = {
            'uid': uid,
            'email': normalized_email,
            'created_at': datetime.now(timezone.utc),
        }
        if is_unlimited_selfhost(environ):
            profile_doc['subscription'] = {
                'plan': 'unlimited',
                'status': 'active',
            }
        if clean_name:
            profile_doc['name'] = clean_name
        client.collection('users').document(uid).set(profile_doc, merge=True)
    except Exception:
        email_ref.delete()
        if acquired_single_lock:
            _release_single_user_lock(client, uid)
        raise

    return _token_bundle(user_doc, cfg, now=now_ts, firestore_client=client)


def login_user(
    email: str,
    password: str,
    *,
    environ: Optional[Mapping[str, str]] = None,
    firestore_client: Any = None,
) -> dict[str, Any]:
    cfg = load_config(environ)
    if not cfg.enabled:
        raise AuthConfigError('Native self-hosted auth is not enabled')

    try:
        normalized_email = normalize_email(email)
    except SelfhostAuthError:
        _dummy_password_work(password)
        raise InvalidCredentialsError('Invalid email or password') from None

    client = _db(firestore_client)
    email_snap = client.collection(EMAILS_COLLECTION).document(_email_doc_id(normalized_email)).get()
    if not getattr(email_snap, 'exists', False):
        _dummy_password_work(password)
        raise InvalidCredentialsError('Invalid email or password')

    email_data = email_snap.to_dict() or {}
    uid = email_data.get('uid')
    if not uid:
        _dummy_password_work(password)
        raise InvalidCredentialsError('Invalid email or password')

    user_snap = client.collection(USERS_COLLECTION).document(str(uid)).get()
    if not getattr(user_snap, 'exists', False):
        _dummy_password_work(password)
        raise InvalidCredentialsError('Invalid email or password')

    user = user_snap.to_dict() or {}
    if not verify_password(password, str(user.get('password_hash') or '')):
        raise InvalidCredentialsError('Invalid email or password')

    if user.get('disabled'):
        raise AccountDisabledError('User account is disabled')

    if is_unlimited_selfhost(environ):
        try:
            profile_ref = client.collection('users').document(str(uid))
            profile_snap = profile_ref.get()
            stored_plan = ((profile_snap.to_dict() or {}).get('subscription') or {}).get('plan') if getattr(profile_snap, 'exists', False) else None
            if stored_plan != 'unlimited':
                profile_ref.set({'subscription': {'plan': 'unlimited', 'status': 'active'}}, merge=True)
        except Exception:
            pass

    return _token_bundle(user, cfg, firestore_client=client)


def issue_companion_session(
    uid: str,
    *,
    environ: Optional[Mapping[str, str]] = None,
    firestore_client: Any = None,
) -> dict[str, Any]:
    """Issue an independent rotating refresh-token family for background companion uploaders."""
    cfg = load_config(environ)
    if not cfg.enabled:
        raise AuthConfigError('Native self-hosted auth is not enabled')

    client = _db(firestore_client)
    user_snap = client.collection(USERS_COLLECTION).document(uid).get()
    if not getattr(user_snap, 'exists', False):
        raise InvalidCredentialsError('Account no longer exists')
    user = user_snap.to_dict() or {}
    if user.get('disabled'):
        raise AccountDisabledError('User account is disabled')

    return _token_bundle(
        user,
        cfg,
        session_kind='companion',
        firestore_client=client,
    )


def _prune_old_refresh_tokens(user_ref: Any, now: int) -> int:
    """Delete expired or long-revoked refresh token docs to keep the subcollection bounded."""
    tokens_coll = user_ref.collection(REFRESH_TOKENS_SUBCOLLECTION)
    pruned = 0
    for doc_ref in tokens_coll.list_documents():
        if pruned >= _REFRESH_PRUNE_BATCH_LIMIT:
            break
        try:
            snap = doc_ref.get()
            if not getattr(snap, 'exists', False):
                continue
            data = snap.to_dict() or {}
            expires_at = int(data.get('expires_at') or 0)
            revoked_at = int(data.get('revoked_at') or 0)
            if (expires_at and now >= expires_at) or (
                data.get('revoked') and revoked_at and (now - revoked_at) >= _REFRESH_PRUNE_AGE_SECONDS
            ):
                doc_ref.delete()
                pruned += 1
        except Exception:
            pass
    return pruned


def refresh_session(
    refresh_token: str,
    *,
    environ: Optional[Mapping[str, str]] = None,
    firestore_client: Any = None,
) -> dict[str, Any]:
    cfg = load_config(environ)
    if not cfg.enabled:
        raise AuthConfigError('Native self-hosted auth is not enabled')

    uid, secret_part = _parse_refresh_token(refresh_token)
    client = _db(firestore_client)
    with _REFRESH_SESSION_LOCK:
        user_snap = client.collection(USERS_COLLECTION).document(uid).get()
        if not getattr(user_snap, 'exists', False):
            raise InvalidRefreshTokenError('Invalid or expired refresh token')
        user = user_snap.to_dict() or {}
        if user.get('disabled'):
            raise AccountDisabledError('User account is disabled')

        token_id = _token_hash(secret_part)
        user_ref = client.collection(USERS_COLLECTION).document(uid)
        token_ref = user_ref.collection(REFRESH_TOKENS_SUBCOLLECTION).document(token_id)
        token_snap = token_ref.get()
        if not getattr(token_snap, 'exists', False):
            raise InvalidRefreshTokenError('Invalid or expired refresh token')

        token_data = token_snap.to_dict() or {}
        now = _now_ts()
        session_kind = str(token_data.get('session_kind') or 'primary')
        family_id = str(token_data.get('family_id') or '')

        if int(token_data.get('token_version', 0)) != int(user.get('token_version', 1)):
            raise InvalidRefreshTokenError('Refresh token has been revoked')

        if int(token_data.get('created_at', 0)) < int(user.get('tokens_valid_after', 0)):
            raise InvalidRefreshTokenError('Refresh token has been revoked')

        if family_id:
            revoked_family_snap = user_ref.collection(REVOKED_FAMILIES_SUBCOLLECTION).document(family_id).get()
            if getattr(revoked_family_snap, 'exists', False):
                raise InvalidRefreshTokenError('Refresh token has been revoked')

        if token_data.get('revoked'):
            rotated_at = token_data.get('rotated_at')
            grace_replays = int(token_data.get('grace_replays') or 0)
            if (
                rotated_at is not None
                and 0 <= (now - int(rotated_at)) <= _REFRESH_ROTATION_GRACE_SECONDS
                and grace_replays < _REFRESH_ROTATION_MAX_GRACE_REPLAYS
            ):
                token_ref.update({'grace_replays': grace_replays + 1})
                return _token_bundle(
                    user,
                    cfg,
                    family_id=family_id or uuid.uuid4().hex,
                    session_kind=session_kind,
                    now=now,
                    firestore_client=client,
                )
            if family_id:
                user_ref.collection(REVOKED_FAMILIES_SUBCOLLECTION).document(family_id).set(
                    {'family_id': family_id, 'revoked_at': now}
                )
            else:
                revoke_refresh_tokens(uid, firestore_client=client)
            raise InvalidRefreshTokenError('Refresh token has been revoked')

        if now >= int(token_data.get('expires_at', 0)):
            token_ref.update({'revoked': True, 'revoked_at': now})
            raise InvalidRefreshTokenError('Refresh token has expired')

        token_ref.update({'revoked': True, 'revoked_at': now, 'rotated_at': now, 'grace_replays': 0})
        bundle = _token_bundle(
            user,
            cfg,
            family_id=family_id or uuid.uuid4().hex,
            session_kind=session_kind,
            now=now,
            firestore_client=client,
        )
        _prune_old_refresh_tokens(user_ref, now)
        return bundle


def logout_session(
    *,
    uid: Optional[str] = None,
    refresh_token: Optional[str] = None,
    revoke_all: bool = False,
    firestore_client: Any = None,
) -> None:
    client = _db(firestore_client)
    now = _now_ts()
    if refresh_token:
        try:
            rt_uid, secret_part = _parse_refresh_token(refresh_token)
            if uid is None or rt_uid == uid:
                token_ref = (
                    client.collection(USERS_COLLECTION)
                    .document(rt_uid)
                    .collection(REFRESH_TOKENS_SUBCOLLECTION)
                    .document(_token_hash(secret_part))
                )
                snap = token_ref.get()
                if getattr(snap, 'exists', False):
                    token_ref.update({'revoked': True, 'revoked_at': now})
                if uid is None:
                    uid = rt_uid
        except InvalidRefreshTokenError:
            pass

    if revoke_all and uid:
        try:
            revoke_refresh_tokens(uid, firestore_client=client)
        except firebase_auth.UserNotFoundError:
            pass


def verify_id_token(
    token: str,
    check_revoked: bool = False,
    *,
    environ: Optional[Mapping[str, str]] = None,
    firestore_client: Any = None,
) -> dict[str, Any]:
    """Verify a native self-hosted JWT and return Firebase-shaped claims.

    Always verifies user existence, disabled state, and token revocation version
    in Kor/Postgres so deleted or revoked accounts fail closed immediately.
    """
    _ = check_revoked
    if not isinstance(token, str) or not token.strip():
        raise _invalid_id_token_error('Missing or empty token')

    try:
        cfg = load_config(environ)
    except AuthConfigError as exc:
        raise _invalid_id_token_error(str(exc), cause=exc) from exc

    if not cfg.enabled:
        raise _invalid_id_token_error('Native self-hosted auth is not enabled')

    try:
        claims = jwt.decode(
            token,
            cfg.jwt_secret,
            algorithms=[_JWT_ALGORITHM],
            issuer=cfg.issuer,
            audience=cfg.audience,
            options={'require': ['sub', 'uid', 'exp', 'iat', 'typ', 'ver']},
        )
    except jwt.ExpiredSignatureError as exc:
        raise _expired_id_token_error('Token expired', exc) from exc
    except jwt.InvalidTokenError as exc:
        raise _invalid_id_token_error(f'Invalid authorization token: {exc}', cause=exc) from exc

    if not isinstance(claims, dict):
        raise _invalid_id_token_error('Malformed token claims')

    if claims.get('typ') != 'access':
        raise _invalid_id_token_error('Wrong token type')

    uid = claims.get('uid')
    sub = claims.get('sub')
    if not isinstance(uid, str) or not uid or uid != sub:
        raise _invalid_id_token_error('Invalid token subject')

    client = _db(firestore_client)
    user_snap = client.collection(USERS_COLLECTION).document(uid).get()
    if not getattr(user_snap, 'exists', False):
        raise _revoked_id_token_error('Account no longer exists')

    user = user_snap.to_dict() or {}
    if user.get('disabled'):
        raise _revoked_id_token_error('Account is disabled')

    try:
        token_ver = int(claims.get('ver', 0))
        token_iat = int(claims.get('iat', 0))
    except (TypeError, ValueError) as exc:
        raise _invalid_id_token_error('Invalid token version or timestamp', cause=exc) from exc

    if token_ver != int(user.get('token_version', 1)):
        raise _revoked_id_token_error('Token has been revoked')

    valid_after = int(user.get('tokens_valid_after', 0))
    if valid_after and token_iat < valid_after:
        raise _revoked_id_token_error('Token has been revoked')

    return claims


def verify_access_token(
    token: str,
    *,
    environ: Optional[Mapping[str, str]] = None,
    firestore_client: Any = None,
) -> str:
    claims = verify_id_token(token, check_revoked=True, environ=environ, firestore_client=firestore_client)
    return str(claims['uid'])


def get_user(uid: str, *, firestore_client: Any = None) -> SelfhostUserRecord:
    if not uid:
        raise _user_not_found_error(uid)
    client = _db(firestore_client)
    snap = client.collection(USERS_COLLECTION).document(uid).get()
    if not getattr(snap, 'exists', False):
        raise _user_not_found_error(uid)
    return _user_record_from_dict(snap.to_dict() or {'uid': uid})


def get_user_by_email(email: str, *, firestore_client: Any = None) -> SelfhostUserRecord:
    try:
        normalized = normalize_email(email)
    except SelfhostAuthError:
        raise _user_not_found_error(email) from None
    client = _db(firestore_client)
    email_snap = client.collection(EMAILS_COLLECTION).document(_email_doc_id(normalized)).get()
    if not getattr(email_snap, 'exists', False):
        raise _user_not_found_error(email)
    uid = (email_snap.to_dict() or {}).get('uid')
    if not uid:
        raise _user_not_found_error(email)
    return get_user(str(uid), firestore_client=client)


def update_user(
    uid: str,
    *,
    display_name: Optional[str] = None,
    email: Optional[str] = None,
    password: Optional[str] = None,
    disabled: Optional[bool] = None,
    photo_url: Optional[str] = None,
    phone_number: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    firestore_client: Any = None,
) -> SelfhostUserRecord:
    client = _db(firestore_client)
    user_ref = client.collection(USERS_COLLECTION).document(uid)
    snap = user_ref.get()
    if not getattr(snap, 'exists', False):
        raise _user_not_found_error(uid)

    current = snap.to_dict() or {}
    updates: dict[str, Any] = {'updated_at': _now_iso()}

    if display_name is not None:
        updates['display_name'] = display_name.strip() or None
    if photo_url is not None:
        updates['photo_url'] = photo_url
    if phone_number is not None:
        updates['phone_number'] = phone_number
    revoke_tokens_now: Optional[int] = None
    if disabled is not None:
        updates['disabled'] = bool(disabled)
        if disabled:
            revoke_tokens_now = _now_ts()
            updates['token_version'] = int(current.get('token_version', 1)) + 1
            updates['tokens_valid_after'] = revoke_tokens_now
    if password is not None:
        cfg = load_config(environ)
        validate_password(password, min_length=cfg.min_password_length)
        revoke_tokens_now = _now_ts()
        updates['password_hash'] = hash_password(password)
        updates['token_version'] = int(current.get('token_version', 1)) + 1
        updates['tokens_valid_after'] = revoke_tokens_now

    if email is not None:
        new_email = normalize_email(email)
        old_email = current.get('email')
        if new_email != old_email:
            new_ref = client.collection(EMAILS_COLLECTION).document(_email_doc_id(new_email))
            try:
                new_ref.create({'uid': uid, 'email': new_email, 'created_at': _now_iso()})
            except AlreadyExists:
                raise EmailAlreadyExistsError('An account with this email already exists') from None
            if old_email:
                old_ref = client.collection(EMAILS_COLLECTION).document(_email_doc_id(str(old_email)))
                old_snap = old_ref.get()
                if getattr(old_snap, 'exists', False) and (old_snap.to_dict() or {}).get('uid') == uid:
                    old_ref.delete()
            updates['email'] = new_email

    user_ref.update(updates)
    if revoke_tokens_now is not None:
        _revoke_refresh_token_docs(user_ref, revoke_tokens_now)
    merged = {**current, **updates}
    return _user_record_from_dict(merged)


def _revoke_refresh_token_docs(user_ref: Any, now: int) -> None:
    tokens_coll = user_ref.collection(REFRESH_TOKENS_SUBCOLLECTION)
    for doc_ref in tokens_coll.list_documents():
        try:
            snap = doc_ref.get()
            if not getattr(snap, 'exists', False):
                continue
            data = snap.to_dict() or {}
            revoked_at = int(data.get('revoked_at') or 0)
            if data.get('revoked'):
                if revoked_at and (now - revoked_at) >= _REFRESH_PRUNE_AGE_SECONDS:
                    doc_ref.delete()
                continue
            doc_ref.update({'revoked': True, 'revoked_at': now})
        except Exception:
            pass


def change_password(
    uid: str,
    current_password: str,
    new_password: str,
    *,
    environ: Optional[Mapping[str, str]] = None,
    firestore_client: Any = None,
) -> dict[str, Any]:
    """Verify current password, rotate password hash, revoke all prior tokens, and issue fresh tokens."""
    cfg = load_config(environ)
    if not cfg.enabled:
        raise AuthConfigError('Native self-hosted auth is not enabled')

    client = _db(firestore_client)
    user_ref = client.collection(USERS_COLLECTION).document(uid)
    snap = user_ref.get()
    if not getattr(snap, 'exists', False):
        raise InvalidCredentialsError('Invalid credentials')

    user = snap.to_dict() or {}
    if user.get('disabled'):
        raise AccountDisabledError('User account is disabled')

    if not verify_password(current_password, str(user.get('password_hash') or '')):
        raise InvalidCredentialsError('Current password is incorrect')

    validate_password(new_password, min_length=cfg.min_password_length)
    now = _now_ts()
    new_version = int(user.get('token_version', 1)) + 1
    updates = {
        'password_hash': hash_password(new_password),
        'token_version': new_version,
        'tokens_valid_after': now,
        'updated_at': _now_iso(),
    }
    user_ref.update(updates)
    _revoke_refresh_token_docs(user_ref, now)
    updated_user = {**user, **updates}
    return _token_bundle(updated_user, cfg, now=now, firestore_client=client)


def reset_password_by_email(
    email: str,
    new_password: str,
    *,
    environ: Optional[Mapping[str, str]] = None,
    firestore_client: Any = None,
    redis_client: Any = _UNSET,
) -> SelfhostUserRecord:
    """Operator password reset: set a new password, revoke all tokens, and clear login rate limits."""
    cfg = load_config(environ)
    if not cfg.enabled:
        raise AuthConfigError('Native self-hosted auth is not enabled')

    normalized = normalize_email(email)
    record = get_user_by_email(normalized, firestore_client=firestore_client)
    updated = update_user(
        record.uid,
        password=new_password,
        environ=environ,
        firestore_client=firestore_client,
    )
    clear_login_email_rate_limit(normalized, redis_client=redis_client)
    return updated


def revoke_refresh_tokens(uid: str, *, firestore_client: Any = None) -> None:
    client = _db(firestore_client)
    user_ref = client.collection(USERS_COLLECTION).document(uid)
    snap = user_ref.get()
    if not getattr(snap, 'exists', False):
        raise _user_not_found_error(uid)

    current = snap.to_dict() or {}
    now = _now_ts()
    new_version = int(current.get('token_version', 1)) + 1
    user_ref.update(
        {
            'token_version': new_version,
            'tokens_valid_after': now,
            'updated_at': _now_iso(),
        }
    )
    _revoke_refresh_token_docs(user_ref, now)


def delete_user(uid: str, *, delete_profile_doc: bool = False, firestore_client: Any = None) -> None:
    client = _db(firestore_client)
    user_ref = client.collection(USERS_COLLECTION).document(uid)
    snap = user_ref.get()
    if not getattr(snap, 'exists', False):
        raise _user_not_found_error(uid)

    data = snap.to_dict() or {}
    email = data.get('email')

    # Delete all stored refresh tokens and revoked-family tombstones first.
    for doc_ref in user_ref.collection(REFRESH_TOKENS_SUBCOLLECTION).list_documents():
        doc_ref.delete()
    for doc_ref in user_ref.collection(REVOKED_FAMILIES_SUBCOLLECTION).list_documents():
        doc_ref.delete()

    # Release email index if still owned by this uid.
    if email:
        email_ref = client.collection(EMAILS_COLLECTION).document(_email_doc_id(str(email)))
        email_snap = email_ref.get()
        if getattr(email_snap, 'exists', False) and (email_snap.to_dict() or {}).get('uid') == uid:
            email_ref.delete()

    # Release single-user lock if owned by this uid.
    _release_single_user_lock(client, uid)

    user_ref.delete()

    if delete_profile_doc:
        profile_ref = client.collection('users').document(uid)
        if getattr(profile_ref.get(), 'exists', False):
            profile_ref.delete()


def ensure_bootstrap_user_if_configured(
    *,
    environ: Optional[Mapping[str, str]] = None,
    firestore_client: Any = None,
) -> Optional[str]:
    """Optionally seed an initial owner account from env vars on startup."""
    source = os.environ if environ is None else environ
    if not is_enabled(source):
        return None
    email = (source.get('OMI_AUTH_BOOTSTRAP_EMAIL') or '').strip()
    password = source.get('OMI_AUTH_BOOTSTRAP_PASSWORD') or ''
    if not email or not password:
        return None
    display_name = (source.get('OMI_AUTH_BOOTSTRAP_NAME') or '').strip() or None
    try:
        existing = get_user_by_email(email, firestore_client=firestore_client)
        return existing.uid
    except firebase_auth.UserNotFoundError:
        bundle = register_user(
            email,
            password,
            display_name=display_name,
            bypass_signup_policy=True,
            environ=source,
            firestore_client=firestore_client,
        )
        logger.info('Bootstrapped initial self-hosted auth user uid=%s', bundle['uid'])
        return str(bundle['uid'])


def install_firebase_auth_bridge(*, auth_module: Any = None) -> bool:
    """Route ``firebase_admin.auth`` calls to native self-hosted auth when enabled."""
    if not is_enabled():
        return False
    target = firebase_auth if auth_module is None else auth_module

    def _verify_id_token(id_token: str, app: Any = None, check_revoked: bool = False, clock_skew_seconds: int = 0) -> dict[str, Any]:
        _ = (app, clock_skew_seconds)
        return verify_id_token(id_token, check_revoked=check_revoked)

    def _get_user(uid: str, app: Any = None) -> SelfhostUserRecord:
        _ = app
        return get_user(uid)

    def _get_user_by_email(email: str, app: Any = None) -> SelfhostUserRecord:
        _ = app
        return get_user_by_email(email)

    def _update_user(uid: str, app: Any = None, **kwargs: Any) -> SelfhostUserRecord:
        _ = app
        return update_user(
            uid,
            display_name=kwargs.get('display_name'),
            email=kwargs.get('email'),
            password=kwargs.get('password'),
            disabled=kwargs.get('disabled'),
            photo_url=kwargs.get('photo_url'),
            phone_number=kwargs.get('phone_number'),
        )

    def _revoke_refresh_tokens(uid: str, app: Any = None) -> None:
        _ = app
        revoke_refresh_tokens(uid)

    def _delete_user(uid: str, app: Any = None) -> None:
        _ = app
        delete_user(uid)

    setattr(target, 'verify_id_token', _verify_id_token)
    setattr(target, 'get_user', _get_user)
    setattr(target, 'get_user_by_email', _get_user_by_email)
    setattr(target, 'update_user', _update_user)
    setattr(target, 'revoke_refresh_tokens', _revoke_refresh_tokens)
    setattr(target, 'delete_user', _delete_user)
    return True
