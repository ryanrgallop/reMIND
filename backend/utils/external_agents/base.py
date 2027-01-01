from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Any, AsyncIterator, Callable, Iterable, Literal, Mapping, Optional
from urllib.parse import urljoin, urlparse

import httpx

from models.external_agent import (
    ExternalAgentDiscoveredMetadata,
    ExternalAgentThreadMode,
    validate_external_agent_url,
)
from utils.external_agents.net_safety import make_safe_async_client

ExternalAgentEventType = Literal['status', 'tool', 'delta', 'approval_request', 'done']

DEFAULT_DISCOVER_TIMEOUT_SECONDS = 4.0
DEFAULT_CONNECT_TIMEOUT_SECONDS = 10.0
DEFAULT_STREAM_TIMEOUT_SECONDS = 60.0
DEFAULT_TTS_TIMEOUT_SECONDS = 20.0
DEFAULT_MAX_MANIFEST_BYTES = 256 * 1024
DEFAULT_MAX_TTS_BYTES = 15 * 1024 * 1024

_URL_RE = re.compile(r'(?:https?|wss?)://[^\s\'"<>]+', re.IGNORECASE)
_AUTH_TOKEN_RE = re.compile(r'\b(?:Bearer|Basic|Token)\s+[^\s\'"<>]+', re.IGNORECASE)
_AUTH_HEADER_RE = re.compile(
    r'\b(?:Authorization|Proxy-Authorization|X-API-Key|Api-Key|Cookie|Set-Cookie)\s*:\s*[^\r\n]+',
    re.IGNORECASE,
)
_HOST_PORT_RE = re.compile(
    r'\b(?:(?:\d{1,3}\.){3}\d{1,3}|localhost|[a-z0-9-]+(?:\.[a-z0-9-]+)+):\d{2,5}\b',
    re.IGNORECASE,
)
_CONTROL_CHARS_RE = re.compile(r'[\x00-\x1f\x7f]+')


@dataclass(frozen=True)
class ExternalAgentEvent:
    """Normalized turn event emitted by every ExternalAgentAdapter."""

    type: ExternalAgentEventType
    text: Optional[str] = None
    tool_name: Optional[str] = None
    tool_status: Optional[str] = None
    external_thread_id: Optional[str] = None
    finish_reason: Optional[str] = None
    data: Optional[dict[str, Any]] = None
    metadata: Optional[dict[str, Any]] = None


@dataclass(frozen=True)
class ExternalAgentAudio:
    """Audio payload returned by an adapter with native TTS support."""

    audio: bytes
    content_type: str


@dataclass(frozen=True)
class SSEFrame:
    event: str
    data: str
    id: Optional[str] = None


class ExternalAgentError(RuntimeError):
    """Safe, chat-presentable error from an external agent adapter.

    user_message and str(exc) are guaranteed never to include raw auth headers
    or internal endpoint URLs.
    """

    def __init__(
        self,
        user_message: str,
        *,
        code: str = 'upstream',
        status_code: Optional[int] = None,
        retryable: bool = False,
    ) -> None:
        self.user_message = user_message
        self.code = code
        self.status_code = status_code
        self.retryable = retryable
        super().__init__(user_message)


class ExternalAgentTimeoutError(ExternalAgentError):
    def __init__(
        self,
        user_message: str = 'External agent timed out while responding.',
        *,
        status_code: Optional[int] = None,
    ) -> None:
        super().__init__(user_message, code='timeout', status_code=status_code, retryable=True)


class ExternalAgentAuthError(ExternalAgentError):
    def __init__(
        self,
        user_message: str = 'External agent rejected the configured credentials.',
        *,
        status_code: Optional[int] = None,
    ) -> None:
        super().__init__(user_message, code='auth', status_code=status_code, retryable=False)


