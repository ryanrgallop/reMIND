from __future__ import annotations

import base64
from datetime import datetime, timezone
import logging
import os
import re
from typing import Any, Optional
import uuid

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from models.external_agent import (
    ExternalAgentCreate,
    ExternalAgentRecord,
    ExternalAgentUpdate,
)

logger = logging.getLogger(__name__)


def get_firestore_client() -> Any:
    from database._client import get_firestore_client as _get_firestore_client

    return _get_firestore_client()

EXTERNAL_AGENTS_COLLECTION = 'external_agents'
_ENC_PREFIX = 'enc:v1:'
_HKDF_INFO = b'external-agent-auth-header-v1'
_HEADER_NAME_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_-]*$')


class ExternalAgentCryptoError(RuntimeError):
    """Raised when ENCRYPTION_SECRET is invalid or stored ciphertext fails authentication."""


def _master_secret_bytes() -> bytes:
    raw = os.getenv('ENCRYPTION_SECRET', '')
    secret = raw.encode('utf-8')
    if not secret or len(secret) < 32 or raw.strip().lower().startswith(('change-me', 'changeme')):
        raise ExternalAgentCryptoError(
            'ENCRYPTION_SECRET must be set to a non-placeholder secret of at least 32 bytes'
        )
    return secret


def _derive_user_key(uid: str) -> bytes:
    if not uid:
        raise ExternalAgentCryptoError('uid is required to derive encryption key')
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=uid.encode('utf-8'),
        info=_HKDF_INFO,
    )
    return hkdf.derive(_master_secret_bytes())


def encrypt_auth_header(plaintext: Optional[str], uid: str) -> Optional[str]:
    if plaintext is None:
        return None
    cleaned = plaintext.strip()
    if not cleaned:
        return None
    key = _derive_user_key(uid)
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, cleaned.encode('utf-8'), None)
    token = base64.b64encode(nonce + ciphertext).decode('ascii')
    return f'{_ENC_PREFIX}{token}'


def decrypt_auth_header(encrypted_value: Optional[str], uid: str) -> Optional[str]:
    if not encrypted_value:
        return None
    if not encrypted_value.startswith(_ENC_PREFIX):
        raise ExternalAgentCryptoError('Stored external agent auth header has an unsupported format')
    encoded = encrypted_value[len(_ENC_PREFIX) :]
    try:
        payload = base64.b64decode(encoded.encode('ascii'), validate=True)
        if len(payload) <= 12:
            raise ValueError('ciphertext payload too short')
        nonce = payload[:12]
        ciphertext = payload[12:]
        plaintext = AESGCM(_derive_user_key(uid)).decrypt(nonce, ciphertext, None)
        return plaintext.decode('utf-8')
    except ExternalAgentCryptoError:
        raise
    except Exception as exc:
        raise ExternalAgentCryptoError('Failed to decrypt external agent auth header') from exc


def parse_auth_header(raw_header: Optional[str]) -> dict[str, str]:
    """Parse a decrypted auth header into an outbound HTTP headers dict."""
    if not raw_header:
        return {}
    cleaned = raw_header.strip()
    if not cleaned:
        return {}
    if '\r' in cleaned or '\n' in cleaned:
        raise ExternalAgentCryptoError('Decrypted auth header contains invalid control characters')
    if ':' in cleaned:
        name, value = cleaned.split(':', 1)
        name = name.strip()
        value = value.strip()
        if _HEADER_NAME_RE.match(name) and value:
            return {name: value}
    return {'Authorization': cleaned}


def get_decrypted_auth_headers(uid: str, record: ExternalAgentRecord) -> dict[str, str]:
    if not record.auth_header_encrypted:
        return {}
    raw = decrypt_auth_header(record.auth_header_encrypted, uid)
    return parse_auth_header(raw)


def _collection(uid: str, firestore_client: Any = None) -> Any:
    client = firestore_client or get_firestore_client()
    return client.collection('users').document(uid).collection(EXTERNAL_AGENTS_COLLECTION)


def _coerce_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed
    return datetime.now(timezone.utc)


def _doc_to_record(doc_id: str, data: dict[str, Any]) -> ExternalAgentRecord:
    return ExternalAgentRecord(
        id=str(data.get('id') or doc_id),
        name=str(data['name']),
        adapter=data.get('adapter', 'openai'),
        endpoint_url=str(data['endpoint_url']),
        auth_header_encrypted=data.get('auth_header_encrypted'),
        model=data.get('model'),
        is_default=bool(data.get('is_default', False)),
        thread_mode=data.get('thread_mode', 'main'),
        avatar_override_url=data.get('avatar_override_url'),
        voice_override_id=data.get('voice_override_id'),
        created_at=_coerce_datetime(data.get('created_at')),
        updated_at=_coerce_datetime(data.get('updated_at')),
    )


def _record_to_doc(record: ExternalAgentRecord) -> dict[str, Any]:
    return {
        'id': record.id,
        'name': record.name,
        'adapter': record.adapter,
        'endpoint_url': record.endpoint_url,
        'auth_header_encrypted': record.auth_header_encrypted,
        'model': record.model,
        'is_default': record.is_default,
        'thread_mode': record.thread_mode,
        'avatar_override_url': record.avatar_override_url,
        'voice_override_id': record.voice_override_id,
        'created_at': record.created_at,
        'updated_at': record.updated_at,
    }


