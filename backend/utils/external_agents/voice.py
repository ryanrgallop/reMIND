from __future__ import annotations

import asyncio
from contextlib import aclosing
from dataclasses import dataclass
from io import BytesIO
import logging
import os
import re
from typing import AsyncIterator, Callable, Optional
import wave

import httpx

from config.assistant_voices import DEFAULT_ASSISTANT_VOICE
from models.external_agent import (
    ExternalAgentDiscoveredMetadata,
    ExternalAgentRecord,
    ExternalAgentTtsSource,
)
from utils.executors import db_executor, run_blocking
from utils.external_agents.base import (
    DEFAULT_MAX_TTS_BYTES,
    DEFAULT_TTS_TIMEOUT_SECONDS,
    ExternalAgentAdapter,
    safe_error_for_chat,
)
from utils.tts import (
    GEMINI_SAMPLE_RATE,
    GEMINI_TTS_URL,
    _iter_gemini_pcm,
    build_gemini_request,
    map_gemini_voice,
    transcode_pcm_to_mp3,
)

logger = logging.getLogger(__name__)

_NON_AUDIO_CONTENT_TYPES = {
    'application/json',
    'application/problem+json',
    'text/plain',
    'text/html',
    'application/xml',
    'text/xml',
}


@dataclass(frozen=True)
class ExternalAgentSpeechResult:
    """Synthesized speech audio along with the 3-step TTS provenance."""

    audio: bytes
    content_type: str
    source: ExternalAgentTtsSource
    voice_id: Optional[str] = None


class ExternalAgentTtsError(RuntimeError):
    """Safe, user-presentable TTS failure without raw URLs or credentials."""


def resolve_openai_speech_url(raw_url: str) -> str:
    base = raw_url.strip().rstrip('/')
    if base.endswith('/audio/speech'):
        return base
    if base.endswith('/v1'):
        return f'{base}/audio/speech'
    return f'{base}/v1/audio/speech'


def _external_speech_endpoint_from_env() -> Optional[str]:
    explicit = os.getenv('OMI_TTS_SPEECH_URL', '').strip()
    if explicit:
        return resolve_openai_speech_url(explicit)
    external_url = os.getenv('TTS_EXTERNAL_URL', '').strip()
    if not external_url:
        return None
    tts_mode = os.getenv('TTS_MODE', '').strip().lower()
    gemini_url = os.getenv('OMI_GEMINI_TTS_URL', '').strip()
    if tts_mode == 'external' or not gemini_url:
        return resolve_openai_speech_url(external_url)
    return None


def _pcm_to_wav(pcm: bytes, sample_rate: int = GEMINI_SAMPLE_RATE) -> bytes:
    buf = BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _make_client(
    timeout: float,
    client_factory: Optional[Callable[[httpx.Timeout], httpx.AsyncClient]] = None,
) -> httpx.AsyncClient:
    http_timeout = httpx.Timeout(connect=10.0, read=timeout, write=10.0, pool=10.0)
    if client_factory is not None:
        return client_factory(http_timeout)
    return httpx.AsyncClient(timeout=http_timeout, follow_redirects=False)


async def _synthesize_via_openai_speech(
    text: str,
    *,
    voice_id: str,
    speech_url: str,
    response_format: str = 'mp3',
    timeout: float = DEFAULT_TTS_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_TTS_BYTES,
    client_factory: Optional[Callable[[httpx.Timeout], httpx.AsyncClient]] = None,
) -> tuple[bytes, str]:
    api_key = os.getenv('TTS_EXTERNAL_API_KEY', '').strip()
    model = os.getenv('TTS_EXTERNAL_MODEL', 'kokoro').strip() or 'kokoro'
    headers: dict[str, str] = {
        'Content-Type': 'application/json',
        'Accept': 'audio/*',
    }
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'

    formats_to_try = [response_format]
    if response_format == 'mp3':
        formats_to_try.append('wav')

    async with _make_client(timeout, client_factory=client_factory) as client:
        last_status: Optional[int] = None
        for idx, fmt in enumerate(formats_to_try):
            payload = {
                'model': model,
                'input': text,
                'voice': voice_id,
                'response_format': fmt,
            }
            try:
                resp = await client.post(speech_url, headers=headers, json=payload)
            except asyncio.CancelledError:
                raise
            except httpx.TimeoutException as exc:
                raise ExternalAgentTtsError('TTS service timed out.') from exc
            except httpx.HTTPError as exc:
                raise ExternalAgentTtsError('Unable to reach TTS service.') from exc

            last_status = resp.status_code
            if resp.status_code == 400 and idx == 0 and len(formats_to_try) > 1:
                body_hint = (resp.text or '').lower()
                if 'response_format' in body_hint or 'wav' in body_hint or 'pcm' in body_hint:
                    continue

            if resp.status_code != 200:
                raise ExternalAgentTtsError(f'TTS service returned HTTP {resp.status_code}.')

            raw_ct = (resp.headers.get('content-type') or '').split(';', 1)[0].strip().lower()
            if raw_ct in _NON_AUDIO_CONTENT_TYPES:
                raise ExternalAgentTtsError('TTS service returned non-audio content.')

            audio = resp.content
            if not audio:
                raise ExternalAgentTtsError('TTS service returned empty audio.')
            if len(audio) > max_bytes:
                raise ExternalAgentTtsError('TTS audio exceeds maximum allowed size.')

            if raw_ct == 'audio/pcm' or (not raw_ct and fmt == 'pcm'):
                return _pcm_to_wav(audio), 'audio/wav'
            default_ct = 'audio/wav' if fmt == 'wav' else 'audio/mpeg'
            media_type = raw_ct or default_ct
            if not (media_type.startswith('audio/') or media_type == 'application/octet-stream'):
                raise ExternalAgentTtsError('TTS service returned an unsupported content type.')
            return audio, media_type

    raise ExternalAgentTtsError(f'TTS service returned HTTP {last_status or 502}.')


