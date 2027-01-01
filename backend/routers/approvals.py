from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from collections import deque
import logging
import os
import threading
import time
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from starlette.requests import ClientDisconnect

import database.approval_queue as approval_queue_db
import database.external_agents as external_agents_db
import database.redis_db as redis_db
from dependencies import get_current_user_id
from models.approval_queue import (
    AgentRingAckRequest,
    AgentRingCreate,
    AgentRingResponse,
    AgentRingStatus,
    ApprovalDecisionRequest,
    ApprovalRequestResponse,
    ApprovalStatus,
    ExternalAgentApprovalCreate,
    WatchInboxResponse,
)
from utils.approval_queue import (
    create_and_notify_ring,
    enqueue_external_agent_approval,
    notify_watch_inbox_changed,
    resolve_approval_decision,
    subscribe_watch_inbox,
    unsubscribe_watch_inbox,
)
from utils.external_agents import create_external_agent_adapter
from utils.external_agents.voice import synthesize_external_agent_speech
from utils.external_agents.voice_frontdesk import summarize_for_spoken_callback
from utils.executors import db_executor, run_blocking
from utils.mcp_scopes import has_mcp_scope
from utils.mcp_server.auth import authenticate_mcp_request

logger = logging.getLogger(__name__)
router = APIRouter()

_AGENT_NOTIFY_SCOPE = 'agents.notify'
_WATCH_INBOX_STREAM_KEEPALIVE_SECONDS = 55.0
_WATCH_INBOX_STREAM_AUTH_RECHECK_SECONDS = 300.0
_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_BUCKETS: dict[tuple[str, str], deque[float]] = {}


def clear_approval_rate_limits() -> None:
    with _RATE_LIMIT_LOCK:
        _RATE_LIMIT_BUCKETS.clear()


def _enforce_agent_action_rate_limit(uid: str, bucket: str) -> None:
    max_per_window = max(1, int(os.getenv('OMI_AGENT_NOTIFY_RATE_LIMIT_MAX', '30')))
    window_seconds = max(1, int(os.getenv('OMI_AGENT_NOTIFY_RATE_LIMIT_WINDOW_SECONDS', '60')))
    redis_client = getattr(redis_db, 'r', None)
    if redis_client is not None:
        key = f'agent_notify_rl:{bucket}:{uid}:{int(time.time() // window_seconds)}'
        try:
            count = int(redis_client.incr(key))
            if count == 1:
                redis_client.expire(key, window_seconds + 2)
            if count > max_per_window:
                raise HTTPException(status_code=429, detail='Agent notification rate limit exceeded')
            return
        except HTTPException:
            raise
        except Exception:
            pass

    now = time.monotonic()
    cutoff = now - window_seconds
    with _RATE_LIMIT_LOCK:
        q = _RATE_LIMIT_BUCKETS.setdefault((bucket, uid), deque())
        while q and q[0] <= cutoff:
            q.popleft()
        if len(q) >= max_per_window:
            raise HTTPException(status_code=429, detail='Agent notification rate limit exceeded')
        q.append(now)


async def _get_uid_from_user_or_mcp_key(
    authorization: Optional[str] = Header(default=None),
) -> str:
    """Allow either a user Bearer JWT or an MCP key (read-only status polling)."""
    if not authorization:
        raise HTTPException(status_code=401, detail='Authorization header required')
    token = authorization[7:].strip() if authorization.startswith('Bearer ') else authorization.strip()
    if token.startswith('omi_mcp_'):
        mcp_ctx = await run_blocking(db_executor, authenticate_mcp_request, authorization, None)
        if mcp_ctx is None:
            raise HTTPException(status_code=401, detail='Invalid MCP API key')
        return mcp_ctx.uid
    return await get_current_user_id(authorization)


async def _get_uid_for_agent_notify(
    authorization: Optional[str] = Header(default=None),
) -> str:
    """Allow user JWT or an MCP key explicitly granted `agents.notify` scope.

    Approval decisions NEVER use this dependency — decisions require a user JWT so an
    external agent can never approve its own pending actions.
    """
    if not authorization:
        raise HTTPException(status_code=401, detail='Authorization header required')
    token = authorization[7:].strip() if authorization.startswith('Bearer ') else authorization.strip()
    if token.startswith('omi_mcp_'):
        mcp_ctx = await run_blocking(db_executor, authenticate_mcp_request, authorization, None)
        if mcp_ctx is None:
            raise HTTPException(status_code=401, detail='Invalid MCP API key')
        if not has_mcp_scope(mcp_ctx.scopes, _AGENT_NOTIFY_SCOPE):
            raise HTTPException(
                status_code=403,
                detail=f'MCP API key lacks required scope: {_AGENT_NOTIFY_SCOPE}',
            )
        return mcp_ctx.uid
    return await get_current_user_id(authorization)


