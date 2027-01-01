from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Mapping, Optional

import database.approval_queue as approval_queue_db
import database.external_agents as external_agents_db
import database.mcp_api_key as mcp_api_key_db
from utils.executors import db_executor, run_blocking
from utils.mcp_scopes import has_mcp_scope, normalize_mcp_scopes
from models.approval_queue import (
    AgentRingPriority,
    AgentRingReason,
    AgentRingRecord,
    ApprovalDecision,
    ApprovalRequestRecord,
    ApprovalSurface,
    DEFAULT_APPROVAL_TTL_SECONDS,
    DEFAULT_RING_TTL_SECONDS,
)
from models.external_agent import ExternalAgentRecord
from utils.external_agents import create_external_agent_adapter, safe_error_for_chat
from utils.mcp_memories import McpVerifiedAuth, build_mcp_default_memory_read_context
from utils.mcp_scopes import has_mcp_scope
from utils.mcp_server.errors import ToolExecutionError
from utils.mcp_server.registry import ToolSpec, execute_tool

logger = logging.getLogger(__name__)

_WATCH_INBOX_SUBSCRIBERS_LOCK = threading.Lock()
_MAX_WATCH_INBOX_SUBSCRIBERS_PER_USER = 4
_WATCH_INBOX_EVICTED_EVENT = '__evicted__'
_WATCH_INBOX_SUBSCRIBERS: dict[str, list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]]] = {}


def _enqueue_watch_inbox_event(
    loop: asyncio.AbstractEventLoop,
    queue: asyncio.Queue[str],
    event_kind: str,
) -> bool:
    if loop.is_closed():
        return False

    def _enqueue(q: asyncio.Queue[str] = queue, kind: str = event_kind) -> None:
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            q.put_nowait(kind)
        except asyncio.QueueFull:
            pass

    try:
        loop.call_soon_threadsafe(_enqueue)
        return True
    except RuntimeError:
        return False


def subscribe_watch_inbox(uid: str) -> tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]:
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str] = asyncio.Queue(maxsize=16)
    entry = (loop, queue)
    evicted: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]] = []
    with _WATCH_INBOX_SUBSCRIBERS_LOCK:
        subs = _WATCH_INBOX_SUBSCRIBERS.setdefault(uid, [])
        while len(subs) >= _MAX_WATCH_INBOX_SUBSCRIBERS_PER_USER:
            evicted.append(subs.pop(0))
        subs.append(entry)
    for old_loop, old_queue in evicted:
        _enqueue_watch_inbox_event(old_loop, old_queue, _WATCH_INBOX_EVICTED_EVENT)
    return entry


def unsubscribe_watch_inbox(uid: str, entry: tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]) -> None:
    with _WATCH_INBOX_SUBSCRIBERS_LOCK:
        subs = _WATCH_INBOX_SUBSCRIBERS.get(uid)
        if not subs:
            return
        try:
            subs.remove(entry)
        except ValueError:
            pass
        if not subs:
            _WATCH_INBOX_SUBSCRIBERS.pop(uid, None)


def notify_watch_inbox_changed(uid: str, event_kind: str = 'inbox') -> int:
    with _WATCH_INBOX_SUBSCRIBERS_LOCK:
        subs = list(_WATCH_INBOX_SUBSCRIBERS.get(uid) or ())
    notified = 0
    for loop, queue in subs:
        if _enqueue_watch_inbox_event(loop, queue, event_kind):
            notified += 1
    return notified


def _is_truthy_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {'true', '1', 'yes'}
    return False


def approval_scope_for_mcp_tool(
    spec: Optional[ToolSpec],
    approval_required_scopes: Optional[list[str]],
    arguments: Optional[Mapping[str, Any]] = None,
) -> Optional[str]:
    """Return the gated scope if this MCP tool call must enqueue for approval, else None."""
    if spec is None or spec.write_operation == 'none' or not approval_required_scopes:
        return None
    if isinstance(arguments, Mapping) and _is_truthy_flag(arguments.get('dry_run')):
        return None
    if (
        spec.name == 'assign_speaker'
        and isinstance(arguments, Mapping)
        and _is_truthy_flag(arguments.get('use_for_speech_training'))
        and has_mcp_scope(approval_required_scopes, 'speakers.train')
    ):
        return 'speakers.train'
    if has_mcp_scope(approval_required_scopes, spec.scope, granular_scope=spec.granular_scope):
        return spec.granular_scope or spec.scope
    return None