async def _synthesize_via_gemini_tts(
    text: str,
    *,
    voice_id: str,
    response_format: str = 'mp3',
    timeout: float = DEFAULT_TTS_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_TTS_BYTES,
    client_factory: Optional[Callable[[httpx.Timeout], httpx.AsyncClient]] = None,
) -> tuple[bytes, str]:
    tts_url = os.getenv('OMI_GEMINI_TTS_URL', '').strip() or GEMINI_TTS_URL
    is_local_adapter = tts_url != GEMINI_TTS_URL
    api_key = 'local' if is_local_adapter else os.getenv('GEMINI_API_KEY', '').strip()
    if not api_key:
        raise ExternalAgentTtsError('TTS service is not configured.')

    # Local tts-kokoro resolves both Gemini names and direct Kokoro IDs; Google's endpoint needs Gemini names.
    effective_voice = voice_id if is_local_adapter else map_gemini_voice(voice_id, 'desktop')
    body = build_gemini_request(text=text, voice=effective_voice)
    headers = {'Content-Type': 'application/json', 'x-goog-api-key': api_key}

    try:
        async with _make_client(timeout, client_factory=client_factory) as client:
            async with client.stream('POST', tts_url, json=body, headers=headers) as resp:
                if resp.status_code >= 400:
                    raise ExternalAgentTtsError(f'TTS service returned HTTP {resp.status_code}.')

                if response_format == 'wav':
                    pcm_parts: list[bytes] = []
                    total_pcm = 0
                    async for pcm_chunk in _iter_gemini_pcm(resp):
                        total_pcm += len(pcm_chunk)
                        if total_pcm > max_bytes:
                            raise ExternalAgentTtsError('TTS audio exceeds maximum allowed size.')
                        pcm_parts.append(pcm_chunk)
                    wav_bytes = _pcm_to_wav(b''.join(pcm_parts))
                    if len(wav_bytes) > max_bytes:
                        raise ExternalAgentTtsError('TTS audio exceeds maximum allowed size.')
                    return wav_bytes, 'audio/wav'

                async def _bounded_pcm() -> AsyncIterator[bytes]:
                    total_pcm = 0
                    async for pcm_chunk in _iter_gemini_pcm(resp):
                        total_pcm += len(pcm_chunk)
                        if total_pcm > max_bytes * 4:
                            raise ExternalAgentTtsError('TTS audio exceeds maximum allowed size.')
                        yield pcm_chunk

                mp3_parts: list[bytes] = []
                total_mp3 = 0
                async with aclosing(transcode_pcm_to_mp3(_bounded_pcm())) as mp3_stream:
                    async for mp3_chunk in mp3_stream:
                        total_mp3 += len(mp3_chunk)
                        if total_mp3 > max_bytes:
                            raise ExternalAgentTtsError('TTS audio exceeds maximum allowed size.')
                        mp3_parts.append(mp3_chunk)
                mp3_bytes = b''.join(mp3_parts)
                if not mp3_bytes:
                    raise ExternalAgentTtsError('TTS service returned empty audio.')
                return mp3_bytes, 'audio/mpeg'
    except asyncio.CancelledError:
        raise
    except ExternalAgentTtsError:
        raise
    except httpx.TimeoutException as exc:
        raise ExternalAgentTtsError('TTS service timed out.') from exc
    except httpx.HTTPError as exc:
        raise ExternalAgentTtsError('Unable to reach TTS service.') from exc
    except Exception as exc:
        raise ExternalAgentTtsError('TTS synthesis failed.') from exc


