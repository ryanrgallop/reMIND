from __future__ import annotations

from datetime import datetime, timedelta, timezone
import threading
import time
from typing import Any, Literal, Optional
import uuid

from models.approval_queue import (
    AgentRingPriority,
    AgentRingReason,
    AgentRingRecord,
    AgentRingStatus,
    ApprovalDecision,
    ApprovalKind,
    ApprovalRequestRecord,
    ApprovalStatus,
    ApprovalSurface,
    DEFAULT_APPROVAL_TTL_SECONDS,
    DEFAULT_RING_TTL_SECONDS,
)

APPROVAL_REQUESTS_COLLECTION = 'approval_requests'
AGENT_RINGS_COLLECTION = 'agent_rings'

_CLAIM_LOCK = threading.Lock()


def get_firestore_client() -> Any:
    from database._client import get_firestore_client as _get_firestore_client

    return _get_firestore_client()


def _approvals_collection(uid: str, firestore_client: Any = None) -> Any:
    client = firestore_client or get_firestore_client()
    return client.collection('users').document(uid).collection(APPROVAL_REQUESTS_COLLECTION)


def _rings_collection(uid: str, firestore_client: Any = None) -> Any:
    client = firestore_client or get_firestore_client()
    return client.collection('users').document(uid).collection(AGENT_RINGS_COLLECTION)