async def _load_watch_inbox_snapshot(uid: str) -> WatchInboxResponse:
    approvals = await run_blocking(
        db_executor,
        lambda: approval_queue_db.list_approval_requests(uid, status='pending', limit=25),
    )
    rings = await run_blocking(
        db_executor,
        lambda: approval_queue_db.list_agent_rings(uid, status='pending', limit=20),
    )
    return WatchInboxResponse(
        pending_approvals=[ApprovalRequestResponse.from_record(item) for item in approvals],
        pending_rings=[AgentRingResponse.from_record(item) for item in rings],
        server_time=datetime.now(timezone.utc),
    )


@router.get('/v1/approvals/watch-inbox', response_model=WatchInboxResponse, tags=['approvals'])
async def get_watch_approval_inbox_endpoint(
    uid: str = Depends(get_current_user_id),
) -> WatchInboxResponse:
    return await _load_watch_inbox_snapshot(uid)


@router.get('/v1/approvals/watch-inbox/stream', tags=['approvals'])
async def stream_watch_approval_inbox_endpoint(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    uid: str = Depends(get_current_user_id),
) -> StreamingResponse:
    async def _event_stream():
        sub = subscribe_watch_inbox(uid)
        _, queue = sub
        last_auth_check = time.monotonic()
        try:
            initial = await _load_watch_inbox_snapshot(uid)
            yield f'event: inbox\ndata: {initial.model_dump_json()}\n\n'
            while True:
                if await request.is_disconnected():
                    break
                if authorization and (time.monotonic() - last_auth_check) >= _WATCH_INBOX_STREAM_AUTH_RECHECK_SECONDS:
                    try:
                        verified_uid = await get_current_user_id(authorization)
                    except HTTPException:
                        break
                    if verified_uid != uid:
                        break
                    last_auth_check = time.monotonic()
                try:
                    event_kind = await asyncio.wait_for(queue.get(), timeout=_WATCH_INBOX_STREAM_KEEPALIVE_SECONDS)
                except asyncio.TimeoutError:
                    if await request.is_disconnected():
                        break
                    yield ': keepalive\n\n'
                    continue
                if event_kind == '__evicted__':
                    break
                # Coalesce rapid back-to-back mutations into one snapshot push.
                await asyncio.sleep(0.05)
                evicted = False
                while not queue.empty():
                    try:
                        if queue.get_nowait() == '__evicted__':
                            evicted = True
                    except asyncio.QueueEmpty:
                        break
                if evicted or await request.is_disconnected():
                    break
                snapshot = await _load_watch_inbox_snapshot(uid)
                yield f'event: inbox\ndata: {snapshot.model_dump_json()}\n\n'
        except (asyncio.CancelledError, ClientDisconnect):
            return
        finally:
            unsubscribe_watch_inbox(uid, sub)

    return StreamingResponse(
        _event_stream(),
        media_type='text/event-stream',
        headers={
            'Cache-Control': 'no-cache',
            'Connection': 'keep-alive',
            'X-Accel-Buffering': 'no',
        },
    )


@router.get('/v1/approvals', response_model=list[ApprovalRequestResponse], tags=['approvals'])
async def list_approvals_endpoint(
    status: Optional[ApprovalStatus] = Query(default='pending'),
    limit: int = Query(default=50, ge=1, le=200),
    uid: str = Depends(get_current_user_id),
) -> list[ApprovalRequestResponse]:
    records = await run_blocking(
        db_executor,
        lambda: approval_queue_db.list_approval_requests(uid, status=status, limit=limit),
    )
    return [ApprovalRequestResponse.from_record(item) for item in records]


@router.get('/v1/approvals/{approval_id}', response_model=ApprovalRequestResponse, tags=['approvals'])
async def get_approval_endpoint(
    approval_id: str,
    uid: str = Depends(_get_uid_from_user_or_mcp_key),
) -> ApprovalRequestResponse:
    record = await run_blocking(db_executor, approval_queue_db.get_approval_request, uid, approval_id)
    if record is None:
        raise HTTPException(status_code=404, detail='Approval request not found')
    return ApprovalRequestResponse.from_record(record)


@router.post('/v1/approvals/{approval_id}/decision', response_model=ApprovalRequestResponse, tags=['approvals'])
async def decide_approval_endpoint(
    approval_id: str,
    body: ApprovalDecisionRequest,
    uid: str = Depends(get_current_user_id),
) -> ApprovalRequestResponse:
    record, err = await resolve_approval_decision(
        uid,
        approval_id,
        decision=body.decision,
        decided_via=body.decided_via,
        note=body.note,
    )
    if err == 'not_found' or record is None:
        raise HTTPException(status_code=404, detail='Approval request not found')
    if err == 'expired':
        raise HTTPException(status_code=410, detail='Approval request has expired')
    if err == 'already_resolved':
        raise HTTPException(status_code=409, detail=f'Approval request is already {record.status}')
    return ApprovalRequestResponse.from_record(record)