async def synthesize_remind_tts(
    text: str,
    *,
    voice_id: str,
    response_format: str = 'mp3',
    timeout: float = DEFAULT_TTS_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_TTS_BYTES,
    client_factory: Optional[Callable[[httpx.Timeout], httpx.AsyncClient]] = None,
) -> tuple[bytes, str]:
    speech_url = _external_speech_endpoint_from_env()
    if speech_url:
        return await _synthesize_via_openai_speech(
            text,
            voice_id=voice_id,
            speech_url=speech_url,
            response_format=response_format,
            timeout=timeout,
            max_bytes=max_bytes,
            client_factory=client_factory,
        )
    return await _synthesize_via_gemini_tts(
        text,
        voice_id=voice_id,
        response_format=response_format,
        timeout=timeout,
        max_bytes=max_bytes,
        client_factory=client_factory,
    )


async def resolve_global_default_tts_voice(uid: str) -> str:
    if _external_speech_endpoint_from_env():
        env_voice = os.getenv('TTS_EXTERNAL_VOICE', '').strip()
        if env_voice:
            return env_voice
    try:
        import database.voice_preferences as voice_preferences

        preferred = await run_blocking(db_executor, voice_preferences.get_assistant_voice, uid)
        if isinstance(preferred, str) and preferred.strip():
            return preferred.strip()
    except Exception as exc:
        logger.debug('Falling back to default TTS voice for uid=%s: %s', uid, type(exc).__name__)
    return DEFAULT_ASSISTANT_VOICE


def _clean_voice(value: Optional[str]) -> Optional[str]:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


async def synthesize_external_agent_speech(
    uid: str,
    text: str,
    record: ExternalAgentRecord,
    adapter: ExternalAgentAdapter,
    *,
    discovered: Optional[ExternalAgentDiscoveredMetadata] = None,
    voice_override: Optional[str] = None,
    response_format: str = 'mp3',
    timeout: float = DEFAULT_TTS_TIMEOUT_SECONDS,
    client_factory: Optional[Callable[[httpx.Timeout], httpx.AsyncClient]] = None,
) -> ExternalAgentSpeechResult:
    """Resolve and synthesize speech for an external agent reply using 3-step fallback:

    1. Adapter-native TTS pass-through (`adapter.speak`) when discovered `native_tts=true`.
    2. reMIND TTS (`tts-kokoro` or external `/v1/audio/speech`) with agent's `voice_override_id` / discovered `voice_id`.
    3. reMIND global default TTS voice.
    """
    cleaned_text = text.strip()
    if not cleaned_text:
        raise ExternalAgentTtsError('Cannot synthesize empty text.')

    resolved_discovered = discovered
    if resolved_discovered is None:
        resolved_discovered = await adapter.discover()

    agent_voice = (
        _clean_voice(voice_override)
        or _clean_voice(record.voice_override_id)
        or _clean_voice(resolved_discovered.voice_id if resolved_discovered else None)
    )

    # Step 1: Adapter-native TTS pass-through
    if resolved_discovered is not None and resolved_discovered.native_tts:
        try:
            native_audio = await adapter.speak(cleaned_text, voice_id=agent_voice)
            if native_audio is not None and native_audio.audio:
                return ExternalAgentSpeechResult(
                    audio=native_audio.audio,
                    content_type=native_audio.content_type,
                    source='adapter_native',
                    voice_id=agent_voice,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                'Adapter-native TTS failed for agent=%s; falling back to reMIND TTS: %s',
                record.id,
                safe_error_for_chat(exc),
            )

    # Step 2: reMIND TTS with agent's voice_override_id / discovered voice_id
    if agent_voice is not None:
        try:
            audio_bytes, content_type = await synthesize_remind_tts(
                cleaned_text,
                voice_id=agent_voice,
                response_format=response_format,
                timeout=timeout,
                client_factory=client_factory,
            )
            return ExternalAgentSpeechResult(
                audio=audio_bytes,
                content_type=content_type,
                source='remind_agent_voice',
                voice_id=agent_voice,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                'reMIND TTS failed with agent voice for agent=%s; falling back to global default voice: %s',
                record.id,
                type(exc).__name__,
            )

    # Step 3: reMIND global default TTS voice
    default_voice = await resolve_global_default_tts_voice(uid)
    audio_bytes, content_type = await synthesize_remind_tts(
        cleaned_text,
        voice_id=default_voice,
        response_format=response_format,
        timeout=timeout,
        client_factory=client_factory,
    )
    return ExternalAgentSpeechResult(
        audio=audio_bytes,
        content_type=content_type,
        source='remind_default_voice',
        voice_id=default_voice,
    )