def _coerce_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _coerce_optional_datetime(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    return _coerce_datetime(value)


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


def _doc_to_approval(uid: str, doc_id: str, data: dict[str, Any]) -> ApprovalRequestRecord:
    return ApprovalRequestRecord(
        id=str(data.get('id') or doc_id),
        uid=str(data.get('uid') or uid),
        kind=data.get('kind', 'mcp_mutation'),
        status=data.get('status', 'pending'),
        title=str(data.get('title') or ''),
        summary=str(data.get('summary') or ''),
        action_type=str(data.get('action_type') or 'action'),
        scope=data.get('scope'),
        arguments=dict(data.get('arguments') or {}),
        preview=dict(data['preview']) if isinstance(data.get('preview'), dict) else None,
        source_agent_id=data.get('source_agent_id'),
        source_agent_name=data.get('source_agent_name'),
        mcp_key_id=data.get('mcp_key_id'),
        mcp_app_id=data.get('mcp_app_id'),
        mcp_scopes=[str(s) for s in (data.get('mcp_scopes') or []) if isinstance(s, str)],
        external_approval_id=data.get('external_approval_id'),
        callback_url=data.get('callback_url'),
        chat_session_id=data.get('chat_session_id'),
        external_thread_id=data.get('external_thread_id'),
        created_at=_coerce_datetime(data.get('created_at')),
        expires_at=_coerce_datetime(data.get('expires_at')),
        resolved_at=_coerce_optional_datetime(data.get('resolved_at')),
        decision=data.get('decision'),
        decided_via=data.get('decided_via'),
        decision_note=data.get('decision_note'),
        execution_result=dict(data['execution_result']) if isinstance(data.get('execution_result'), dict) else None,
        execution_error=data.get('execution_error'),
    )


def _approval_to_doc(record: ApprovalRequestRecord) -> dict[str, Any]:
    return record.model_dump()


def _doc_to_ring(uid: str, doc_id: str, data: dict[str, Any]) -> AgentRingRecord:
    return AgentRingRecord(
        id=str(data.get('id') or doc_id),
        uid=str(data.get('uid') or uid),
        agent_id=str(data.get('agent_id') or ''),
        agent_name=str(data.get('agent_name') or 'Agent'),
        reason=data.get('reason', 'completed_work'),
        title=str(data.get('title') or ''),
        message=str(data.get('message') or ''),
        approval_id=data.get('approval_id'),
        audio_url=data.get('audio_url'),
        audio_content_type=data.get('audio_content_type'),
        chat_session_id=data.get('chat_session_id'),
        message_id=data.get('message_id'),
        reply_text=data.get('reply_text'),
        source_device=data.get('source_device') if data.get('source_device') in ('watch', 'phone') else None,
        priority=data.get('priority', 'normal'),
        status=data.get('status', 'pending'),
        created_at=_coerce_datetime(data.get('created_at')),
        expires_at=_coerce_datetime(data.get('expires_at')),
        acked_at=_coerce_optional_datetime(data.get('acked_at')),
    )


def create_approval_request(
    uid: str,
    *,
    kind: ApprovalKind,
    title: str,
    summary: str,
    action_type: str,
    scope: Optional[str] = None,
    arguments: Optional[dict[str, Any]] = None,
    preview: Optional[dict[str, Any]] = None,
    source_agent_id: Optional[str] = None,
    source_agent_name: Optional[str] = None,
    mcp_key_id: Optional[str] = None,
    mcp_app_id: Optional[str] = None,
    mcp_scopes: Optional[list[str]] = None,
    external_approval_id: Optional[str] = None,
    callback_url: Optional[str] = None,
    chat_session_id: Optional[str] = None,
    external_thread_id: Optional[str] = None,
    ttl_seconds: int = DEFAULT_APPROVAL_TTL_SECONDS,
    now: Optional[datetime] = None,
    firestore_client: Any = None,
) -> ApprovalRequestRecord:
    created_at = now or datetime.now(timezone.utc)
    expires_at = created_at + timedelta(seconds=max(30, min(int(ttl_seconds), 3600)))
    approval_id = str(uuid.uuid4())
    record = ApprovalRequestRecord(
        id=approval_id,
        uid=uid,
        kind=kind,
        status='pending',
        title=title.strip()[:140],
        summary=summary.strip()[:600],
        action_type=action_type.strip()[:120],
        scope=scope,
        arguments=dict(arguments or {}),
        preview=dict(preview) if isinstance(preview, dict) else None,
        source_agent_id=source_agent_id,
        source_agent_name=source_agent_name,
        mcp_key_id=mcp_key_id,
        mcp_app_id=mcp_app_id,
        mcp_scopes=list(mcp_scopes or []),
        external_approval_id=external_approval_id,
        callback_url=callback_url,
        chat_session_id=chat_session_id,
        external_thread_id=external_thread_id,
        created_at=created_at,
        expires_at=expires_at,
    )
    _approvals_collection(uid, firestore_client).document(approval_id).set(_approval_to_doc(record))
    return record


def get_approval_request(
    uid: str,
    approval_id: str,
    *,
    now: Optional[datetime] = None,
    firestore_client: Any = None,
) -> Optional[ApprovalRequestRecord]:
    col = _approvals_collection(uid, firestore_client)
    snap = col.document(approval_id).get()
    if not getattr(snap, 'exists', False):
        return None
    data = snap.to_dict()
    if not isinstance(data, dict):
        return None
    record = _doc_to_approval(uid, snap.id, data)
    current = now or datetime.now(timezone.utc)
    if record.status == 'pending' and current >= record.expires_at:
        record = record.model_copy(update={'status': 'expired', 'resolved_at': current})
        col.document(record.id).set({'status': 'expired', 'resolved_at': current}, merge=True)
    return record


def list_approval_requests(
    uid: str,
    *,
    status: Optional[ApprovalStatus] = 'pending',
    limit: int = 50,
    now: Optional[datetime] = None,
    firestore_client: Any = None,
) -> list[ApprovalRequestRecord]:
    col = _approvals_collection(uid, firestore_client)
    current = now or datetime.now(timezone.utc)
    records: list[ApprovalRequestRecord] = []
    for doc_id, data in _iter_docs(col):
        record = _doc_to_approval(uid, doc_id, data)
        if record.status == 'pending' and current >= record.expires_at:
            record = record.model_copy(update={'status': 'expired', 'resolved_at': current})
            col.document(record.id).set({'status': 'expired', 'resolved_at': current}, merge=True)
        if status is not None and record.status != status:
            continue
        records.append(record)
    records.sort(key=lambda item: (item.created_at, item.id), reverse=True)
    return records[: max(1, min(limit, 200))]


def _acquire_claim_redis_lock(uid: str, approval_id: str) -> Optional[tuple[Any, str, str]]:
    try:
        import database.redis_db as redis_db

        redis_client = getattr(redis_db, 'r', None)
    except Exception:
        return None
    if redis_client is None:
        return None
    lock_key = f'approval_claim_lock:{uid}:{approval_id}'
    token = uuid.uuid4().hex
    deadline = time.monotonic() + 5.0
    try:
        while time.monotonic() < deadline:
            if redis_client.set(lock_key, token, nx=True, ex=10):
                return redis_client, lock_key, token
            time.sleep(0.02)
    except Exception:
        return None
    return None


_RELEASE_LOCK_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
)


