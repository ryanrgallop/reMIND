from __future__ import annotations

from datetime import datetime
import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from models.external_agent import validate_external_agent_url

_VOICE_AUDIO_PATH_RE = re.compile(r'^/v1/external-agents/[A-Za-z0-9_-]{1,80}/voice-audio/[A-Za-z0-9_-]{1,80}$')

ApprovalKind = Literal['mcp_mutation', 'external_agent']
ApprovalStatus = Literal['pending', 'approved', 'denied', 'expired', 'failed']
ApprovalDecision = Literal['allow_once', 'deny']
ApprovalSurface = Literal['watch', 'phone', 'api']

AgentRingReason = Literal['completed_work', 'approval_pending', 'alert', 'callback_ready']
AgentRingPriority = Literal['normal', 'urgent']
AgentRingStatus = Literal['pending', 'acked', 'dismissed', 'expired']
AgentRingSourceDevice = Literal['watch', 'phone']

DEFAULT_APPROVAL_TTL_SECONDS = 900
MIN_APPROVAL_TTL_SECONDS = 30
MAX_APPROVAL_TTL_SECONDS = 3600

DEFAULT_RING_TTL_SECONDS = 1800
MIN_RING_TTL_SECONDS = 60
MAX_RING_TTL_SECONDS = 7200


