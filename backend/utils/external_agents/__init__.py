from __future__ import annotations

from typing import Any, Mapping, Optional

import database.external_agents as external_agents_db
from database.external_agents import ExternalAgentCryptoError
from models.external_agent import ExternalAgentRecord
from utils.external_agents.base import (
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_DISCOVER_TIMEOUT_SECONDS,
    DEFAULT_MAX_MANIFEST_BYTES,
    DEFAULT_MAX_TTS_BYTES,
    DEFAULT_STREAM_TIMEOUT_SECONDS,
    DEFAULT_TTS_TIMEOUT_SECONDS,
    ExternalAgentAdapter,
    ExternalAgentAudio,
    ExternalAgentAuthError,
    ExternalAgentCancelledError,
    ExternalAgentError,
    ExternalAgentEvent,
    ExternalAgentEventType,
    ExternalAgentProtocolError,
    ExternalAgentTimeoutError,
    ExternalAgentUpstreamError,
    SSEFrame,
    iter_sse_frames,
    map_http_status_error,
    map_transport_error,
    openai_baseline_metadata,
    parse_agent_manifest,
    remind_fallback_metadata,
    resolve_manifest_avatar_url,
    safe_error_for_chat,
    sanitize_error_message,
)
from utils.external_agents.openai_adapter import (
    OpenAICompatibleAdapter,
    resolve_openai_chat_completions_url,
)
from utils.external_agents.remind_adapter import RemindAgentAdapter
from utils.external_agents.voice import (
    ExternalAgentSpeechResult,
    ExternalAgentTtsError,
    resolve_global_default_tts_voice,
    resolve_openai_speech_url,
    synthesize_external_agent_speech,
    synthesize_remind_tts,
)


def create_external_agent_adapter(
    record: ExternalAgentRecord,
    *,
    uid: Optional[str] = None,
    auth_headers: Optional[Mapping[str, str]] = None,
    **kwargs: Any,
) -> ExternalAgentAdapter:
    """Build the appropriate adapter instance for a stored ExternalAgentRecord."""
    resolved_headers = auth_headers
    if resolved_headers is None and record.auth_header_encrypted:
        if not uid:
            raise ExternalAgentAuthError('User context is required to decrypt external agent credentials.')
        try:
            resolved_headers = external_agents_db.get_decrypted_auth_headers(uid, record)
        except ExternalAgentCryptoError as exc:
            raise ExternalAgentAuthError('Stored external agent credentials could not be decrypted.') from exc

    common_kwargs = {
        'auth_headers': resolved_headers,
        'model': record.model,
        'agent_id': record.id,
        'agent_name': record.name,
        **kwargs,
    }
    if record.adapter == 'remind_agent':
        return RemindAgentAdapter(record.endpoint_url, **common_kwargs)
    if record.adapter == 'openai':
        return OpenAICompatibleAdapter(record.endpoint_url, **common_kwargs)
    raise ExternalAgentProtocolError(f'Unsupported external agent adapter: {record.adapter}')


__all__ = [
    'DEFAULT_CONNECT_TIMEOUT_SECONDS',
    'DEFAULT_DISCOVER_TIMEOUT_SECONDS',
    'DEFAULT_MAX_MANIFEST_BYTES',
    'DEFAULT_MAX_TTS_BYTES',
    'DEFAULT_STREAM_TIMEOUT_SECONDS',
    'DEFAULT_TTS_TIMEOUT_SECONDS',
    'ExternalAgentAdapter',
    'ExternalAgentAudio',
    'ExternalAgentAuthError',
    'ExternalAgentCancelledError',
    'ExternalAgentError',
    'ExternalAgentEvent',
    'ExternalAgentEventType',
    'ExternalAgentProtocolError',
    'ExternalAgentSpeechResult',
    'ExternalAgentTimeoutError',
    'ExternalAgentTtsError',
    'ExternalAgentUpstreamError',
    'OpenAICompatibleAdapter',
    'RemindAgentAdapter',
    'SSEFrame',
    'create_external_agent_adapter',
    'iter_sse_frames',
    'map_http_status_error',
    'map_transport_error',
    'openai_baseline_metadata',
    'parse_agent_manifest',
    'remind_fallback_metadata',
    'resolve_global_default_tts_voice',
    'resolve_manifest_avatar_url',
    'resolve_openai_chat_completions_url',
    'resolve_openai_speech_url',
    'safe_error_for_chat',
    'sanitize_error_message',
    'synthesize_external_agent_speech',
    'synthesize_remind_tts',
]