def _release_claim_redis_lock(handle: Optional[tuple[Any, str, str]]) -> None:
    if handle is None:
        return
    redis_client, lock_key, token = handle
    try:
        eval_fn = getattr(redis_client, 'eval', None)
        if callable(eval_fn):
            eval_fn(_RELEASE_LOCK_LUA, 1, lock_key, token)
            return
        if redis_client.get(lock_key) in (token, token.encode('utf-8')):
            redis_client.delete(lock_key)
    except Exception:
        pass


def claim_approval_decision(
    uid: str,
    approval_id: str,
    *,
    decision: ApprovalDecision,
    decided_via: ApprovalSurface,
    note: Optional[str] = None,
    now: Optional[datetime] = None,
    firestore_client: Any = None,
) -> tuple[Optional[ApprovalRequestRecord], Optional[str]]:
    """Atomically claim a pending approval so allow_once can never execute twice."""
    current = now or datetime.now(timezone.utc)
    redis_handle = _acquire_claim_redis_lock(uid, approval_id)
    try:
        with _CLAIM_LOCK:
            col = _approvals_collection(uid, firestore_client)
            snap = col.document(approval_id).get()
            if not getattr(snap, 'exists', False):
                return None, 'not_found'
            data = snap.to_dict()
            if not isinstance(data, dict):
                return None, 'not_found'
            record = _doc_to_approval(uid, snap.id, data)
            if record.status == 'pending' and current >= record.expires_at:
                col.document(record.id).set({'status': 'expired', 'resolved_at': current}, merge=True)
                return record.model_copy(update={'status': 'expired', 'resolved_at': current}), 'expired'
            if record.status != 'pending':
                return record, 'already_resolved'

            next_status: ApprovalStatus = 'approved' if decision == 'allow_once' else 'denied'
            claimed = record.model_copy(
                update={
                    'status': next_status,
                    'decision': decision,
                    'decided_via': decided_via,
                    'decision_note': note,
                    'resolved_at': current,
                }
            )
            col.document(record.id).set(_approval_to_doc(claimed))
            return claimed, None
    finally:
        _release_claim_redis_lock(redis_handle)


def update_approval_outcome(
    uid: str,
    approval_id: str,
    *,
    status: ApprovalStatus,
    execution_result: Optional[dict[str, Any]] = None,
    execution_error: Optional[str] = None,
    firestore_client: Any = None,
) -> Optional[ApprovalRequestRecord]:
    col = _approvals_collection(uid, firestore_client)
    snap = col.document(approval_id).get()
    if not getattr(snap, 'exists', False):
        return None
    data = snap.to_dict()
    if not isinstance(data, dict):
        return None
    record = _doc_to_approval(uid, snap.id, data).model_copy(
        update={
            'status': status,
            'execution_result': execution_result,
            'execution_error': execution_error,
        }
    )
    col.document(approval_id).set(_approval_to_doc(record))
    return record


