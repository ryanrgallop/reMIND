from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator

from models.external_agent_net_safety import validate_outbound_url

ExternalAgentAdapterKind = Literal['openai', 'remind_agent']
ExternalAgentThreadMode = Literal['main', 'dedicated', 'new']

_ALLOWED_URL_SCHEMES = {'http', 'https'}


def validate_external_agent_url(value: str, *, field_name: str = 'endpoint_url', strip_trailing_slash: bool = True) -> str:
    url = value.strip()
    if not url:
        raise ValueError(f'{field_name} cannot be empty')
    parsed = urlparse(url)
    scheme = (parsed.scheme or '').lower()
    if scheme not in _ALLOWED_URL_SCHEMES:
        raise ValueError(f'{field_name} must use http or https')
    if not parsed.hostname:
        raise ValueError(f'{field_name} must include a hostname')
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f'{field_name} must not contain embedded credentials; use auth_header instead')
    validate_outbound_url(url, field_name=field_name, resolve_dns=False)
    if strip_trailing_slash and url.endswith('/'):
        url = url.rstrip('/')
    return url


def normalize_adapter_kind(value: str) -> str:
    if isinstance(value, str):
        return value.strip().lower().replace('-', '_')
    return value


class ExternalAgentDiscoveredMetadata(BaseModel):
    chat: bool = True
    streaming: bool = True
    native_tts: bool = False
    threads: bool = False
    approvals: bool = False
    display_name: Optional[str] = None
    avatar_url: Optional[str] = None
    voice_id: Optional[str] = None
    features: list[str] = Field(default_factory=lambda: ['chat'])
    source: Literal['manifest', 'default', 'fallback'] = 'default'
    reachable: Optional[bool] = None
    discovered_at: Optional[datetime] = None
    error: Optional[str] = None


class ExternalAgentCreate(BaseModel):
    name: str
    adapter: ExternalAgentAdapterKind = 'openai'
    endpoint_url: str
    auth_header: Optional[str] = None
    model: Optional[str] = None
    is_default: bool = False
    thread_mode: ExternalAgentThreadMode = 'main'
    avatar_override_url: Optional[str] = None
    voice_override_id: Optional[str] = None

    @field_validator('name')
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError('name cannot be empty')
        if len(cleaned) > 120:
            raise ValueError('name must be at most 120 characters')
        return cleaned

    @field_validator('adapter', mode='before')
    @classmethod
    def _normalize_adapter(cls, value: str) -> str:
        return normalize_adapter_kind(value)

    @field_validator('endpoint_url')
    @classmethod
    def _validate_endpoint_url(cls, value: str) -> str:
        return validate_external_agent_url(value, field_name='endpoint_url', strip_trailing_slash=True)

    @field_validator('auth_header')
    @classmethod
    def _validate_auth_header(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if '\r' in cleaned or '\n' in cleaned:
            raise ValueError('auth_header must not contain newline characters')
        return cleaned

    @field_validator('model', 'voice_override_id')
    @classmethod
    def _clean_optional_str(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator('avatar_override_url')
    @classmethod
    def _validate_avatar_override_url(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        return validate_external_agent_url(cleaned, field_name='avatar_override_url', strip_trailing_slash=False)


class ExternalAgentUpdate(BaseModel):
    name: Optional[str] = None
    adapter: Optional[ExternalAgentAdapterKind] = None
    endpoint_url: Optional[str] = None
    auth_header: Optional[str] = None
    clear_auth_header: bool = False
    model: Optional[str] = None
    is_default: Optional[bool] = None
    thread_mode: Optional[ExternalAgentThreadMode] = None
    avatar_override_url: Optional[str] = None
    voice_override_id: Optional[str] = None

    @field_validator('name')
    @classmethod
    def _validate_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError('name cannot be empty')
        if len(cleaned) > 120:
            raise ValueError('name must be at most 120 characters')
        return cleaned

    @field_validator('adapter', mode='before')
    @classmethod
    def _normalize_adapter(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return normalize_adapter_kind(value)

    @field_validator('endpoint_url')
    @classmethod
    def _validate_endpoint_url(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return validate_external_agent_url(value, field_name='endpoint_url', strip_trailing_slash=True)

    @field_validator('auth_header')
    @classmethod
    def _validate_auth_header(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if '\r' in cleaned or '\n' in cleaned:
            raise ValueError('auth_header must not contain newline characters')
        return cleaned

    @field_validator('model', 'voice_override_id')
    @classmethod
    def _clean_optional_str(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator('avatar_override_url')
    @classmethod
    def _validate_avatar_override_url(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        return validate_external_agent_url(cleaned, field_name='avatar_override_url', strip_trailing_slash=False)


class ExternalAgentRecord(BaseModel):
    """Server-side Firestore document model; never serialize directly to HTTP responses."""

    id: str
    name: str
    adapter: ExternalAgentAdapterKind
    endpoint_url: str
    auth_header_encrypted: Optional[str] = None
    model: Optional[str] = None
    is_default: bool = False
    thread_mode: ExternalAgentThreadMode = 'main'
    avatar_override_url: Optional[str] = None
    voice_override_id: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class ExternalAgentResponse(BaseModel):
    id: str
    name: str
    adapter: ExternalAgentAdapterKind
    endpoint_url: str
    has_auth_header: bool = False
    model: Optional[str] = None
    is_default: bool = False
    thread_mode: ExternalAgentThreadMode = 'main'
    avatar_override_url: Optional[str] = None
    voice_override_id: Optional[str] = None
    effective_avatar_url: Optional[str] = None
    avatar_thumbnail_path: Optional[str] = None
    effective_voice_id: Optional[str] = None
    discovered: ExternalAgentDiscoveredMetadata
    created_at: datetime
    updated_at: datetime


class ExternalAgentTestResult(BaseModel):
    agent_id: str
    adapter: ExternalAgentAdapterKind
    ok: bool
    status_code: Optional[int] = None
    latency_ms: int
    probe_url: str
    discovered: ExternalAgentDiscoveredMetadata
    features: list[str]
    error: Optional[str] = None


ExternalAgentTtsSource = Literal['adapter_native', 'remind_agent_voice', 'remind_default_voice']
ExternalAgentVoiceRoutingMode = Literal[
    'frontdesk_reply',
    'live_agent',
    'frontdesk_delegate',
    'detached_timeout',
]


class ExternalAgentVoiceTurnResponse(BaseModel):
    agent_id: str
    chat_session_id: str
    external_thread_id: Optional[str] = None
    user_message_id: str
    ai_message_id: str = ''
    transcript: str
    reply_text: str
    delegated: bool = False
    job_id: Optional[str] = None
    routing_mode: Optional[ExternalAgentVoiceRoutingMode] = None
    audio_url: Optional[str] = None
    audio_base64: Optional[str] = None
    audio_content_type: Optional[str] = None
    tts_source: Optional[ExternalAgentTtsSource] = None
    tts_voice_id: Optional[str] = None
    tts_error: Optional[str] = None
    streamed_audio_chunks: int = 0