class ExternalAgentUpstreamError(ExternalAgentError):
    def __init__(
        self,
        user_message: str = 'External agent request failed.',
        *,
        code: str = 'upstream',
        status_code: Optional[int] = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(user_message, code=code, status_code=status_code, retryable=retryable)


class ExternalAgentProtocolError(ExternalAgentError):
    def __init__(
        self,
        user_message: str = 'External agent returned an invalid response.',
        *,
        status_code: Optional[int] = None,
    ) -> None:
        super().__init__(user_message, code='protocol', status_code=status_code, retryable=False)


class ExternalAgentCancelledError(ExternalAgentError):
    def __init__(self, user_message: str = 'External agent request was cancelled.') -> None:
        super().__init__(user_message, code='cancelled', status_code=None, retryable=False)


def sanitize_error_message(
    message: Optional[str],
    *,
    secrets: Iterable[str] = (),
    urls: Iterable[str] = (),
    fallback: str = 'External agent returned an error.',
    max_length: int = 300,
) -> str:
    """Scrub auth credentials, URLs, and host:port pairs before exposing error text."""
    if not message:
        return fallback

    cleaned = _CONTROL_CHARS_RE.sub(' ', str(message))

    for secret in secrets:
        token = (secret or '').strip()
        if not token:
            continue
        cleaned = cleaned.replace(token, '[redacted]')
        parts = token.split()
        if len(parts) >= 2 and len(parts[-1]) >= 4:
            cleaned = cleaned.replace(parts[-1], '[redacted]')

    for raw_url in urls:
        url = (raw_url or '').strip()
        if not url:
            continue
        cleaned = cleaned.replace(url, '[redacted-url]')
        parsed = urlparse(url)
        if parsed.netloc:
            cleaned = cleaned.replace(parsed.netloc, '[redacted-host]')
        if parsed.hostname and parsed.hostname not in ('localhost', '127.0.0.1'):
            cleaned = cleaned.replace(parsed.hostname, '[redacted-host]')

    cleaned = _AUTH_HEADER_RE.sub('[redacted-auth]', cleaned)
    cleaned = _AUTH_TOKEN_RE.sub('[redacted-auth]', cleaned)
    cleaned = _URL_RE.sub('[redacted-url]', cleaned)
    cleaned = _HOST_PORT_RE.sub('[redacted-host]', cleaned)
    cleaned = ' '.join(cleaned.split()).strip()

    if not cleaned:
        return fallback
    if len(cleaned) > max_length:
        cleaned = cleaned[: max_length - 3].rstrip() + '...'
    return cleaned


def map_http_status_error(status_code: int, *, operation: str = 'request') -> ExternalAgentError:
    if status_code in (401, 403):
        return ExternalAgentAuthError(
            f'External agent rejected authentication (HTTP {status_code}).',
            status_code=status_code,
        )
    if status_code == 429:
        return ExternalAgentUpstreamError(
            'External agent rate-limited the request (HTTP 429).',
            status_code=429,
            retryable=True,
        )
    if status_code in (408, 504):
        return ExternalAgentTimeoutError(
            f'External agent timed out (HTTP {status_code}).',
            status_code=status_code,
        )
    if status_code >= 500:
        return ExternalAgentUpstreamError(
            f'External agent {operation} failed (HTTP {status_code}).',
            status_code=status_code,
            retryable=True,
        )
    return ExternalAgentUpstreamError(
        f'External agent rejected {operation} (HTTP {status_code}).',
        status_code=status_code,
        retryable=False,
    )


def map_transport_error(exc: Exception, *, phase: str = 'request') -> ExternalAgentError:
    if isinstance(exc, ExternalAgentError):
        return exc
    if isinstance(exc, httpx.ConnectTimeout):
        return ExternalAgentTimeoutError('External agent timed out while connecting.')
    if isinstance(exc, httpx.ReadTimeout):
        if phase == 'stream':
            return ExternalAgentTimeoutError('External agent timed out while streaming response.')
        return ExternalAgentTimeoutError('External agent timed out while responding.')
    if isinstance(exc, httpx.TimeoutException):
        return ExternalAgentTimeoutError('External agent request timed out.')
    if isinstance(exc, httpx.ConnectError):
        return ExternalAgentUpstreamError('Unable to reach external agent.', code='connection', retryable=True)
    if isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadError, httpx.StreamError)):
        return ExternalAgentUpstreamError(
            'Connection to external agent was interrupted.',
            code='connection',
            retryable=True,
        )
    if isinstance(exc, httpx.HTTPError):
        return ExternalAgentUpstreamError('External agent transport error.', code='upstream', retryable=True)
    return ExternalAgentUpstreamError('External agent request failed.', code='upstream', retryable=False)


def safe_error_for_chat(
    exc: BaseException,
    *,
    secrets: Iterable[str] = (),
    urls: Iterable[str] = (),
) -> str:
    if isinstance(exc, (asyncio.CancelledError, ExternalAgentCancelledError)):
        return 'External agent request was cancelled.'
    if isinstance(exc, ExternalAgentError):
        return sanitize_error_message(exc.user_message, secrets=secrets, urls=urls)
    if isinstance(exc, Exception):
        return map_transport_error(exc).user_message
    return 'External agent request failed.'