_ABBREVIATIONS = frozenset(
    {
        'dr.',
        'mr.',
        'mrs.',
        'ms.',
        'prof.',
        'sr.',
        'jr.',
        'st.',
        'vs.',
        'etc.',
        'e.g.',
        'i.e.',
        'u.s.',
    }
)
_SENTENCE_ENDING_ABBREVIATIONS = frozenset({'a.m.', 'p.m.'})
_MD_LINK_RE = re.compile(r'\[([^\]]+)\]\([^)]+\)')
_MD_URL_RE = re.compile(r'https?://\S+')
_MD_FENCE_RE = re.compile(r'```[\s\S]*?```')
_MD_BULLET_RE = re.compile(r'(?m)^\s*(?:[-*•]|\d+\.)\s+')
_MD_HEADING_RE = re.compile(r'(?m)^\s*#{1,6}\s+')
_WS_RE = re.compile(r'\s+')


def sanitize_for_streaming_tts(text: str) -> str:
    cleaned = _MD_FENCE_RE.sub(' ', text or '')
    cleaned = _MD_LINK_RE.sub(r'\1', cleaned)
    cleaned = _MD_URL_RE.sub('', cleaned)
    cleaned = _MD_HEADING_RE.sub('', cleaned)
    cleaned = _MD_BULLET_RE.sub('', cleaned)
    cleaned = cleaned.replace('**', '').replace('__', '').replace('`', '')
    cleaned = _WS_RE.sub(' ', cleaned).strip()
    return cleaned


class SentenceStreamSplitter:
    """Incrementally extracts speakable sentences from streamed LLM deltas so TTS
    can synthesize chunk 0 while later sentences are still generating."""

    def __init__(self, *, min_chars: int = 24, max_chars: int = 220) -> None:
        self._buf = ''
        self._min_chars = max(8, min_chars)
        self._max_chars = max(60, max_chars)

    def push(self, delta: str) -> list[str]:
        if not delta:
            return []
        self._buf += delta
        out: list[str] = []
        while True:
            cut = self._find_split_index()
            if cut is None:
                break
            chunk = sanitize_for_streaming_tts(self._buf[:cut])
            self._buf = self._buf[cut:].lstrip()
            if chunk:
                out.append(chunk)
        return out

    def flush(self) -> Optional[str]:
        chunk = sanitize_for_streaming_tts(self._buf)
        self._buf = ''
        return chunk or None

    def _find_split_index(self) -> Optional[int]:
        buf = self._buf
        n = len(buf)
        if n < self._min_chars:
            return None

        # Paragraph break is always a clean boundary.
        para = buf.find('\n\n')
        if para != -1 and para >= self._min_chars:
            return para + 2

        for idx in range(self._min_chars - 1, n - 1):
            ch = buf[idx]
            if ch not in '.!?':
                continue
            nxt = buf[idx + 1]
            # Must be followed by whitespace (or closing quote/paren then whitespace).
            end_idx = idx + 1
            if nxt in '"\')]}' and end_idx + 1 < n and buf[end_idx + 1].isspace():
                end_idx += 1
            elif not nxt.isspace():
                continue

            if ch == '.':
                # Skip decimal numbers like 10.5 or 3.14.
                if idx > 0 and buf[idx - 1].isdigit() and idx + 1 < n and buf[idx + 1].isdigit():
                    continue
                # Skip common abbreviations (Dr., a.m., e.g., etc.).
                word_start = idx
                while word_start > 0 and not buf[word_start - 1].isspace():
                    word_start -= 1
                token = buf[word_start : idx + 1].lower().lstrip('"\'([')
                if token in _ABBREVIATIONS or (len(token) == 2 and token[0].isalpha()):
                    continue
                if token in _SENTENCE_ENDING_ABBREVIATIONS:
                    rest = buf[end_idx:].lstrip()
                    if not rest or not rest[0].isupper():
                        continue

            return end_idx

        # Force a clause split on very long run-on sentences so audio starts promptly.
        if n >= self._max_chars:
            window = buf[: self._max_chars]
            for sep in ('; ', ': ', ', ', ' — ', ' - ', '\n', ' '):
                pos = window.rfind(sep)
                if pos >= self._min_chars:
                    return pos + len(sep)
            return self._max_chars

        return None