def _iter_docs(collection: Any) -> list[tuple[str, dict[str, Any]]]:
    docs: list[tuple[str, dict[str, Any]]] = []
    if hasattr(collection, 'stream'):
        for snap in collection.stream():
            if getattr(snap, 'exists', True):
                data = snap.to_dict()
                if isinstance(data, dict):
                    docs.append((snap.id, data))
        return docs
    for doc_ref in collection.list_documents():
        snap = doc_ref.get()
        if getattr(snap, 'exists', False):
            data = snap.to_dict()
            if isinstance(data, dict):
                docs.append((snap.id, data))
    return docs


def _clear_other_defaults(
    uid: str,
    *,
    keep_agent_id: str,
    now: datetime,
    firestore_client: Any = None,
) -> None:
    col = _collection(uid, firestore_client)
    for doc_id, data in _iter_docs(col):
        if doc_id == keep_agent_id:
            continue
        if data.get('is_default'):
            col.document(doc_id).set({'is_default': False, 'updated_at': now}, merge=True)


def list_external_agents(uid: str, *, firestore_client: Any = None) -> list[ExternalAgentRecord]:
    col = _collection(uid, firestore_client)
    records = [_doc_to_record(doc_id, data) for doc_id, data in _iter_docs(col)]
    records.sort(key=lambda item: (item.created_at, item.id))
    return records


def get_external_agent(uid: str, agent_id: str, *, firestore_client: Any = None) -> Optional[ExternalAgentRecord]:
    snap = _collection(uid, firestore_client).document(agent_id).get()
    if not getattr(snap, 'exists', False):
        return None
    data = snap.to_dict()
    if not isinstance(data, dict):
        return None
    return _doc_to_record(snap.id, data)


def get_default_external_agent(uid: str, *, firestore_client: Any = None) -> Optional[ExternalAgentRecord]:
    for record in list_external_agents(uid, firestore_client=firestore_client):
        if record.is_default:
            return record
    return None


def create_external_agent(
    uid: str,
    payload: ExternalAgentCreate,
    *,
    firestore_client: Any = None,
) -> ExternalAgentRecord:
    now = datetime.now(timezone.utc)
    agent_id = str(uuid.uuid4())
    encrypted_header = encrypt_auth_header(payload.auth_header, uid) if payload.auth_header else None
    record = ExternalAgentRecord(
        id=agent_id,
        name=payload.name,
        adapter=payload.adapter,
        endpoint_url=payload.endpoint_url,
        auth_header_encrypted=encrypted_header,
        model=payload.model,
        is_default=payload.is_default,
        thread_mode=payload.thread_mode,
        avatar_override_url=payload.avatar_override_url,
        voice_override_id=payload.voice_override_id,
        created_at=now,
        updated_at=now,
    )
    if record.is_default:
        _clear_other_defaults(uid, keep_agent_id=agent_id, now=now, firestore_client=firestore_client)
    _collection(uid, firestore_client).document(agent_id).set(_record_to_doc(record))
    return record


def update_external_agent(
    uid: str,
    agent_id: str,
    payload: ExternalAgentUpdate,
    *,
    firestore_client: Any = None,
) -> Optional[ExternalAgentRecord]:
    existing = get_external_agent(uid, agent_id, firestore_client=firestore_client)
    if existing is None:
        return None

    fields_set = payload.model_fields_set
    now = datetime.now(timezone.utc)

    auth_header_encrypted = existing.auth_header_encrypted
    if payload.clear_auth_header:
        auth_header_encrypted = None
    elif 'auth_header' in fields_set:
        if payload.auth_header is None or payload.auth_header == '':
            auth_header_encrypted = None
        else:
            auth_header_encrypted = encrypt_auth_header(payload.auth_header, uid)

    updated = ExternalAgentRecord(
        id=existing.id,
        name=payload.name if ('name' in fields_set and payload.name is not None) else existing.name,
        adapter=payload.adapter if ('adapter' in fields_set and payload.adapter is not None) else existing.adapter,
        endpoint_url=(
            payload.endpoint_url
            if ('endpoint_url' in fields_set and payload.endpoint_url is not None)
            else existing.endpoint_url
        ),
        auth_header_encrypted=auth_header_encrypted,
        model=payload.model if 'model' in fields_set else existing.model,
        is_default=payload.is_default if ('is_default' in fields_set and payload.is_default is not None) else existing.is_default,
        thread_mode=(
            payload.thread_mode
            if ('thread_mode' in fields_set and payload.thread_mode is not None)
            else existing.thread_mode
        ),
        avatar_override_url=(
            payload.avatar_override_url if 'avatar_override_url' in fields_set else existing.avatar_override_url
        ),
        voice_override_id=payload.voice_override_id if 'voice_override_id' in fields_set else existing.voice_override_id,
        created_at=existing.created_at,
        updated_at=now,
    )

    if updated.is_default:
        _clear_other_defaults(uid, keep_agent_id=agent_id, now=now, firestore_client=firestore_client)

    _collection(uid, firestore_client).document(agent_id).set(_record_to_doc(updated))
    return updated


def delete_external_agent(uid: str, agent_id: str, *, firestore_client: Any = None) -> bool:
    doc_ref = _collection(uid, firestore_client).document(agent_id)
    snap = doc_ref.get()
    if not getattr(snap, 'exists', False):
        return False
    doc_ref.delete()
    return True


def delete_all_user_external_agents(uid: str, *, firestore_client: Any = None) -> int:
    col = _collection(uid, firestore_client)
    deleted = 0
    for doc_id, _data in _iter_docs(col):
        try:
            col.document(doc_id).delete()
            deleted += 1
        except Exception:
            pass
    return deleted