def create_agent_ring(
    uid: str,
    *,
    agent_id: str,
    agent_name: str,
    reason: AgentRingReason,
    title: str,
    message: str,
    approval_id: Optional[str] = None,
    audio_url: Optional[str] = None,
    audio_content_type: Optional[str] = None,
    chat_session_id: Optional[str] = None,
    message_id: Optional[str] = None,
    reply_text: Optional[str] = None,
    source_device: Optional[str] = None,
    priority: AgentRingPriority = 'normal',
    ttl_seconds: int = DEFAULT_RING_TTL_SECONDS,
    now: Optional[datetime] = None,
    firestore_client: Any = None,
) -> AgentRingRecord:
    created_at = now or datetime.now(timezone.utc)
    expires_at = created_at + timedelta(seconds=max(60, min(int(ttl_seconds), 7200)))
    ring_id = str(uuid.uuid4())
    record = AgentRingRecord(
        id=ring_id,
        uid=uid,
        agent_id=agent_id,
        agent_name=agent_name.strip()[:80] or 'Agent',
        reason=reason,
        title=title.strip()[:120],
        message=message.strip()[:400],
        approval_id=approval_id,
        audio_url=audio_url.strip()[:512] if isinstance(audio_url, str) and audio_url.strip() else None,
        audio_content_type=(
            audio_content_type.strip()[:80]
            if isinstance(audio_content_type, str) and audio_content_type.strip()
            else None
        ),
        chat_session_id=(
            chat_session_id.strip()[:120] if isinstance(chat_session_id, str) and chat_session_id.strip() else None
        ),
        message_id=message_id.strip()[:120] if isinstance(message_id, str) and message_id.strip() else None,
        reply_text=reply_text.strip()[:600] if isinstance(reply_text, str) and reply_text.strip() else None,
        source_device=source_device if source_device in ('watch', 'phone') else None,
        priority=priority,
        status='pending',
        created_at=created_at,
        expires_at=expires_at,
    )
    _rings_collection(uid, firestore_client).document(ring_id).set(record.model_dump())
    return record


def list_agent_rings(
    uid: str,
    *,
    status: Optional[AgentRingStatus] = 'pending',
    limit: int = 20,
    now: Optional[datetime] = None,
    firestore_client: Any = None,
) -> list[AgentRingRecord]:
    col = _rings_collection(uid, firestore_client)
    current = now or datetime.now(timezone.utc)
    records: list[AgentRingRecord] = []
    for doc_id, data in _iter_docs(col):
        record = _doc_to_ring(uid, doc_id, data)
        if record.status == 'pending' and current >= record.expires_at:
            record = record.model_copy(update={'status': 'expired'})
            col.document(record.id).set({'status': 'expired'}, merge=True)
        if status is not None and record.status != status:
            continue
        records.append(record)
    records.sort(key=lambda item: (item.created_at, item.id), reverse=True)
    return records[: max(1, min(limit, 100))]


def ack_agent_ring(
    uid: str,
    ring_id: str,
    *,
    status: Literal['acked', 'dismissed'] = 'acked',
    now: Optional[datetime] = None,
    firestore_client: Any = None,
) -> Optional[AgentRingRecord]:
    col = _rings_collection(uid, firestore_client)
    snap = col.document(ring_id).get()
    if not getattr(snap, 'exists', False):
        return None
    data = snap.to_dict()
    if not isinstance(data, dict):
        return None
    current = now or datetime.now(timezone.utc)
    record = _doc_to_ring(uid, snap.id, data).model_copy(update={'status': status, 'acked_at': current})
    col.document(ring_id).set(record.model_dump())
    return record


def resolve_rings_for_approval(
    uid: str,
    approval_id: str,
    *,
    status: Literal['acked', 'dismissed'],
    now: Optional[datetime] = None,
    firestore_client: Any = None,
) -> int:
    col = _rings_collection(uid, firestore_client)
    current = now or datetime.now(timezone.utc)
    updated = 0
    for doc_id, data in _iter_docs(col):
        if data.get('approval_id') == approval_id and data.get('status') == 'pending':
            col.document(doc_id).set({'status': status, 'acked_at': current}, merge=True)
            updated += 1
    return updated


def delete_all_user_approvals_and_rings(uid: str, *, firestore_client: Any = None) -> int:
    deleted = 0
    for col in (_approvals_collection(uid, firestore_client), _rings_collection(uid, firestore_client)):
        for doc_id, _data in _iter_docs(col):
            try:
                col.document(doc_id).delete()
                deleted += 1
            except Exception:
                pass
    return deleted