def _compact_value(value: Any, *, max_len: int = 80) -> str:
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        cleaned = ' '.join(value.split())
        return cleaned if len(cleaned) <= max_len else cleaned[: max_len - 3].rstrip() + '...'
    if isinstance(value, list):
        return f'[{len(value)} items]'
    if isinstance(value, dict):
        return f'{{{len(value)} fields}}'
    return str(value)[:max_len]


def describe_mcp_proposal(
    spec: ToolSpec,
    arguments: Mapping[str, Any],
    would_apply: Optional[Mapping[str, Any]] = None,
) -> tuple[str, str]:
    """Build a concise watch-ready title and exact proposed action summary."""
    title = spec.title or spec.name.replace('_', ' ').title()
    parts: list[str] = []
    source = would_apply if isinstance(would_apply, Mapping) and would_apply else arguments
    for key, val in source.items():
        if key in ('operation', 'dry_run') or val is None or val == '' or val == []:
            continue
        parts.append(f'{key}: {_compact_value(val)}')
        if len(parts) >= 4:
            break
    summary = f"{spec.name}({', '.join(parts)})" if parts else spec.name
    return title[:140], summary[:600]


def send_proactive_ring_push_best_effort(
    uid: str,
    ring: AgentRingRecord,
) -> bool:
    """Best-effort FCM alert for proactive agent rings; never fails self-hosted stacks without FCM."""
    try:
        from utils import notifications as notification_utils

        data: dict[str, Any] = {
            'type': 'codec_ring',
            'push_type': 'codec_ring',
            'ring_id': ring.id,
            'agent_id': ring.agent_id,
            'agent_name': ring.agent_name,
            'reason': ring.reason,
            'priority': ring.priority,
            'title': ring.title,
            'message': ring.message,
        }
        if ring.approval_id:
            data['approval_id'] = ring.approval_id
        if ring.audio_url:
            data['audio_url'] = ring.audio_url
        if ring.audio_content_type:
            data['audio_content_type'] = ring.audio_content_type
        if ring.chat_session_id:
            data['chat_session_id'] = ring.chat_session_id
        if ring.message_id:
            data['message_id'] = ring.message_id
        if ring.reply_text:
            data['reply_text'] = ring.reply_text
        sent = notification_utils.send_notification_result(
            uid,
            f'{ring.agent_name}: {ring.title}',
            ring.message,
            data=data,
        )
        return bool(sent and sent > 0)
    except Exception as exc:
        logger.debug('Proactive ring push skipped for uid=%s ring=%s: %s', uid, ring.id, type(exc).__name__)
        return False


def create_and_notify_ring(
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
    firestore_client: Any = None,
) -> AgentRingRecord:
    ring = approval_queue_db.create_agent_ring(
        uid,
        agent_id=agent_id,
        agent_name=agent_name,
        reason=reason,
        title=title,
        message=message,
        approval_id=approval_id,
        audio_url=audio_url,
        audio_content_type=audio_content_type,
        chat_session_id=chat_session_id,
        message_id=message_id,
        reply_text=reply_text,
        source_device=source_device,
        priority=priority,
        ttl_seconds=ttl_seconds,
        firestore_client=firestore_client,
    )
    send_proactive_ring_push_best_effort(uid, ring)
    notify_watch_inbox_changed(uid, 'ring')
    return ring


def enqueue_mcp_mutation_approval(
    uid: str,
    spec: ToolSpec,
    arguments: Mapping[str, Any],
    *,
    gated_scope: str,
    mcp_scopes: list[str],
    mcp_key_id: Optional[str] = None,
    mcp_app_id: Optional[str] = None,
    memory_context: Any = None,
    source_agent_name: Optional[str] = None,
    ttl_seconds: int = DEFAULT_APPROVAL_TTL_SECONDS,
    firestore_client: Any = None,
) -> tuple[ApprovalRequestRecord, AgentRingRecord]:
    """Validate an MCP mutation via dry_run, enqueue a pending approval, and ring the watch."""
    replay_args = {k: v for k, v in arguments.items() if k != 'dry_run'}
    dry_result = execute_tool(uid, spec.name, {**replay_args, 'dry_run': True}, auth_context=memory_context)
    would_apply = dry_result.get('would_apply') if isinstance(dry_result, dict) else None
    if not isinstance(would_apply, dict):
        would_apply = {'operation': spec.name, **replay_args}

    title, summary = describe_mcp_proposal(spec, replay_args, would_apply)
    agent_label = source_agent_name or 'MCP Agent'
    record = approval_queue_db.create_approval_request(
        uid,
        kind='mcp_mutation',
        title=title,
        summary=summary,
        action_type=spec.name,
        scope=gated_scope,
        arguments=replay_args,
        preview=would_apply,
        source_agent_id=None,
        source_agent_name=agent_label,
        mcp_key_id=mcp_key_id,
        mcp_app_id=mcp_app_id,
        mcp_scopes=list(mcp_scopes),
        ttl_seconds=ttl_seconds,
        firestore_client=firestore_client,
    )
    ring = create_and_notify_ring(
        uid,
        agent_id=mcp_key_id or 'mcp',
        agent_name=agent_label,
        reason='approval_pending',
        title=title,
        message=summary,
        approval_id=record.id,
        priority='urgent',
        ttl_seconds=ttl_seconds,
        firestore_client=firestore_client,
    )
    return record, ring