def openai_baseline_metadata(
    *,
    reachable: Optional[bool] = None,
    error: Optional[str] = None,
) -> ExternalAgentDiscoveredMetadata:
    return ExternalAgentDiscoveredMetadata(
        chat=True,
        streaming=True,
        native_tts=False,
        threads=False,
        approvals=False,
        display_name=None,
        avatar_url=None,
        voice_id=None,
        features=['chat'],
        source='default',
        reachable=reachable,
        discovered_at=datetime.now(timezone.utc),
        error=error,
    )


def remind_fallback_metadata(error: str) -> ExternalAgentDiscoveredMetadata:
    return ExternalAgentDiscoveredMetadata(
        chat=True,
        streaming=False,
        native_tts=False,
        threads=False,
        approvals=False,
        display_name=None,
        avatar_url=None,
        voice_id=None,
        features=['chat'],
        source='fallback',
        reachable=False,
        discovered_at=datetime.now(timezone.utc),
        error=error,
    )


def resolve_manifest_avatar_url(endpoint_url: str, raw_avatar_url: Any) -> Optional[str]:
    if not isinstance(raw_avatar_url, str) or not raw_avatar_url.strip():
        return None
    candidate = raw_avatar_url.strip()
    if candidate.startswith(('http://', 'https://')):
        resolved = candidate
    else:
        resolved = urljoin(endpoint_url.rstrip('/') + '/', candidate)
    try:
        return validate_external_agent_url(resolved, field_name='avatar_url', strip_trailing_slash=False)
    except ValueError:
        return None


def _extract_feature_flag(payload: dict[str, Any], capabilities: Any, name: str, default: bool = False) -> bool:
    if isinstance(payload.get(name), bool):
        return bool(payload[name])
    if isinstance(capabilities, dict) and isinstance(capabilities.get(name), bool):
        return bool(capabilities[name])
    if isinstance(capabilities, list):
        return name in capabilities
    return default


def parse_agent_manifest(endpoint_url: str, payload: Any) -> ExternalAgentDiscoveredMetadata:
    if not isinstance(payload, dict):
        raise ValueError('agent.json must be a JSON object')

    capabilities = payload.get('capabilities')
    streaming = _extract_feature_flag(payload, capabilities, 'streaming', default=True)
    native_tts = _extract_feature_flag(payload, capabilities, 'native_tts', default=False)
    threads = _extract_feature_flag(payload, capabilities, 'threads', default=False)
    approvals = _extract_feature_flag(payload, capabilities, 'approvals', default=False)

    features = ['chat']
    for feature_name, enabled in (
        ('streaming', streaming),
        ('native_tts', native_tts),
        ('threads', threads),
        ('approvals', approvals),
    ):
        if enabled:
            features.append(feature_name)

    raw_display_name = payload.get('display_name') or payload.get('name')
    display_name = (
        raw_display_name.strip() if isinstance(raw_display_name, str) and raw_display_name.strip() else None
    )

    raw_voice_id = payload.get('voice_id')
    voice_id = raw_voice_id.strip() if isinstance(raw_voice_id, str) and raw_voice_id.strip() else None

    avatar_url = resolve_manifest_avatar_url(endpoint_url, payload.get('avatar_url'))

    return ExternalAgentDiscoveredMetadata(
        chat=True,
        streaming=streaming,
        native_tts=native_tts,
        threads=threads,
        approvals=approvals,
        display_name=display_name,
        avatar_url=avatar_url,
        voice_id=voice_id,
        features=features,
        source='manifest',
        reachable=True,
        discovered_at=datetime.now(timezone.utc),
        error=None,
    )


async def iter_sse_frames(response: httpx.Response) -> AsyncIterator[SSEFrame]:
    """Incrementally parse WHATWG Server-Sent Events without stripping token whitespace."""
    event_name: Optional[str] = None
    data_lines: list[str] = []
    event_id: Optional[str] = None

    async for raw_line in response.aiter_lines():
        if raw_line == '':
            if data_lines or event_name is not None:
                yield SSEFrame(
                    event=(event_name or 'message').strip() or 'message',
                    data='\n'.join(data_lines),
                    id=event_id,
                )
            event_name = None
            data_lines = []
            event_id = None
            continue

        if raw_line.startswith(':'):
            continue

        field, sep, value = raw_line.partition(':')
        if sep and value.startswith(' '):
            value = value[1:]

        if field == 'event':
            event_name = value
        elif field == 'data':
            data_lines.append(value)
        elif field == 'id' and '\x00' not in value:
            event_id = value

    if data_lines or event_name is not None:
        yield SSEFrame(
            event=(event_name or 'message').strip() or 'message',
            data='\n'.join(data_lines),
            id=event_id,
        )