@router.post(
    '/v1/external-agents/{agent_id}/approval-requests',
    response_model=ApprovalRequestResponse,
    status_code=201,
    tags=['approvals', 'external-agents'],
)
async def create_external_agent_approval_endpoint(
    agent_id: str,
    body: ExternalAgentApprovalCreate,
    uid: str = Depends(_get_uid_for_agent_notify),
) -> ApprovalRequestResponse:
    await run_blocking(db_executor, _enforce_agent_action_rate_limit, uid, 'approval')
    agent = await run_blocking(db_executor, external_agents_db.get_external_agent, uid, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail='External agent not found')
    record, _ring = await run_blocking(
        db_executor,
        lambda: enqueue_external_agent_approval(
            uid,
            agent,
            title=body.title,
            summary=body.summary,
            action_type=body.action_type,
            arguments=body.arguments,
            external_approval_id=body.external_approval_id,
            callback_url=body.callback_url,
            chat_session_id=body.chat_session_id,
            external_thread_id=body.external_thread_id,
            ttl_seconds=body.ttl_seconds,
            ring_watch=body.ring_watch,
        ),
    )
    return ApprovalRequestResponse.from_record(record)


@router.post(
    '/v1/external-agents/{agent_id}/ring',
    response_model=AgentRingResponse,
    status_code=201,
    tags=['approvals', 'external-agents'],
)
async def ring_external_agent_watch_endpoint(
    agent_id: str,
    body: AgentRingCreate,
    uid: str = Depends(_get_uid_for_agent_notify),
) -> AgentRingResponse:
    await run_blocking(db_executor, _enforce_agent_action_rate_limit, uid, 'ring')
    agent = await run_blocking(db_executor, external_agents_db.get_external_agent, uid, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail='External agent not found')
    if body.audio_url and not body.audio_url.startswith(f'/v1/external-agents/{agent.id}/voice-audio/'):
        raise HTTPException(status_code=422, detail='audio_url must match the target agent voice-audio path')
    if body.approval_id:
        linked = await run_blocking(db_executor, approval_queue_db.get_approval_request, uid, body.approval_id)
        if linked is None:
            raise HTTPException(status_code=404, detail='Linked approval request not found')

    audio_url = body.audio_url
    audio_content_type = body.audio_content_type
    reply_text = body.reply_text
    if body.speak and not audio_url:
        spoken_source = (body.reply_text or body.message or body.title).strip()
        if spoken_source:
            reply_text = reply_text or spoken_source[:600]
            try:
                from routers.external_agents import _store_voice_audio, discover_agent_metadata

                adapter = create_external_agent_adapter(agent, uid=uid)
                discovered = await discover_agent_metadata(uid, agent)
                spoken_text = summarize_for_spoken_callback(spoken_source)
                speech = await synthesize_external_agent_speech(
                    uid,
                    spoken_text,
                    agent,
                    adapter,
                    discovered=discovered,
                    voice_override=body.voice_id,
                    response_format=body.response_format,
                )
                audio_url = await run_blocking(
                    db_executor,
                    lambda: _store_voice_audio(
                        uid,
                        agent.id,
                        speech.audio,
                        speech.content_type,
                        persistent_callback=True,
                    ),
                )
                audio_content_type = speech.content_type
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    'Proactive ring TTS synthesis failed for agent=%s: %s',
                    agent.id,
                    type(exc).__name__,
                )

    ring = await run_blocking(
        db_executor,
        lambda: create_and_notify_ring(
            uid,
            agent_id=agent.id,
            agent_name=agent.name,
            reason=body.reason,
            title=body.title,
            message=body.message,
            approval_id=body.approval_id,
            audio_url=audio_url,
            audio_content_type=audio_content_type,
            chat_session_id=body.chat_session_id,
            message_id=body.message_id,
            reply_text=reply_text,
            priority=body.priority,
            ttl_seconds=body.ttl_seconds,
        ),
    )
    return AgentRingResponse.from_record(ring)


@router.get('/v1/agent-rings', response_model=list[AgentRingResponse], tags=['approvals'])
async def list_agent_rings_endpoint(
    status: Optional[AgentRingStatus] = Query(default='pending'),
    limit: int = Query(default=20, ge=1, le=100),
    uid: str = Depends(get_current_user_id),
) -> list[AgentRingResponse]:
    rings = await run_blocking(
        db_executor,
        lambda: approval_queue_db.list_agent_rings(uid, status=status, limit=limit),
    )
    return [AgentRingResponse.from_record(item) for item in rings]


@router.post('/v1/agent-rings/{ring_id}/ack', response_model=AgentRingResponse, tags=['approvals'])
async def ack_agent_ring_endpoint(
    ring_id: str,
    body: AgentRingAckRequest,
    uid: str = Depends(get_current_user_id),
) -> AgentRingResponse:
    ring = await run_blocking(
        db_executor,
        lambda: approval_queue_db.ack_agent_ring(uid, ring_id, status=body.status),
    )
    if ring is None:
        raise HTTPException(status_code=404, detail='Agent ring not found')
    notify_watch_inbox_changed(uid, 'ring_ack')
    return AgentRingResponse.from_record(ring)