def enqueue_external_agent_approval(
    uid: str,
    agent: ExternalAgentRecord,
    *,
    title: str,
    summary: str,
    action_type: str = 'agent_action',
    arguments: Optional[dict[str, Any]] = None,
    external_approval_id: Optional[str] = None,
    callback_url: Optional[str] = None,
    chat_session_id: Optional[str] = None,
    external_thread_id: Optional[str] = None,
    ttl_seconds: int = DEFAULT_APPROVAL_TTL_SECONDS,
    ring_watch: bool = True,
    firestore_client: Any = None,
) -> tuple[ApprovalRequestRecord, Optional[AgentRingRecord]]:
    record = approval_queue_db.create_approval_request(
        uid,
        kind='external_agent',
        title=title,
        summary=summary,
        action_type=action_type,
        scope=None,
        arguments=dict(arguments or {}),
        preview=None,
        source_agent_id=agent.id,
        source_agent_name=agent.name,
        external_approval_id=external_approval_id,
        callback_url=callback_url,
        chat_session_id=chat_session_id,
        external_thread_id=external_thread_id,
        ttl_seconds=ttl_seconds,
        firestore_client=firestore_client,
    )
    ring: Optional[AgentRingRecord] = None
    if ring_watch:
        ring = create_and_notify_ring(
            uid,
            agent_id=agent.id,
            agent_name=agent.name,
            reason='approval_pending',
            title=record.title,
            message=record.summary,
            approval_id=record.id,
            priority='urgent',
            ttl_seconds=ttl_seconds,
            firestore_client=firestore_client,
        )
    else:
        notify_watch_inbox_changed(uid, 'approval')
    return record, ring


def _rebuild_mcp_memory_context(record: ApprovalRequestRecord):
    verified = McpVerifiedAuth(
        uid=record.uid,
        app_id=record.mcp_app_id or 'mcp-api',
        key_id=record.mcp_key_id or 'approval-replay',
        scopes=tuple(record.mcp_scopes),
    )
    return build_mcp_default_memory_read_context(verified)


def _verify_mcp_key_active_for_approval(
    uid: str,
    record: ApprovalRequestRecord,
    firestore_client: Any = None,
) -> Optional[str]:
    if not record.mcp_key_id:
        return None
    db = firestore_client or mcp_api_key_db._db()
    snap = db.collection('users').document(uid).collection('mcp_api_keys').document(record.mcp_key_id).get()
    if not getattr(snap, 'exists', False):
        return 'MCP API key has been revoked or deleted.'
    data = snap.to_dict() if hasattr(snap, 'to_dict') else None
    if not isinstance(data, dict):
        return 'MCP API key record is invalid.'
    current_scopes = normalize_mcp_scopes(data.get('scopes'), explicit_scopes=True)
    if record.scope and not has_mcp_scope(current_scopes, record.scope):
        return f"MCP API key no longer grants required scope '{record.scope}'."
    return None