class ExternalAgentApprovalCreate(BaseModel):
    external_approval_id: Optional[str] = None
    title: str
    summary: str
    action_type: str = 'agent_action'
    arguments: dict[str, Any] = Field(default_factory=dict)
    callback_url: Optional[str] = None
    chat_session_id: Optional[str] = None
    external_thread_id: Optional[str] = None
    ttl_seconds: int = Field(default=DEFAULT_APPROVAL_TTL_SECONDS, ge=MIN_APPROVAL_TTL_SECONDS, le=MAX_APPROVAL_TTL_SECONDS)
    ring_watch: bool = True

    @field_validator('title')
    @classmethod
    def _validate_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError('title cannot be empty')
        return cleaned[:140]

    @field_validator('summary')
    @classmethod
    def _validate_summary(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError('summary cannot be empty')
        return cleaned[:600]

    @field_validator('action_type')
    @classmethod
    def _validate_action_type(cls, value: str) -> str:
        cleaned = value.strip()
        return (cleaned or 'agent_action')[:120]

    @field_validator('external_approval_id', 'chat_session_id', 'external_thread_id')
    @classmethod
    def _clean_optional_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned[:160] if cleaned else None

    @field_validator('callback_url')
    @classmethod
    def _validate_callback_url(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if cleaned.startswith('/'):
            return cleaned[:512]
        return validate_external_agent_url(cleaned, field_name='callback_url', strip_trailing_slash=False)


class ApprovalDecisionRequest(BaseModel):
    decision: ApprovalDecision
    decided_via: ApprovalSurface = 'api'
    note: Optional[str] = None

    @field_validator('note')
    @classmethod
    def _clean_note(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned[:240] if cleaned else None


class ApprovalRequestRecord(BaseModel):
    id: str
    uid: str
    kind: ApprovalKind
    status: ApprovalStatus = 'pending'
    title: str
    summary: str
    action_type: str
    scope: Optional[str] = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    preview: Optional[dict[str, Any]] = None
    source_agent_id: Optional[str] = None
    source_agent_name: Optional[str] = None
    mcp_key_id: Optional[str] = None
    mcp_app_id: Optional[str] = None
    mcp_scopes: list[str] = Field(default_factory=list)
    external_approval_id: Optional[str] = None
    callback_url: Optional[str] = None
    chat_session_id: Optional[str] = None
    external_thread_id: Optional[str] = None
    created_at: datetime
    expires_at: datetime
    resolved_at: Optional[datetime] = None
    decision: Optional[ApprovalDecision] = None
    decided_via: Optional[ApprovalSurface] = None
    decision_note: Optional[str] = None
    execution_result: Optional[dict[str, Any]] = None
    execution_error: Optional[str] = None


class ApprovalRequestResponse(BaseModel):
    id: str
    kind: ApprovalKind
    status: ApprovalStatus
    title: str
    summary: str
    action_type: str
    scope: Optional[str] = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    preview: Optional[dict[str, Any]] = None
    source_agent_id: Optional[str] = None
    source_agent_name: Optional[str] = None
    mcp_key_id: Optional[str] = None
    external_approval_id: Optional[str] = None
    chat_session_id: Optional[str] = None
    external_thread_id: Optional[str] = None
    created_at: datetime
    expires_at: datetime
    resolved_at: Optional[datetime] = None
    decision: Optional[ApprovalDecision] = None
    decided_via: Optional[ApprovalSurface] = None
    decision_note: Optional[str] = None
    execution_result: Optional[dict[str, Any]] = None
    execution_error: Optional[str] = None

    @classmethod
    def from_record(cls, record: ApprovalRequestRecord) -> 'ApprovalRequestResponse':
        return cls(
            id=record.id,
            kind=record.kind,
            status=record.status,
            title=record.title,
            summary=record.summary,
            action_type=record.action_type,
            scope=record.scope,
            arguments=record.arguments,
            preview=record.preview,
            source_agent_id=record.source_agent_id,
            source_agent_name=record.source_agent_name,
            mcp_key_id=record.mcp_key_id,
            external_approval_id=record.external_approval_id,
            chat_session_id=record.chat_session_id,
            external_thread_id=record.external_thread_id,
            created_at=record.created_at,
            expires_at=record.expires_at,
            resolved_at=record.resolved_at,
            decision=record.decision,
            decided_via=record.decided_via,
            decision_note=record.decision_note,
            execution_result=record.execution_result,
            execution_error=record.execution_error,
        )


class AgentRingCreate(BaseModel):
    reason: AgentRingReason = 'completed_work'
    title: str
    message: str
    approval_id: Optional[str] = None
    priority: AgentRingPriority = 'normal'
    ttl_seconds: int = Field(default=DEFAULT_RING_TTL_SECONDS, ge=MIN_RING_TTL_SECONDS, le=MAX_RING_TTL_SECONDS)
    audio_url: Optional[str] = None
    audio_content_type: Optional[str] = None
    chat_session_id: Optional[str] = None
    message_id: Optional[str] = None
    reply_text: Optional[str] = None
    source_device: Optional[AgentRingSourceDevice] = None
    speak: bool = False
    voice_id: Optional[str] = None
    response_format: Literal['mp3', 'wav'] = 'mp3'

    @field_validator('title')
    @classmethod
    def _validate_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError('title cannot be empty')
        return cleaned[:120]

    @field_validator('message')
    @classmethod
    def _validate_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError('message cannot be empty')
        return cleaned[:400]

    @field_validator('approval_id', 'chat_session_id', 'message_id', 'audio_content_type', 'voice_id')
    @classmethod
    def _clean_approval_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned[:120] if cleaned else None

    @field_validator('audio_url')
    @classmethod
    def _clean_audio_url(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not _VOICE_AUDIO_PATH_RE.fullmatch(cleaned):
            raise ValueError('audio_url must be a server-relative /v1/external-agents/<agent_id>/voice-audio/<audio_id> path')
        return cleaned

    @field_validator('reply_text')
    @classmethod
    def _clean_reply_text(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned[:600] if cleaned else None


class AgentRingAckRequest(BaseModel):
    status: Literal['acked', 'dismissed'] = 'acked'


class AgentRingRecord(BaseModel):
    id: str
    uid: str
    agent_id: str
    agent_name: str
    reason: AgentRingReason = 'completed_work'
    title: str
    message: str
    approval_id: Optional[str] = None
    audio_url: Optional[str] = None
    audio_content_type: Optional[str] = None
    chat_session_id: Optional[str] = None
    message_id: Optional[str] = None
    reply_text: Optional[str] = None
    source_device: Optional[AgentRingSourceDevice] = None
    priority: AgentRingPriority = 'normal'
    status: AgentRingStatus = 'pending'
    created_at: datetime
    expires_at: datetime
    acked_at: Optional[datetime] = None


class AgentRingResponse(BaseModel):
    id: str
    agent_id: str
    agent_name: str
    reason: AgentRingReason
    title: str
    message: str
    approval_id: Optional[str] = None
    audio_url: Optional[str] = None
    audio_content_type: Optional[str] = None
    chat_session_id: Optional[str] = None
    message_id: Optional[str] = None
    reply_text: Optional[str] = None
    source_device: Optional[AgentRingSourceDevice] = None
    priority: AgentRingPriority
    status: AgentRingStatus
    created_at: datetime
    expires_at: datetime
    acked_at: Optional[datetime] = None

    @classmethod
    def from_record(cls, record: AgentRingRecord) -> 'AgentRingResponse':
        return cls(
            id=record.id,
            agent_id=record.agent_id,
            agent_name=record.agent_name,
            reason=record.reason,
            title=record.title,
            message=record.message,
            approval_id=record.approval_id,
            audio_url=record.audio_url,
            audio_content_type=record.audio_content_type,
            chat_session_id=record.chat_session_id,
            message_id=record.message_id,
            reply_text=record.reply_text,
            source_device=record.source_device,
            priority=record.priority,
            status=record.status,
            created_at=record.created_at,
            expires_at=record.expires_at,
            acked_at=record.acked_at,
        )


class WatchInboxResponse(BaseModel):
    pending_approvals: list[ApprovalRequestResponse] = Field(default_factory=list)
    pending_rings: list[AgentRingResponse] = Field(default_factory=list)
    server_time: datetime