def _validate_headers(headers: Optional[Mapping[str, str]]) -> dict[str, str]:
    validated: dict[str, str] = {}
    if not headers:
        return validated
    for raw_key, raw_val in headers.items():
        key = str(raw_key).strip()
        val = str(raw_val).strip()
        if not key or not val:
            continue
        if '\r' in key or '\n' in key or '\r' in val or '\n' in val:
            raise ExternalAgentAuthError('Configured external agent auth header is invalid.')
        validated[key] = val
    return validated


class ExternalAgentAdapter(ABC):
    """Pluggable transport interface for external agents."""

    adapter_kind: str = ''

    def __init__(
        self,
        endpoint_url: str,
        *,
        auth_headers: Optional[Mapping[str, str]] = None,
        model: Optional[str] = None,
        agent_id: Optional[str] = None,
        agent_name: Optional[str] = None,
        discover_timeout: float = DEFAULT_DISCOVER_TIMEOUT_SECONDS,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
        stream_timeout: float = DEFAULT_STREAM_TIMEOUT_SECONDS,
        tts_timeout: float = DEFAULT_TTS_TIMEOUT_SECONDS,
        max_manifest_bytes: int = DEFAULT_MAX_MANIFEST_BYTES,
        max_tts_bytes: int = DEFAULT_MAX_TTS_BYTES,
        client_factory: Optional[Callable[[httpx.Timeout], httpx.AsyncClient]] = None,
    ) -> None:
        self.endpoint_url = validate_external_agent_url(
            endpoint_url,
            field_name='endpoint_url',
            strip_trailing_slash=True,
        )
        self._auth_headers = _validate_headers(auth_headers)
        self.model = model.strip() if isinstance(model, str) and model.strip() else None
        self.agent_id = agent_id
        self.agent_name = agent_name
        self.discover_timeout = discover_timeout
        self.connect_timeout = connect_timeout
        self.stream_timeout = stream_timeout
        self.tts_timeout = tts_timeout
        self.max_manifest_bytes = max_manifest_bytes
        self.max_tts_bytes = max_tts_bytes
        self._client_factory = client_factory

    def _secret_values(self) -> tuple[str, ...]:
        return tuple(self._auth_headers.values())

    def _merge_headers(self, extra: Optional[Mapping[str, str]] = None) -> dict[str, str]:
        merged = dict(self._auth_headers)
        if extra:
            for key, value in extra.items():
                if value is not None:
                    merged[key] = value
        return merged

    def _make_timeout(
        self,
        *,
        read: float,
        connect: Optional[float] = None,
        write: Optional[float] = None,
        pool: Optional[float] = None,
    ) -> httpx.Timeout:
        conn = self.connect_timeout if connect is None else connect
        return httpx.Timeout(
            connect=conn,
            read=read,
            write=conn if write is None else write,
            pool=conn if pool is None else pool,
        )

    def _make_client(self, timeout: httpx.Timeout) -> httpx.AsyncClient:
        if self._client_factory is not None:
            return self._client_factory(timeout)
        return make_safe_async_client(timeout)

    def _sanitize_message(self, message: Optional[str], *, fallback: str) -> str:
        return sanitize_error_message(
            message,
            secrets=self._secret_values(),
            urls=(self.endpoint_url,),
            fallback=fallback,
        )

    @abstractmethod
    async def discover(self, *, raise_on_error: bool = False) -> ExternalAgentDiscoveredMetadata:
        """Fetch live runtime metadata (avatar_url, voice_id, native_tts, threads, approvals)."""

    @abstractmethod
    def stream_turn(
        self,
        prompt: str,
        *,
        session_id: Optional[str] = None,
        external_thread_id: Optional[str] = None,
        thread_mode: ExternalAgentThreadMode = 'main',
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> AsyncIterator[ExternalAgentEvent]:
        """Stream normalized turn events (`status`, `tool`, `delta`, `done`)."""

    @abstractmethod
    async def speak(
        self,
        text: str,
        *,
        voice_id: Optional[str] = None,
    ) -> Optional[ExternalAgentAudio]:
        """Optionally synthesize audio using the harness's native TTS endpoint."""

    async def submit_approval_decision(
        self,
        *,
        external_approval_id: str,
        decision: Literal['allow_once', 'deny'],
        decided_via: str = 'api',
        callback_url: Optional[str] = None,
        approval_id: Optional[str] = None,
        note: Optional[str] = None,
    ) -> dict[str, Any]:
        """Deliver an explicit allow_once/deny callback for an approval_request."""
        raise ExternalAgentProtocolError('This external agent adapter does not support approval callbacks.')