async def resolve_approval_decision(
    uid: str,
    approval_id: str,
    *,
    decision: ApprovalDecision,
    decided_via: ApprovalSurface,
    note: Optional[str] = None,
    firestore_client: Any = None,
) -> tuple[Optional[ApprovalRequestRecord], Optional[str]]:
    """Apply an explicit allow_once / deny decision once and execute the action or callback."""
    claimed, error_code = await run_blocking(
        db_executor,
        lambda: approval_queue_db.claim_approval_decision(
            uid,
            approval_id,
            decision=decision,
            decided_via=decided_via,
            note=note,
            firestore_client=firestore_client,
        ),
    )
    if error_code is not None or claimed is None:
        return claimed, error_code

    ring_status = 'acked' if decision == 'allow_once' else 'dismissed'
    await run_blocking(
        db_executor,
        lambda: approval_queue_db.resolve_rings_for_approval(
            uid,
            approval_id,
            status=ring_status,
            firestore_client=firestore_client,
        ),
    )
    notify_watch_inbox_changed(uid, 'approval_resolved')

    if claimed.kind == 'mcp_mutation':
        if decision == 'deny':
            return claimed, None
        key_err = await run_blocking(
            db_executor,
            lambda: _verify_mcp_key_active_for_approval(uid, claimed, firestore_client=firestore_client),
        )
        if key_err is not None:
            updated = await run_blocking(
                db_executor,
                lambda: approval_queue_db.update_approval_outcome(
                    uid,
                    approval_id,
                    status='failed',
                    execution_result=None,
                    execution_error=key_err,
                    firestore_client=firestore_client,
                ),
            )
            return updated or claimed, None
        replay_args = {k: v for k, v in claimed.arguments.items() if k != 'dry_run'}
        replay_args['dry_run'] = False
        try:
            result = await run_blocking(
                db_executor,
                lambda: execute_tool(
                    uid,
                    claimed.action_type,
                    replay_args,
                    auth_context=_rebuild_mcp_memory_context(claimed),
                ),
            )
            updated = await run_blocking(
                db_executor,
                lambda: approval_queue_db.update_approval_outcome(
                    uid,
                    approval_id,
                    status='approved',
                    execution_result=result if isinstance(result, dict) else {'result': result},
                    execution_error=None,
                    firestore_client=firestore_client,
                ),
            )
            return updated or claimed, None
        except ToolExecutionError as exc:
            updated = await run_blocking(
                db_executor,
                lambda: approval_queue_db.update_approval_outcome(
                    uid,
                    approval_id,
                    status='failed',
                    execution_result=None,
                    execution_error=exc.message[:300],
                    firestore_client=firestore_client,
                ),
            )
            return updated or claimed, None
        except Exception as exc:
            logger.warning('Approved MCP mutation %s failed for uid=%s: %s', claimed.action_type, uid, type(exc).__name__)
            updated = await run_blocking(
                db_executor,
                lambda: approval_queue_db.update_approval_outcome(
                    uid,
                    approval_id,
                    status='failed',
                    execution_result=None,
                    execution_error='Approved action failed to execute.',
                    firestore_client=firestore_client,
                ),
            )
            return updated or claimed, None

    # External agent approval callback (deliver both allow_once and deny so the harness can resume or abort).
    if not claimed.source_agent_id:
        return claimed, None

    agent = await run_blocking(
        db_executor,
        lambda: external_agents_db.get_external_agent(uid, claimed.source_agent_id, firestore_client=firestore_client),
    )
    if agent is None:
        if decision == 'allow_once':
            updated = await run_blocking(
                db_executor,
                lambda: approval_queue_db.update_approval_outcome(
                    uid,
                    approval_id,
                    status='failed',
                    execution_result=None,
                    execution_error='External agent no longer exists.',
                    firestore_client=firestore_client,
                ),
            )
            return updated or claimed, None
        return claimed, None

    if not claimed.external_approval_id and not claimed.callback_url:
        return claimed, None

    try:
        adapter = create_external_agent_adapter(agent, uid=uid)
        callback_result = await adapter.submit_approval_decision(
            external_approval_id=claimed.external_approval_id or claimed.id,
            decision=decision,
            decided_via=decided_via,
            callback_url=claimed.callback_url,
            approval_id=claimed.id,
            note=note,
        )
        updated = await run_blocking(
            db_executor,
            lambda: approval_queue_db.update_approval_outcome(
                uid,
                approval_id,
                status='approved' if decision == 'allow_once' else 'denied',
                execution_result=callback_result,
                execution_error=None,
                firestore_client=firestore_client,
            ),
        )
        return updated or claimed, None
    except Exception as exc:
        safe_err = safe_error_for_chat(exc)
        updated = await run_blocking(
            db_executor,
            lambda: approval_queue_db.update_approval_outcome(
                uid,
                approval_id,
                status='failed' if decision == 'allow_once' else 'denied',
                execution_result=None,
                execution_error=safe_err,
                firestore_client=firestore_client,
            ),
        )
        return updated or claimed, None
