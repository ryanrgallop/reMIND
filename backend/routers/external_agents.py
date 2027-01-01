from __future__ import annotations

import asyncio
import base64
from collections import deque
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Optional
from urllib.parse import urljoin, urlparse
import uuid
import wave

from cachetools import TTLCache
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import iterate_in_threadpool
from fastapi.responses import StreamingResponse
import httpx
from PIL import Image, ImageOps

import database.external_agents as external_agents_db
from database.external_agents import ExternalAgentCryptoError
from dependencies import get_current_user_id
from models.chat import SendMessageRequest
from models.external_agent import (
    ExternalAgentCreate,
    ExternalAgentDiscoveredMetadata,
    ExternalAgentRecord,
    ExternalAgentResponse,
    ExternalAgentTestResult,
    ExternalAgentUpdate,
    ExternalAgentVoiceTurnResponse,
    validate_external_agent_url,
)
from utils.approval_queue import create_and_notify_ring
from utils.chat import resolve_voice_message_language, transcribe_pcm_bytes
from utils.chat_turn import (
    TurnOptions,
    _load_mirrored_openai_history,
    enqueue_turn_approval_event,
    finalize_external_agent_turn,
    normalize_thread_mode,
    prepare_external_agent_turn,
    run_chat_turn,
    stream_external_agent_turn_events,
)
from utils.executors import db_executor, run_blocking, sync_executor
from utils.external_agents import (
    ExternalAgentError,
    ExternalAgentSpeechResult,
    ExternalAgentTtsError,
    create_external_agent_adapter,
    resolve_global_default_tts_voice,
    safe_error_for_chat,
    synthesize_external_agent_speech,
    synthesize_remind_tts,
)
from utils.external_agents.net_safety import make_safe_async_client
from utils.external_agents.voice import SentenceStreamSplitter
from utils.messaging.contracts import Principal
from utils.external_agents.voice_frontdesk import (
    DEFAULT_DELEGATE_ACK,
    DEFAULT_TIMEOUT_DETACH_ACK,
    FrontdeskDecision,
    format_ring_preview,
    frontdesk_decide,
    is_frontdesk_enabled,
    resolve_detach_seconds,
    summarize_for_spoken_callback,
)
from utils.stt.outcomes import TranscriptionFailure

logger = logging.getLogger(__name__)

router = APIRouter()

_DEFAULT_DISCOVERY_TTL_SECONDS = 300.0
_DEFAULT_DISCOVERY_ERROR_TTL_SECONDS = 10.0
_DEFAULT_AVATAR_TTL_SECONDS = 300.0
_DISCOVERY_TIMEOUT_SECONDS = 4.0
_PROBE_TIMEOUT_SECONDS = 5.0
_AVATAR_TIMEOUT_SECONDS = 5.0
_MAX_MANIFEST_BYTES = 256 * 1024
_MAX_AVATAR_BYTES = 5 * 1024 * 1024
_MAX_VOICE_TURN_AUDIO_BYTES = 25 * 1024 * 1024
_DEFAULT_VOICE_AUDIO_TTL_SECONDS = 300.0
_DEFAULT_CALLBACK_AUDIO_TTL_SECONDS = 1800.0
_DEFAULT_VOICE_AUDIO_MAX_BYTES = 128 * 1024 * 1024
_VOICE_AUDIO_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,80}$')
_AVATAR_SIZE = (240, 240)
BUILTIN_REMIND_AGENT_ID = 'builtin-remind'


class _RawStreamReplySink:
    def response(self, stream: Any, *, media_type: str = 'text/event-stream') -> Any:
        return stream


async def synthesize_builtin_remind_speech(
    uid: str,
    text: str,
    *,
    voice_override: Optional[str] = None,
    response_format: str = 'mp3',
) -> ExternalAgentSpeechResult:
    cleaned_text = text.strip()
    if not cleaned_text:
        raise ExternalAgentTtsError('Cannot synthesize empty text.')
    explicit_voice = voice_override.strip() if isinstance(voice_override, str) and voice_override.strip() else None
    if explicit_voice is not None:
        try:
            audio_bytes, content_type = await synthesize_remind_tts(
                cleaned_text,
                voice_id=explicit_voice,
                response_format=response_format,
            )
            return ExternalAgentSpeechResult(
                audio=audio_bytes,
                content_type=content_type,
                source='remind_agent_voice',
                voice_id=explicit_voice,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning('Built-in reMIND TTS failed with explicit voice for uid=%s: %s', uid, type(exc).__name__)
    default_voice = await resolve_global_default_tts_voice(uid)
    audio_bytes, content_type = await synthesize_remind_tts(
        cleaned_text,
        voice_id=default_voice,
        response_format=response_format,
    )
    return ExternalAgentSpeechResult(
        audio=audio_bytes,
        content_type=content_type,
        source='remind_default_voice',
        voice_id=default_voice,
    )


def _decode_chat_turn_frame(raw_frame: str) -> tuple[str, str]:
    frame = raw_frame.rstrip('\r\n')
    if frame.startswith('think: '):
        return 'think', frame.removeprefix('think: ').replace('__CRLF__', '\n')
    if frame.startswith('data: '):
        return 'data', frame.removeprefix('data: ').replace('__CRLF__', '\n')
    if frame.startswith('message: '):
        return 'message', frame.removeprefix('message: ').strip()
    if frame.startswith('done: '):
        return 'done', frame.removeprefix('done: ').strip()
    if frame.startswith('error: '):
        return 'error', frame.removeprefix('error: ').strip()
    return '', ''


def _decode_b64_json(encoded: str) -> Optional[dict[str, Any]]:
    try:
        parsed = json.loads(base64.b64decode(encoded).decode('utf-8'))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


async def _wait_for_disconnect(request: Request) -> None:
    while True:
        if await request.is_disconnected():
            return
        await asyncio.sleep(0.15)


async def _handle_builtin_remind_voice_turn(
    *,
    uid: str,
    request: Request,
    cleaned_transcript: str,
    chat_session_id: Optional[str],
    voice_id: Optional[str],
    tts_format: str,
    include_audio: bool,
    wants_stream: bool,
    wants_stream_audio: bool,
):
    platform = request.headers.get('x-app-platform') or request.headers.get('X-App-Platform')

    def _start_builtin_turn() -> Any:
        return run_chat_turn(
            uid,
            'app',
            chat_session_id,
            SendMessageRequest(text=cleaned_transcript),
            _RawStreamReplySink(),
            principal=Principal(uid),
            options=TurnOptions(
                platform=platform,
                headers=request.headers,
                request=request,
            ),
        )

    async def _synthesize_reply_audio(
        reply_text: str,
    ) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str], Optional[str], Optional[str]]:
        try:
            speech = await synthesize_builtin_remind_speech(
                uid,
                reply_text,
                voice_override=voice_id,
                response_format=tts_format,
            )
        except asyncio.CancelledError:
            raise
        except (ExternalAgentTtsError, Exception) as exc:
            err_msg = str(exc) if isinstance(exc, ExternalAgentTtsError) else 'TTS synthesis failed.'
            logger.warning('Built-in reMIND voice-turn TTS failed for uid=%s: %s', uid, err_msg)
            return None, None, None, None, None, err_msg

        audio_url = _store_voice_audio(uid, BUILTIN_REMIND_AGENT_ID, speech.audio, speech.content_type)
        audio_b64 = base64.b64encode(speech.audio).decode('ascii') if include_audio else None
        return audio_url, audio_b64, speech.content_type, speech.source, speech.voice_id, None

    if wants_stream:
        async def _builtin_sse():
            yield _sse_event(
                'transcript',
                {
                    'transcript': cleaned_transcript,
                    'agent_id': BUILTIN_REMIND_AGENT_ID,
                    'chat_session_id': chat_session_id or '',
                },
            )

            try:
                raw_stream = await run_blocking(db_executor, _start_builtin_turn)
            except HTTPException as exc:
                yield _sse_event('error', {'error': 'builtin_chat_error', 'message': str(exc.detail)})
                return
            except Exception as exc:
                yield _sse_event('error', {'error': 'builtin_chat_error', 'message': safe_error_for_chat(exc)})
                return

            async_source = raw_stream if hasattr(raw_stream, '__aiter__') else iterate_in_threadpool(raw_stream)
            accumulated: list[str] = []
            resolved_session_id = chat_session_id or ''
            user_message_id = ''
            ai_message_id = ''
            final_text: Optional[str] = None
            splitter = SentenceStreamSplitter() if wants_stream_audio else None
            pending_tts: deque[tuple[int, str, asyncio.Task[Optional[Any]]]] = deque()
            scheduled_chunk_index = 0
            emitted_audio_chunks = 0
            first_chunk_meta: dict[str, Any] = {}
            disconnect_task = asyncio.create_task(_wait_for_disconnect(request))

            def _client_disconnected_now() -> bool:
                return disconnect_task.done() and not disconnect_task.cancelled()

            async def _synth_chunk(chunk_text: str) -> Optional[Any]:
                try:
                    return await synthesize_builtin_remind_speech(
                        uid,
                        chunk_text,
                        voice_override=voice_id,
                        response_format=tts_format,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning('Built-in streaming TTS chunk failed uid=%s: %s', uid, type(exc).__name__)
                    return None

            def _schedule_tts_sentences(sentences: list[str]) -> None:
                nonlocal scheduled_chunk_index
                for sentence in sentences:
                    idx = scheduled_chunk_index
                    scheduled_chunk_index += 1
                    pending_tts.append((idx, sentence, asyncio.create_task(_synth_chunk(sentence))))

            def _build_audio_chunk_event(chunk_text: str, speech: Optional[Any], *, is_final: bool) -> Optional[str]:
                nonlocal emitted_audio_chunks
                if speech is None or not getattr(speech, 'audio', None):
                    return None
                chunk_idx = emitted_audio_chunks
                emitted_audio_chunks += 1
                c_url = _store_voice_audio(uid, BUILTIN_REMIND_AGENT_ID, speech.audio, speech.content_type)
                c_b64 = base64.b64encode(speech.audio).decode('ascii') if include_audio else None
                if chunk_idx == 0:
                    first_chunk_meta['audio_url'] = c_url
                    first_chunk_meta['audio_content_type'] = speech.content_type
                    first_chunk_meta['tts_source'] = speech.source
                    first_chunk_meta['tts_voice_id'] = speech.voice_id
                return _sse_event(
                    'audio_chunk',
                    {
                        'chunk_index': chunk_idx,
                        'text': chunk_text,
                        'audio_url': c_url,
                        'audio_base64': c_b64,
                        'audio_content_type': speech.content_type,
                        'tts_source': speech.source,
                        'tts_voice_id': speech.voice_id,
                        'is_final': is_final,
                    },
                )

            def _drain_ready_audio_chunks() -> list[str]:
                ready: list[str] = []
                while pending_tts and pending_tts[0][2].done():
                    _, c_text, c_task = pending_tts.popleft()
                    c_speech = None if c_task.cancelled() else c_task.result()
                    ev_str = _build_audio_chunk_event(c_text, c_speech, is_final=False)
                    if ev_str is not None:
                        ready.append(ev_str)
                return ready

            try:
                async for raw_frame in async_source:
                    if _client_disconnected_now() or await request.is_disconnected():
                        raise asyncio.CancelledError()
                    kind, payload = _decode_chat_turn_frame(raw_frame)
                    if kind == 'think' and payload:
                        yield _sse_event('status', {'text': payload})
                    elif kind == 'message' and payload:
                        msg_obj = _decode_b64_json(payload)
                        if msg_obj:
                            user_message_id = str(msg_obj.get('id') or user_message_id)
                            resolved_session_id = str(msg_obj.get('chat_session_id') or resolved_session_id)
                    elif kind == 'data' and payload:
                        accumulated.append(payload)
                        yield _sse_event('delta', {'text': payload})
                        if splitter is not None:
                            _schedule_tts_sentences(splitter.push(payload))
                            for chunk_ev in _drain_ready_audio_chunks():
                                yield chunk_ev
                    elif kind == 'done' and payload:
                        done_obj = _decode_b64_json(payload)
                        if done_obj:
                            ai_message_id = str(done_obj.get('id') or ai_message_id)
                            resolved_session_id = str(done_obj.get('chat_session_id') or resolved_session_id)
                            if isinstance(done_obj.get('text'), str):
                                final_text = done_obj['text']
                    elif kind == 'error' and payload:
                        err_msg = payload
                        try:
                            err_obj = json.loads(payload)
                            if isinstance(err_obj, dict) and err_obj.get('message'):
                                err_msg = str(err_obj['message'])
                        except Exception:
                            pass
                        yield _sse_event('error', {'error': 'builtin_chat_error', 'message': err_msg})
                        return

                reply_text = (final_text if final_text is not None else ''.join(accumulated)).strip()
                if not reply_text:
                    yield _sse_event('error', {'error': 'empty_answer', 'message': 'reMIND returned an empty response.'})
                    return

                if splitter is not None:
                    tail_chunk = splitter.flush()
                    if tail_chunk:
                        _schedule_tts_sentences([tail_chunk])

                audio_url: Optional[str] = None
                audio_b64: Optional[str] = None
                audio_ct: Optional[str] = None
                tts_source: Optional[Any] = None
                tts_voice: Optional[str] = None
                tts_error: Optional[str] = None

                if wants_stream_audio:
                    while pending_tts:
                        if _client_disconnected_now() or await request.is_disconnected():
                            raise asyncio.CancelledError()
                        _, c_text, c_task = pending_tts.popleft()
                        is_last = len(pending_tts) == 0
                        done_wait, _ = await asyncio.wait(
                            {c_task, disconnect_task},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if c_task not in done_wait:
                            raise asyncio.CancelledError()
                        c_speech = None if c_task.cancelled() else c_task.result()
                        ev_str = _build_audio_chunk_event(c_text, c_speech, is_final=is_last)
                        if ev_str is not None:
                            yield ev_str

                    if emitted_audio_chunks > 0:
                        audio_url = first_chunk_meta.get('audio_url')
                        audio_b64 = None
                        audio_ct = first_chunk_meta.get('audio_content_type')
                        tts_source = first_chunk_meta.get('tts_source')
                        tts_voice = first_chunk_meta.get('tts_voice_id')
                    else:
                        audio_url, audio_b64, audio_ct, tts_source, tts_voice, tts_error = (
                            await _synthesize_reply_audio(reply_text)
                        )
                        if audio_url is not None:
                            yield _sse_event(
                                'audio',
                                {
                                    'audio_url': audio_url,
                                    'audio_base64': audio_b64,
                                    'audio_content_type': audio_ct,
                                    'tts_source': tts_source,
                                    'tts_voice_id': tts_voice,
                                },
                            )
                elif include_audio:
                    audio_url, audio_b64, audio_ct, tts_source, tts_voice, tts_error = await _synthesize_reply_audio(
                        reply_text
                    )
                    if audio_url is not None:
                        yield _sse_event(
                            'audio',
                            {
                                'audio_url': audio_url,
                                'audio_base64': audio_b64,
                                'audio_content_type': audio_ct,
                                'tts_source': tts_source,
                                'tts_voice_id': tts_voice,
                            },
                        )

                result = ExternalAgentVoiceTurnResponse(
                    agent_id=BUILTIN_REMIND_AGENT_ID,
                    chat_session_id=resolved_session_id,
                    external_thread_id=None,
                    user_message_id=user_message_id,
                    ai_message_id=ai_message_id,
                    transcript=cleaned_transcript,
                    reply_text=reply_text,
                    delegated=False,
                    routing_mode='live_agent',
                    audio_url=audio_url,
                    audio_base64=audio_b64,
                    audio_content_type=audio_ct,
                    tts_source=tts_source,
                    tts_voice_id=tts_voice,
                    tts_error=tts_error,
                    streamed_audio_chunks=emitted_audio_chunks,
                )
                yield _sse_event('done', result.model_dump(mode='json'))
            except (asyncio.CancelledError, GeneratorExit):
                raise
            except Exception as exc:
                yield _sse_event('error', {'error': 'builtin_chat_error', 'message': safe_error_for_chat(exc)})
            finally:
                for _, _, c_task in pending_tts:
                    if not c_task.done():
                        c_task.cancel()
                if pending_tts:
                    await asyncio.gather(*(t for _, _, t in pending_tts), return_exceptions=True)
                if not disconnect_task.done():
                    disconnect_task.cancel()
                    try:
                        await disconnect_task
                    except (asyncio.CancelledError, Exception):
                        pass

        return StreamingResponse(
            _builtin_sse(),
            media_type='text/event-stream',
            headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
        )

    # Non-streaming JSON mode
    raw_stream = await run_blocking(db_executor, _start_builtin_turn)
    async_source = raw_stream if hasattr(raw_stream, '__aiter__') else iterate_in_threadpool(raw_stream)
    accumulated: list[str] = []
    resolved_session_id = chat_session_id or ''
    user_message_id = ''
    ai_message_id = ''
    final_text: Optional[str] = None
    async for raw_frame in async_source:
        kind, payload = _decode_chat_turn_frame(raw_frame)
        if kind == 'message' and payload:
            msg_obj = _decode_b64_json(payload)
            if msg_obj:
                user_message_id = str(msg_obj.get('id') or user_message_id)
                resolved_session_id = str(msg_obj.get('chat_session_id') or resolved_session_id)
        elif kind == 'data' and payload:
            accumulated.append(payload)
        elif kind == 'done' and payload:
            done_obj = _decode_b64_json(payload)
            if done_obj:
                ai_message_id = str(done_obj.get('id') or ai_message_id)
                resolved_session_id = str(done_obj.get('chat_session_id') or resolved_session_id)
                if isinstance(done_obj.get('text'), str):
                    final_text = done_obj['text']
        elif kind == 'error' and payload:
            raise HTTPException(status_code=502, detail=payload)

    reply_text = (final_text if final_text is not None else ''.join(accumulated)).strip()
    if not reply_text:
        raise HTTPException(status_code=502, detail='reMIND returned an empty response.')

    audio_url: Optional[str] = None
    audio_b64: Optional[str] = None
    audio_ct: Optional[str] = None
    tts_source: Optional[Any] = None
    tts_voice: Optional[str] = None
    tts_error: Optional[str] = None
    if include_audio:
        audio_url, audio_b64, audio_ct, tts_source, tts_voice, tts_error = await _synthesize_reply_audio(reply_text)

    return ExternalAgentVoiceTurnResponse(
        agent_id=BUILTIN_REMIND_AGENT_ID,
        chat_session_id=resolved_session_id,
        external_thread_id=None,
        user_message_id=user_message_id,
        ai_message_id=ai_message_id,
        transcript=cleaned_transcript,
        reply_text=reply_text,
        delegated=False,
        routing_mode='live_agent',
        audio_url=audio_url,
        audio_base64=audio_b64,
        audio_content_type=audio_ct,
        tts_source=tts_source,
        tts_voice_id=tts_voice,
        tts_error=tts_error,
        streamed_audio_chunks=0,
    )


def _float_env(name: str, default: float, *, minimum: float = 1.0) -> float:
    raw = os.getenv(name, '').strip()
    if not raw:
        return default
    try:
        return max(minimum, float(raw))
    except ValueError:
        return default


_DISCOVERY_CACHE_LOCK = threading.Lock()
_DISCOVERY_CACHE: TTLCache[tuple[str, str, str, str, str], tuple[float, ExternalAgentDiscoveredMetadata]] = TTLCache(
    maxsize=1024,
    ttl=_float_env('EXTERNAL_AGENT_DISCOVERY_TTL_SECONDS', _DEFAULT_DISCOVERY_TTL_SECONDS),
)

_AVATAR_CACHE_LOCK = threading.Lock()
_AVATAR_CACHE: TTLCache[tuple[str, str, str], bytes] = TTLCache(
    maxsize=256,
    ttl=_float_env('EXTERNAL_AGENT_AVATAR_TTL_SECONDS', _DEFAULT_AVATAR_TTL_SECONDS),
)

_VOICE_AUDIO_CACHE_LOCK = threading.Lock()
_VOICE_AUDIO_CACHE: TTLCache[tuple[str, str, str], tuple[bytes, str]] = TTLCache(
    maxsize=128,
    ttl=_float_env('EXTERNAL_AGENT_VOICE_AUDIO_TTL_SECONDS', _DEFAULT_VOICE_AUDIO_TTL_SECONDS),
)
_CALLBACK_AUDIO_CACHE: TTLCache[tuple[str, str, str], tuple[bytes, str]] = TTLCache(
    maxsize=256,
    ttl=_float_env('EXTERNAL_AGENT_CALLBACK_AUDIO_TTL_SECONDS', _DEFAULT_CALLBACK_AUDIO_TTL_SECONDS),
)

_BACKGROUND_VOICE_TASKS: set[asyncio.Task[Any]] = set()


def _voice_audio_storage_dir() -> Optional[Path]:
    root = os.getenv('OMI_LOCAL_STORAGE_ROOT', '').strip()
    if not root:
        return None
    target = Path(root) / 'voice-audio'
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return target


def _voice_audio_budget_bytes() -> int:
    raw = os.getenv('EXTERNAL_AGENT_VOICE_AUDIO_MAX_BYTES', '').strip()
    if raw:
        try:
            return max(1024 * 1024, int(raw))
        except ValueError:
            pass
    return _DEFAULT_VOICE_AUDIO_MAX_BYTES


def _prune_voice_audio_disk(store_dir: Path, *, max_bytes: int) -> None:
    now = time.time()
    entries: list[tuple[float, int, Path, Path]] = []
    total_bytes = 0
    for meta_path in store_dir.glob('*.json'):
        bin_path = meta_path.with_suffix('.bin')
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
            expires_at = float(meta.get('expires_at', 0.0))
            size = bin_path.stat().st_size if bin_path.is_file() else 0
            if expires_at <= now or not bin_path.is_file():
                meta_path.unlink(missing_ok=True)
                bin_path.unlink(missing_ok=True)
                continue
            entries.append((meta_path.stat().st_mtime, size, meta_path, bin_path))
            total_bytes += size
        except Exception:
            meta_path.unlink(missing_ok=True)
            bin_path.unlink(missing_ok=True)
    if total_bytes > max_bytes:
        entries.sort(key=lambda item: item[0])
        for _mtime, size, meta_path, bin_path in entries:
            meta_path.unlink(missing_ok=True)
            bin_path.unlink(missing_ok=True)
            total_bytes -= size
            if total_bytes <= max_bytes:
                break


def _purge_voice_audio_disk(
    store_dir: Path,
    *,
    uid: Optional[str] = None,
    agent_id: Optional[str] = None,
) -> None:
    for meta_path in store_dir.glob('*.json'):
        bin_path = meta_path.with_suffix('.bin')
        if uid is None and agent_id is None:
            meta_path.unlink(missing_ok=True)
            bin_path.unlink(missing_ok=True)
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
            if uid is not None and meta.get('uid') != uid:
                continue
            if agent_id is not None and meta.get('agent_id') != agent_id:
                continue
            meta_path.unlink(missing_ok=True)
            bin_path.unlink(missing_ok=True)
        except Exception:
            pass


def clear_external_agent_caches() -> None:
    with _DISCOVERY_CACHE_LOCK:
        _DISCOVERY_CACHE.clear()
    with _AVATAR_CACHE_LOCK:
        _AVATAR_CACHE.clear()
    with _VOICE_AUDIO_CACHE_LOCK:
        _VOICE_AUDIO_CACHE.clear()
        _CALLBACK_AUDIO_CACHE.clear()
        store_dir = _voice_audio_storage_dir()
        if store_dir is not None:
            _purge_voice_audio_disk(store_dir)


def invalidate_agent_caches(uid: str, agent_id: str) -> None:
    with _DISCOVERY_CACHE_LOCK:
        for key in [k for k in _DISCOVERY_CACHE.keys() if k[0] == uid and k[1] == agent_id]:
            _DISCOVERY_CACHE.pop(key, None)
    with _AVATAR_CACHE_LOCK:
        for key in [k for k in _AVATAR_CACHE.keys() if k[0] == uid and k[1] == agent_id]:
            _AVATAR_CACHE.pop(key, None)
    with _VOICE_AUDIO_CACHE_LOCK:
        for key in [k for k in _VOICE_AUDIO_CACHE.keys() if k[0] == uid and k[1] == agent_id]:
            _VOICE_AUDIO_CACHE.pop(key, None)
        for key in [k for k in _CALLBACK_AUDIO_CACHE.keys() if k[0] == uid and k[1] == agent_id]:
            _CALLBACK_AUDIO_CACHE.pop(key, None)
        store_dir = _voice_audio_storage_dir()
        if store_dir is not None:
            _purge_voice_audio_disk(store_dir, uid=uid, agent_id=agent_id)


def invalidate_user_external_agent_caches(uid: str) -> None:
    with _DISCOVERY_CACHE_LOCK:
        for key in [k for k in _DISCOVERY_CACHE.keys() if k[0] == uid]:
            _DISCOVERY_CACHE.pop(key, None)
    with _AVATAR_CACHE_LOCK:
        for key in [k for k in _AVATAR_CACHE.keys() if k[0] == uid]:
            _AVATAR_CACHE.pop(key, None)
    with _VOICE_AUDIO_CACHE_LOCK:
        for key in [k for k in _VOICE_AUDIO_CACHE.keys() if k[0] == uid]:
            _VOICE_AUDIO_CACHE.pop(key, None)
        for key in [k for k in _CALLBACK_AUDIO_CACHE.keys() if k[0] == uid]:
            _CALLBACK_AUDIO_CACHE.pop(key, None)
        store_dir = _voice_audio_storage_dir()
        if store_dir is not None:
            _purge_voice_audio_disk(store_dir, uid=uid)


def _auth_fingerprint(encrypted_header: Optional[str]) -> str:
    if not encrypted_header:
        return ''
    return hashlib.sha256(encrypted_header.encode('utf-8')).hexdigest()[:16]


def _discovery_cache_key(uid: str, record: ExternalAgentRecord) -> tuple[str, str, str, str, str]:
    return (
        uid,
        record.id,
        record.adapter,
        record.endpoint_url,
        _auth_fingerprint(record.auth_header_encrypted),
    )


def _openai_baseline_metadata(*, reachable: Optional[bool] = None, error: Optional[str] = None) -> ExternalAgentDiscoveredMetadata:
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


def _remind_fallback_metadata(error: str) -> ExternalAgentDiscoveredMetadata:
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


def _resolve_manifest_avatar_url(endpoint_url: str, raw_avatar_url: Any) -> Optional[str]:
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


def _parse_agent_manifest(endpoint_url: str, payload: Any) -> ExternalAgentDiscoveredMetadata:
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
    display_name = raw_display_name.strip() if isinstance(raw_display_name, str) and raw_display_name.strip() else None

    raw_voice_id = payload.get('voice_id')
    voice_id = raw_voice_id.strip() if isinstance(raw_voice_id, str) and raw_voice_id.strip() else None

    avatar_url = _resolve_manifest_avatar_url(endpoint_url, payload.get('avatar_url'))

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


def _manifest_url(endpoint_url: str) -> str:
    return f"{endpoint_url.rstrip('/')}/agent.json"


def _openai_probe_url(endpoint_url: str) -> str:
    base = endpoint_url.rstrip('/')
    if base.endswith('/chat/completions'):
        return base[: -len('/chat/completions')] + '/models'
    if base.endswith('/v1'):
        return f'{base}/models'
    return f'{base}/v1/models'


def _same_origin(url_a: str, url_b: str) -> bool:
    a = urlparse(url_a)
    b = urlparse(url_b)
    port_a = a.port or (443 if a.scheme == 'https' else 80)
    port_b = b.port or (443 if b.scheme == 'https' else 80)
    return a.scheme.lower() == b.scheme.lower() and (a.hostname or '').lower() == (b.hostname or '').lower() and port_a == port_b


def _safe_http_error_summary(exc: Exception) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return 'Connection timed out'
    if isinstance(exc, httpx.ConnectError):
        return 'Failed to connect to endpoint'
    if isinstance(exc, httpx.HTTPError):
        return f'HTTP transport error ({exc.__class__.__name__})'
    if isinstance(exc, ExternalAgentCryptoError):
        return 'Stored agent credentials could not be decrypted'
    return 'Agent discovery failed'


def _make_http_client(timeout: float) -> httpx.AsyncClient:
    return make_safe_async_client(timeout)


async def _fetch_agent_manifest(
    uid: str,
    record: ExternalAgentRecord,
    *,
    timeout: float,
) -> tuple[ExternalAgentDiscoveredMetadata, Optional[int], Optional[str]]:
    probe_url = _manifest_url(record.endpoint_url)
    try:
        headers = {'Accept': 'application/json'}
        headers.update(external_agents_db.get_decrypted_auth_headers(uid, record))
    except ExternalAgentCryptoError as exc:
        err = _safe_http_error_summary(exc)
        return _remind_fallback_metadata(err), None, err

    try:
        async with _make_http_client(timeout) as client:
            resp = await client.get(probe_url, headers=headers)
    except Exception as exc:
        err = _safe_http_error_summary(exc)
        return _remind_fallback_metadata(err), None, err

    if resp.status_code != 200:
        err = f'Manifest returned HTTP {resp.status_code}'
        return _remind_fallback_metadata(err), resp.status_code, err

    if len(resp.content) > _MAX_MANIFEST_BYTES:
        err = 'Manifest response exceeds maximum allowed size'
        return _remind_fallback_metadata(err), resp.status_code, err

    try:
        payload = resp.json()
        discovered = _parse_agent_manifest(record.endpoint_url, payload)
        return discovered, resp.status_code, None
    except Exception:
        err = 'Invalid agent.json manifest payload'
        return _remind_fallback_metadata(err), resp.status_code, err


async def discover_agent_metadata(
    uid: str,
    record: ExternalAgentRecord,
    *,
    force_refresh: bool = False,
    timeout: float = _DISCOVERY_TIMEOUT_SECONDS,
) -> ExternalAgentDiscoveredMetadata:
    if record.adapter == 'openai':
        return _openai_baseline_metadata()

    cache_key = _discovery_cache_key(uid, record)
    now_mono = time.monotonic()
    if not force_refresh:
        with _DISCOVERY_CACHE_LOCK:
            cached = _DISCOVERY_CACHE.get(cache_key)
        if cached is not None:
            expires_at, metadata = cached
            if now_mono < expires_at:
                return metadata

    discovered, _status_code, _err = await _fetch_agent_manifest(uid, record, timeout=timeout)
    ttl = (
        _float_env('EXTERNAL_AGENT_DISCOVERY_TTL_SECONDS', _DEFAULT_DISCOVERY_TTL_SECONDS)
        if discovered.source == 'manifest'
        else _DEFAULT_DISCOVERY_ERROR_TTL_SECONDS
    )
    with _DISCOVERY_CACHE_LOCK:
        _DISCOVERY_CACHE[cache_key] = (time.monotonic() + ttl, discovered)
    return discovered


def _to_response(record: ExternalAgentRecord, discovered: ExternalAgentDiscoveredMetadata) -> ExternalAgentResponse:
    effective_avatar_url = record.avatar_override_url or discovered.avatar_url
    effective_voice_id = record.voice_override_id or discovered.voice_id
    return ExternalAgentResponse(
        id=record.id,
        name=record.name,
        adapter=record.adapter,
        endpoint_url=record.endpoint_url,
        has_auth_header=bool(record.auth_header_encrypted),
        model=record.model,
        is_default=record.is_default,
        thread_mode=record.thread_mode,
        avatar_override_url=record.avatar_override_url,
        voice_override_id=record.voice_override_id,
        effective_avatar_url=effective_avatar_url,
        avatar_thumbnail_path=f'/v1/external-agents/{record.id}/avatar' if effective_avatar_url else None,
        effective_voice_id=effective_voice_id,
        discovered=discovered,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _render_watch_safe_thumbnail(image_bytes: bytes) -> bytes:
    with Image.open(BytesIO(image_bytes)) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode not in ('RGB', 'RGBA'):
            img = img.convert('RGBA')
        fitted = ImageOps.fit(img, _AVATAR_SIZE, method=Image.Resampling.LANCZOS)
        out = BytesIO()
        fitted.save(out, format='PNG', optimize=True)
        return out.getvalue()


@router.get('/v1/external-agents', response_model=list[ExternalAgentResponse], tags=['external-agents'])
async def list_external_agents_endpoint(
    refresh: bool = False,
    uid: str = Depends(get_current_user_id),
) -> list[ExternalAgentResponse]:
    records = await run_blocking(db_executor, external_agents_db.list_external_agents, uid)
    if not records:
        return []
    discovered_list = await asyncio.gather(
        *(discover_agent_metadata(uid, record, force_refresh=refresh) for record in records)
    )
    return [_to_response(record, discovered) for record, discovered in zip(records, discovered_list)]


@router.get('/v1/external-agents/{agent_id}', response_model=ExternalAgentResponse, tags=['external-agents'])
async def get_external_agent_endpoint(
    agent_id: str,
    refresh: bool = False,
    uid: str = Depends(get_current_user_id),
) -> ExternalAgentResponse:
    record = await run_blocking(db_executor, external_agents_db.get_external_agent, uid, agent_id)
    if record is None:
        raise HTTPException(status_code=404, detail='External agent not found')
    discovered = await discover_agent_metadata(uid, record, force_refresh=refresh)
    return _to_response(record, discovered)


@router.post('/v1/external-agents', response_model=ExternalAgentResponse, status_code=201, tags=['external-agents'])
async def create_external_agent_endpoint(
    body: ExternalAgentCreate,
    uid: str = Depends(get_current_user_id),
) -> ExternalAgentResponse:
    try:
        record = await run_blocking(db_executor, external_agents_db.create_external_agent, uid, body)
    except ExternalAgentCryptoError as exc:
        logger.error('Failed to encrypt external agent secret for uid=%s: %s', uid, exc)
        raise HTTPException(status_code=500, detail='Server encryption configuration error') from exc
    discovered = await discover_agent_metadata(uid, record, force_refresh=True)
    return _to_response(record, discovered)


@router.patch('/v1/external-agents/{agent_id}', response_model=ExternalAgentResponse, tags=['external-agents'])
async def update_external_agent_endpoint(
    agent_id: str,
    body: ExternalAgentUpdate,
    uid: str = Depends(get_current_user_id),
) -> ExternalAgentResponse:
    try:
        record = await run_blocking(db_executor, external_agents_db.update_external_agent, uid, agent_id, body)
    except ExternalAgentCryptoError as exc:
        logger.error('Failed to encrypt external agent secret for uid=%s: %s', uid, exc)
        raise HTTPException(status_code=500, detail='Server encryption configuration error') from exc
    if record is None:
        raise HTTPException(status_code=404, detail='External agent not found')
    invalidate_agent_caches(uid, agent_id)
    discovered = await discover_agent_metadata(uid, record, force_refresh=True)
    return _to_response(record, discovered)


@router.delete('/v1/external-agents/{agent_id}', status_code=204, tags=['external-agents'])
async def delete_external_agent_endpoint(
    agent_id: str,
    uid: str = Depends(get_current_user_id),
) -> Response:
    deleted = await run_blocking(db_executor, external_agents_db.delete_external_agent, uid, agent_id)
    if not deleted:
        raise HTTPException(status_code=404, detail='External agent not found')
    invalidate_agent_caches(uid, agent_id)
    return Response(status_code=204)


@router.post('/v1/external-agents/{agent_id}/test', response_model=ExternalAgentTestResult, tags=['external-agents'])
async def test_external_agent_endpoint(
    agent_id: str,
    uid: str = Depends(get_current_user_id),
) -> ExternalAgentTestResult:
    record = await run_blocking(db_executor, external_agents_db.get_external_agent, uid, agent_id)
    if record is None:
        raise HTTPException(status_code=404, detail='External agent not found')

    invalidate_agent_caches(uid, agent_id)
    started = time.perf_counter()

    if record.adapter == 'remind_agent':
        probe_url = _manifest_url(record.endpoint_url)
        discovered, status_code, error = await _fetch_agent_manifest(uid, record, timeout=_PROBE_TIMEOUT_SECONDS)
        latency_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
        if discovered.source == 'manifest':
            ttl = _float_env('EXTERNAL_AGENT_DISCOVERY_TTL_SECONDS', _DEFAULT_DISCOVERY_TTL_SECONDS)
            with _DISCOVERY_CACHE_LOCK:
                _DISCOVERY_CACHE[_discovery_cache_key(uid, record)] = (time.monotonic() + ttl, discovered)
        return ExternalAgentTestResult(
            agent_id=record.id,
            adapter=record.adapter,
            ok=discovered.source == 'manifest',
            status_code=status_code,
            latency_ms=latency_ms,
            probe_url=probe_url,
            discovered=discovered,
            features=discovered.features,
            error=error,
        )

    probe_url = _openai_probe_url(record.endpoint_url)
    try:
        headers = {'Accept': 'application/json'}
        headers.update(external_agents_db.get_decrypted_auth_headers(uid, record))
    except ExternalAgentCryptoError as exc:
        latency_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
        err = _safe_http_error_summary(exc)
        discovered = _openai_baseline_metadata(reachable=False, error=err)
        return ExternalAgentTestResult(
            agent_id=record.id,
            adapter=record.adapter,
            ok=False,
            status_code=None,
            latency_ms=latency_ms,
            probe_url=probe_url,
            discovered=discovered,
            features=discovered.features,
            error=err,
        )

    status_code: Optional[int] = None
    error: Optional[str] = None
    ok = False
    try:
        async with _make_http_client(_PROBE_TIMEOUT_SECONDS) as client:
            resp = await client.get(probe_url, headers=headers)
        status_code = resp.status_code
        if 200 <= status_code < 300:
            ok = True
        else:
            error = f'Endpoint returned HTTP {status_code}'
    except Exception as exc:
        error = _safe_http_error_summary(exc)

    latency_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
    discovered = _openai_baseline_metadata(reachable=ok, error=error)
    return ExternalAgentTestResult(
        agent_id=record.id,
        adapter=record.adapter,
        ok=ok,
        status_code=status_code,
        latency_ms=latency_ms,
        probe_url=probe_url,
        discovered=discovered,
        features=discovered.features,
        error=error,
    )


@router.get('/v1/external-agents/{agent_id}/avatar', tags=['external-agents'])
async def get_external_agent_avatar_endpoint(
    agent_id: str,
    uid: str = Depends(get_current_user_id),
) -> Response:
    record = await run_blocking(db_executor, external_agents_db.get_external_agent, uid, agent_id)
    if record is None:
        raise HTTPException(status_code=404, detail='External agent not found')

    source_url = record.avatar_override_url
    if not source_url:
        discovered = await discover_agent_metadata(uid, record)
        source_url = discovered.avatar_url
    if not source_url:
        raise HTTPException(status_code=404, detail='No avatar configured for external agent')

    cache_key = (uid, record.id, source_url)
    with _AVATAR_CACHE_LOCK:
        cached_png = _AVATAR_CACHE.get(cache_key)
    if cached_png is not None:
        return Response(
            content=cached_png,
            media_type='image/png',
            headers={'Cache-Control': 'private, max-age=300'},
        )

    headers: dict[str, str] = {'Accept': 'image/*'}
    same_origin = _same_origin(source_url, record.endpoint_url)
    # Only attach the agent's auth credentials when fetching from the agent's own origin.
    if record.auth_header_encrypted and same_origin:
        try:
            headers.update(external_agents_db.get_decrypted_auth_headers(uid, record))
        except ExternalAgentCryptoError as exc:
            raise HTTPException(status_code=500, detail='Stored agent credentials could not be decrypted') from exc

    try:
        async with _make_http_client(_AVATAR_TIMEOUT_SECONDS) as client:
            resp = await client.get(source_url, headers=headers)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=_safe_http_error_summary(exc)) from exc

    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail='Upstream avatar not found')
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f'Upstream avatar returned HTTP {resp.status_code}')
    if len(resp.content) > _MAX_AVATAR_BYTES:
        raise HTTPException(status_code=502, detail='Upstream avatar exceeds maximum allowed size')

    try:
        png_bytes = _render_watch_safe_thumbnail(resp.content)
    except Exception as exc:
        raise HTTPException(status_code=502, detail='Upstream avatar is not a valid image') from exc

    with _AVATAR_CACHE_LOCK:
        _AVATAR_CACHE[cache_key] = png_bytes

    return Response(
        content=png_bytes,
        media_type='image/png',
        headers={'Cache-Control': 'private, max-age=300'},
    )


def _parse_bool_flag(value: Optional[str], *, default: bool) -> bool:
    if value is None:
        return default
    lowered = value.strip().lower()
    if lowered in ('1', 'true', 'yes', 'on'):
        return True
    if lowered in ('0', 'false', 'no', 'off'):
        return False
    return default


def _parse_int_param(value: Optional[str], *, default: int, minimum: int, maximum: int, name: str) -> int:
    if value is None or not str(value).strip():
        return default
    try:
        parsed = int(str(value).strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f'Invalid {name}') from exc
    if parsed < minimum or parsed > maximum:
        raise HTTPException(status_code=400, detail=f'{name} must be between {minimum} and {maximum}')
    return parsed


async def _decode_voice_turn_audio_to_pcm(
    audio_bytes: bytes,
    *,
    filename: Optional[str] = None,
    content_type: str = '',
    encoding: Optional[str] = None,
    sample_rate: int = 16000,
    channels: int = 1,
) -> tuple[bytes, int, int]:
    """Decode WAV, Ogg/Opus, WebM, or raw linear16 audio to linear16 PCM for STT."""
    if not audio_bytes:
        raise HTTPException(status_code=400, detail='No audio data provided')

    normalized_encoding = (encoding or '').strip().lower()
    normalized_ct = content_type.split(';', 1)[0].strip().lower()
    suffix = os.path.splitext(filename or '')[1].lower()

    is_wav = (
        (len(audio_bytes) >= 12 and audio_bytes[:4] == b'RIFF' and audio_bytes[8:12] == b'WAVE')
        or normalized_encoding == 'wav'
        or normalized_ct in ('audio/wav', 'audio/x-wav', 'audio/wave')
        or suffix == '.wav'
    )
    if normalized_encoding == 'linear16' and not is_wav:
        return audio_bytes, sample_rate, channels

    if is_wav:
        try:
            with wave.open(BytesIO(audio_bytes), 'rb') as wf:
                wf_channels = wf.getnchannels()
                wf_rate = wf.getframerate()
                wf_width = wf.getsampwidth()
                wf_comp = wf.getcomptype()
                if wf_width == 2 and wf_comp == 'NONE' and 1 <= wf_channels <= 2 and 8000 <= wf_rate <= 48000:
                    pcm = wf.readframes(wf.getnframes())
                    if pcm:
                        return pcm, wf_rate, wf_channels
        except wave.Error:
            pass

    try:
        proc = await asyncio.create_subprocess_exec(
            'ffmpeg',
            '-hide_banner',
            '-loglevel',
            'error',
            '-i',
            'pipe:0',
            '-f',
            's16le',
            '-acodec',
            'pcm_s16le',
            '-ar',
            '16000',
            '-ac',
            '1',
            'pipe:1',
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _stderr = await asyncio.wait_for(proc.communicate(input=audio_bytes), timeout=30.0)
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=400, detail='Audio decoding timed out') from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail='Audio decoder unavailable') from exc

    if proc.returncode != 0 or not stdout:
        raise HTTPException(status_code=400, detail='Invalid or unsupported audio clip')
    return stdout, 16000, 1


def _sse_event(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"


def _store_voice_audio(
    uid: str,
    agent_id: str,
    audio_bytes: bytes,
    content_type: str,
    *,
    persistent_callback: bool = False,
) -> str:
    audio_id = str(uuid.uuid4())
    ttl = (
        _float_env('EXTERNAL_AGENT_CALLBACK_AUDIO_TTL_SECONDS', _DEFAULT_CALLBACK_AUDIO_TTL_SECONDS)
        if persistent_callback
        else _float_env('EXTERNAL_AGENT_VOICE_AUDIO_TTL_SECONDS', _DEFAULT_VOICE_AUDIO_TTL_SECONDS)
    )
    with _VOICE_AUDIO_CACHE_LOCK:
        store_dir = _voice_audio_storage_dir()
        if store_dir is not None:
            bin_path = store_dir / f'{audio_id}.bin'
            meta_path = store_dir / f'{audio_id}.json'
            tmp_bin = store_dir / f'{audio_id}.bin.tmp'
            tmp_meta = store_dir / f'{audio_id}.json.tmp'
            try:
                tmp_bin.write_bytes(audio_bytes)
                tmp_bin.replace(bin_path)
                meta = {
                    'uid': uid,
                    'agent_id': agent_id,
                    'content_type': content_type,
                    'expires_at': time.time() + ttl,
                    'size': len(audio_bytes),
                }
                tmp_meta.write_text(json.dumps(meta), encoding='utf-8')
                tmp_meta.replace(meta_path)
                _prune_voice_audio_disk(store_dir, max_bytes=_voice_audio_budget_bytes())
                return f'/v1/external-agents/{agent_id}/voice-audio/{audio_id}'
            except OSError:
                tmp_bin.unlink(missing_ok=True)
                tmp_meta.unlink(missing_ok=True)
        cache = _CALLBACK_AUDIO_CACHE if persistent_callback else _VOICE_AUDIO_CACHE
        cache[(uid, agent_id, audio_id)] = (audio_bytes, content_type)
    return f'/v1/external-agents/{agent_id}/voice-audio/{audio_id}'


def _load_voice_audio(uid: str, agent_id: str, audio_id: str) -> Optional[tuple[bytes, str]]:
    if not _VOICE_AUDIO_ID_RE.fullmatch(audio_id):
        return None
    key = (uid, agent_id, audio_id)
    with _VOICE_AUDIO_CACHE_LOCK:
        entry = _VOICE_AUDIO_CACHE.get(key) or _CALLBACK_AUDIO_CACHE.get(key)
        if entry is not None:
            return entry
        store_dir = _voice_audio_storage_dir()
        if store_dir is None:
            return None
        meta_path = store_dir / f'{audio_id}.json'
        bin_path = store_dir / f'{audio_id}.bin'
        if not meta_path.is_file() or not bin_path.is_file():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
            if float(meta.get('expires_at', 0.0)) <= time.time():
                meta_path.unlink(missing_ok=True)
                bin_path.unlink(missing_ok=True)
                return None
            if meta.get('uid') != uid or meta.get('agent_id') != agent_id:
                return None
            return bin_path.read_bytes(), str(meta.get('content_type') or 'audio/mpeg')
        except Exception:
            return None


def _spawn_background_voice_task(coro: Any) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro)
    _BACKGROUND_VOICE_TASKS.add(task)

    def _on_done(done_task: asyncio.Task[Any]) -> None:
        _BACKGROUND_VOICE_TASKS.discard(done_task)
        if not done_task.cancelled():
            exc = done_task.exception()
            if exc is not None:
                logger.warning('Background voice task failed: %s', type(exc).__name__)

    task.add_done_callback(_on_done)
    return task


def _parse_optional_bool_flag(raw: Optional[str]) -> Optional[bool]:
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip().lower()
    if cleaned in {'1', 'true', 'yes', 'on'}:
        return True
    if cleaned in {'0', 'false', 'no', 'off'}:
        return False
    return None


def _parse_optional_float_param(
    raw: Optional[str],
    *,
    minimum: float,
    maximum: float,
    name: str,
) -> Optional[float]:
    if raw is None or not raw.strip():
        return None
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f'{name} must be a number') from exc
    if value < minimum or value > maximum:
        raise HTTPException(status_code=422, detail=f'{name} must be between {minimum} and {maximum}')
    return value


def _start_voice_stream_producer(
    uid: str,
    ctx: Any,
    adapter: Any,
) -> tuple[asyncio.Queue[tuple[str, Any]], asyncio.Task[Any]]:
    event_queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    async def _pump() -> None:
        try:
            async for event in stream_external_agent_turn_events(
                uid,
                ctx,
                platform='voice_turn',
                adapter=adapter,
            ):
                await event_queue.put(('event', event))
            await event_queue.put(('eof', None))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await event_queue.put(('error', exc))

    return event_queue, _spawn_background_voice_task(_pump())


async def _watch_client_disconnect(request: Request) -> None:
    # Starlette's BaseHTTPMiddleware breaks request.is_disconnected() by cancelling its
    # receive before the task-group checkpoint can deliver http.disconnect. Awaiting
    # request.receive() directly after the upload is drained observes real disconnects
    # through BaseHTTPMiddleware.
    receive = getattr(request, 'receive', None)
    if callable(receive):
        while True:
            msg = await receive()
            if isinstance(msg, dict) and msg.get('type') == 'http.disconnect':
                return
    while not await request.is_disconnected():
        await asyncio.sleep(0.25)


async def _finalize_background_voice_job(
    uid: str,
    record: ExternalAgentRecord,
    ctx: Any,
    adapter: Any,
    discovered: ExternalAgentDiscoveredMetadata,
    *,
    voice_id: Optional[str],
    tts_format: str,
    job_id: str,
    event_queue: asyncio.Queue[tuple[str, Any]],
    producer_task: asyncio.Task[Any],
    source_device: Optional[str] = None,
    initial_accumulated: Optional[list[str]] = None,
    initial_final_text: Optional[str] = None,
    initial_thread_id: Optional[str] = None,
) -> None:
    accumulated = list(initial_accumulated or [])
    final_text = initial_final_text
    returned_thread_id = initial_thread_id
    try:
        while True:
            kind, payload = await event_queue.get()
            if kind == 'eof':
                break
            if kind == 'error':
                raise payload
            event = payload
            if event.type == 'approval_request':
                await run_blocking(db_executor, enqueue_turn_approval_event, uid, ctx, event)
            elif event.type == 'delta' and event.text:
                accumulated.append(event.text)
            elif event.type == 'done':
                final_text = event.text if event.text is not None else ''.join(accumulated)
                returned_thread_id = event.external_thread_id

        reply_text = (final_text if final_text is not None else ''.join(accumulated)).strip()
        if not reply_text:
            raise ExternalAgentError('External agent returned an empty response.', code='empty_answer')

        ai_message, _resolved_thread_id = await run_blocking(
            db_executor,
            finalize_external_agent_turn,
            uid,
            ctx,
            reply_text,
            external_thread_id=returned_thread_id,
        )

        spoken_report = summarize_for_spoken_callback(reply_text)
        audio_url: Optional[str] = None
        audio_ct: Optional[str] = None
        try:
            speech = await synthesize_external_agent_speech(
                uid,
                spoken_report,
                record,
                adapter,
                discovered=discovered,
                voice_override=voice_id,
                response_format=tts_format,
            )
            audio_url = _store_voice_audio(
                uid,
                record.id,
                speech.audio,
                speech.content_type,
                persistent_callback=True,
            )
            audio_ct = speech.content_type
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                'Background callback TTS failed for agent=%s job=%s: %s',
                record.id,
                job_id,
                type(exc).__name__,
            )

        await run_blocking(
            db_executor,
            lambda: create_and_notify_ring(
                uid,
                agent_id=record.id,
                agent_name=record.name,
                reason='callback_ready',
                title=f'{record.name} is ready',
                message=format_ring_preview(reply_text),
                audio_url=audio_url,
                audio_content_type=audio_ct,
                chat_session_id=ctx.chat_session.id,
                message_id=ai_message.id,
                reply_text=reply_text[:600],
                source_device=source_device,
                priority='normal',
                ttl_seconds=1800,
            ),
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning('Background voice job=%s failed for agent=%s: %s', job_id, record.id, type(exc).__name__)
        err_msg = safe_error_for_chat(exc)
        try:
            await run_blocking(
                db_executor,
                lambda: create_and_notify_ring(
                    uid,
                    agent_id=record.id,
                    agent_name=record.name,
                    reason='alert',
                    title=f"{record.name} couldn't finish",
                    message=err_msg[:400],
                    chat_session_id=ctx.chat_session.id,
                    source_device=source_device,
                    priority='normal',
                    ttl_seconds=900,
                ),
            )
        except Exception:
            pass
    finally:
        if not producer_task.done():
            try:
                await producer_task
            except Exception:
                pass


@router.post('/v1/external-agents/{agent_id}/warm', tags=['external-agents'])
async def warm_external_agent_endpoint(
    agent_id: str,
    uid: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Best-effort pre-warm of agent manifest cache and dedicated bridge thread before a voice turn."""
    if agent_id == BUILTIN_REMIND_AGENT_ID:
        return {
            'ok': True,
            'agent_id': BUILTIN_REMIND_AGENT_ID,
            'manifest_source': 'builtin',
            'bridge_warmed': True,
        }
    record = await run_blocking(db_executor, external_agents_db.get_external_agent, uid, agent_id)
    if record is None:
        raise HTTPException(status_code=404, detail='External agent not found')

    discovered = await discover_agent_metadata(uid, record)
    bridge_warmed = False
    if record.adapter == 'remind_agent' and record.endpoint_url:
        warm_url = f"{record.endpoint_url.rstrip('/')}/warm"
        headers: dict[str, str] = {'Content-Type': 'application/json'}
        try:
            headers.update(external_agents_db.get_decrypted_auth_headers(uid, record))
        except ExternalAgentCryptoError:
            pass
        try:
            timeout = httpx.Timeout(connect=2.0, read=2.0, write=2.0, pool=2.0)
            async with make_safe_async_client(timeout) as client:
                resp = await client.post(
                    warm_url,
                    json={'thread_mode': record.thread_mode or 'dedicated'},
                    headers=headers,
                )
                bridge_warmed = 200 <= resp.status_code < 300
        except Exception:
            bridge_warmed = False

    return {
        'ok': True,
        'agent_id': record.id,
        'manifest_source': discovered.source,
        'bridge_warmed': bridge_warmed,
    }


@router.get('/v1/external-agents/{agent_id}/voice-audio/{audio_id}', tags=['external-agents'])
async def get_external_agent_voice_audio_endpoint(
    agent_id: str,
    audio_id: str,
    uid: str = Depends(get_current_user_id),
) -> Response:
    entry = _load_voice_audio(uid, agent_id, audio_id)
    if entry is None:
        raise HTTPException(status_code=404, detail='Synthesized voice audio not found or expired')
    audio_bytes, content_type = entry
    return Response(
        content=audio_bytes,
        media_type=content_type,
        headers={'Cache-Control': 'private, max-age=300'},
    )


@router.post('/v1/external-agents/{agent_id}/voice-turn', tags=['external-agents'])
async def external_agent_voice_turn_endpoint(
    agent_id: str,
    request: Request,
    uid: str = Depends(get_current_user_id),
):
    """Accept an Opus/WAV audio clip, transcribe via configured STT, optionally triage
    with the fast voice front-desk (reply / live / delegate), run an Option A turn with
    async background detach + pre-synthesized callback ring on slow work, and return SSE
    or JSON."""
    is_builtin_remind = agent_id == BUILTIN_REMIND_AGENT_ID
    record: Optional[ExternalAgentRecord] = None
    if not is_builtin_remind:
        record = await run_blocking(db_executor, external_agents_db.get_external_agent, uid, agent_id)
        if record is None:
            raise HTTPException(status_code=404, detail='External agent not found')

    qp = request.query_params
    language: Optional[str] = qp.get('language')
    chat_session_id: Optional[str] = qp.get('chat_session_id')
    raw_thread_mode: Optional[str] = qp.get('thread_mode')
    voice_id: Optional[str] = qp.get('voice_id')
    raw_stream: Optional[str] = qp.get('stream')
    raw_stream_audio: Optional[str] = qp.get('stream_audio')
    raw_include_audio: Optional[str] = qp.get('include_audio')
    raw_frontdesk: Optional[str] = qp.get('frontdesk')
    raw_detach_seconds: Optional[str] = qp.get('detach_after_seconds')
    raw_source_device: Optional[str] = qp.get('source_device')
    encoding: Optional[str] = qp.get('encoding')
    raw_sample_rate: Optional[str] = qp.get('sample_rate')
    raw_channels: Optional[str] = qp.get('channels')
    tts_format: str = (qp.get('response_format') or 'mp3').strip().lower()

    content_type = request.headers.get('content-type', '')
    filename: Optional[str] = None
    audio_bytes: bytes = b''

    if 'multipart/form-data' in content_type.lower():
        form = await request.form()
        upload = None
        for field_name in ('file', 'audio', 'files'):
            candidate = form.get(field_name)
            if candidate is not None and hasattr(candidate, 'read'):
                upload = candidate
                break
        if upload is None:
            raise HTTPException(status_code=400, detail='No audio file provided')
        filename = getattr(upload, 'filename', None)
        content_type = getattr(upload, 'content_type', None) or ''
        audio_bytes = await upload.read(_MAX_VOICE_TURN_AUDIO_BYTES + 1)
        if len(audio_bytes) > _MAX_VOICE_TURN_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail='Audio clip exceeds maximum allowed size')

        def _form_str(key: str, current: Optional[str]) -> Optional[str]:
            val = form.get(key)
            return val if isinstance(val, str) else current

        language = _form_str('language', language)
        chat_session_id = _form_str('chat_session_id', chat_session_id)
        raw_thread_mode = _form_str('thread_mode', raw_thread_mode)
        voice_id = _form_str('voice_id', voice_id)
        raw_stream = _form_str('stream', raw_stream)
        raw_stream_audio = _form_str('stream_audio', raw_stream_audio)
        raw_include_audio = _form_str('include_audio', raw_include_audio)
        raw_frontdesk = _form_str('frontdesk', raw_frontdesk)
        raw_detach_seconds = _form_str('detach_after_seconds', raw_detach_seconds)
        raw_source_device = _form_str('source_device', raw_source_device)
        encoding = _form_str('encoding', encoding)
        raw_sample_rate = _form_str('sample_rate', raw_sample_rate)
        raw_channels = _form_str('channels', raw_channels)
        form_tts_fmt = _form_str('response_format', None)
        if form_tts_fmt:
            tts_format = form_tts_fmt.strip().lower()
    else:
        content_length = request.headers.get('content-length')
        if content_length:
            try:
                if int(content_length) > _MAX_VOICE_TURN_AUDIO_BYTES:
                    raise HTTPException(status_code=413, detail='Audio clip exceeds maximum allowed size')
            except ValueError as exc:
                raise HTTPException(status_code=400, detail='Invalid Content-Length header') from exc
        audio_bytes = await request.body()
        if len(audio_bytes) > _MAX_VOICE_TURN_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail='Audio clip exceeds maximum allowed size')

    if not audio_bytes:
        raise HTTPException(status_code=400, detail='No audio data provided')

    if tts_format not in ('mp3', 'wav'):
        raise HTTPException(status_code=422, detail='response_format must be mp3 or wav')

    normalized_thread_mode = normalize_thread_mode(raw_thread_mode)
    sample_rate = _parse_int_param(raw_sample_rate, default=16000, minimum=8000, maximum=48000, name='sample_rate')
    channels = _parse_int_param(raw_channels, default=1, minimum=1, maximum=2, name='channels')
    include_audio = _parse_bool_flag(raw_include_audio, default=True)
    frontdesk_enabled = is_frontdesk_enabled(_parse_optional_bool_flag(raw_frontdesk))
    detach_after_seconds = resolve_detach_seconds(
        _parse_optional_float_param(raw_detach_seconds, minimum=0.0, maximum=120.0, name='detach_after_seconds')
    )
    normalized_source = (raw_source_device or '').strip().lower()
    if normalized_source not in ('watch', 'phone'):
        device_model = (request.headers.get('x-omi-device-model') or '').strip().lower()
        normalized_source = 'watch' if 'wear' in device_model else ''
    resolved_source_device: Optional[str] = normalized_source or None
    accept_header = request.headers.get('accept', '').lower()
    wants_stream = _parse_bool_flag(raw_stream, default=('text/event-stream' in accept_header))
    wants_stream_audio = wants_stream and include_audio and _parse_bool_flag(raw_stream_audio, default=False)

    pcm_bytes, pcm_sr, pcm_ch = await _decode_voice_turn_audio_to_pcm(
        audio_bytes,
        filename=filename,
        content_type=content_type,
        encoding=encoding,
        sample_rate=sample_rate,
        channels=channels,
    )
    resolved_language = await run_blocking(db_executor, resolve_voice_message_language, uid, language)
    try:
        transcript, _detected_language = await run_blocking(
            sync_executor,
            transcribe_pcm_bytes,
            pcm_bytes,
            uid,
            language=resolved_language,
            encoding='linear16',
            sample_rate=pcm_sr,
            channels=pcm_ch,
        )
    except TranscriptionFailure as failure:
        raise HTTPException(status_code=failure.status_code, detail=failure.as_detail()) from failure

    cleaned_transcript = (transcript or '').strip()
    if not cleaned_transcript:
        if wants_stream:
            async def _no_speech_stream():
                yield _sse_event('error', {'error': 'no_speech', 'message': 'No speech was detected.'})

            return StreamingResponse(_no_speech_stream(), media_type='text/event-stream')
        raise HTTPException(status_code=422, detail='No speech detected')

    if is_builtin_remind:
        return await _handle_builtin_remind_voice_turn(
            uid=uid,
            request=request,
            cleaned_transcript=cleaned_transcript,
            chat_session_id=chat_session_id,
            voice_id=voice_id,
            tts_format=tts_format,
            include_audio=include_audio,
            wants_stream=wants_stream,
            wants_stream_audio=wants_stream_audio,
        )

    assert record is not None
    ctx = await run_blocking(
        db_executor,
        prepare_external_agent_turn,
        uid,
        record,
        cleaned_transcript,
        chat_session_id=chat_session_id,
        thread_mode_override=normalized_thread_mode,
        persist_user_message=True,
    )
    adapter = create_external_agent_adapter(record, uid=uid)
    discovered = await discover_agent_metadata(uid, record)

    decision = FrontdeskDecision(action='live')
    if frontdesk_enabled:
        recent_history = ctx.history[-6:] if ctx.history else await run_blocking(
            db_executor,
            lambda: _load_mirrored_openai_history(uid, ctx.chat_session.id, limit=6),
        )
        decision = await frontdesk_decide(
            cleaned_transcript,
            agent_name=record.name,
            recent_messages=recent_history,
        )

    last_synthesized_speech: list[Any] = [None]

    async def _synthesize_reply_audio(
        reply_text: str,
    ) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str], Optional[str], Optional[str]]:
        try:
            speech = await synthesize_external_agent_speech(
                uid,
                reply_text,
                record,
                adapter,
                discovered=discovered,
                voice_override=voice_id,
                response_format=tts_format,
            )
        except asyncio.CancelledError:
            raise
        except (ExternalAgentTtsError, Exception) as exc:
            err_msg = str(exc) if isinstance(exc, ExternalAgentTtsError) else 'TTS synthesis failed.'
            logger.warning('Voice-turn TTS failed for agent=%s uid=%s: %s', record.id, uid, err_msg)
            return None, None, None, None, None, err_msg

        last_synthesized_speech[0] = speech
        audio_url = _store_voice_audio(uid, record.id, speech.audio, speech.content_type)
        audio_b64 = base64.b64encode(speech.audio).decode('ascii') if include_audio else None
        return audio_url, audio_b64, speech.content_type, speech.source, speech.voice_id, None

    async def _deliver_completed_reply_as_ring(
        reply_text: str,
        *,
        returned_thread_id: Optional[str],
        existing_ai_message: Any,
        existing_speech: Any,
    ) -> None:
        try:
            ai_msg = existing_ai_message
            if ai_msg is None:
                ai_msg, _ = await run_blocking(
                    db_executor,
                    finalize_external_agent_turn,
                    uid,
                    ctx,
                    reply_text,
                    external_thread_id=returned_thread_id,
                )

            audio_url: Optional[str] = None
            audio_ct: Optional[str] = None
            speech = existing_speech
            if speech is None:
                try:
                    spoken_report = summarize_for_spoken_callback(reply_text)
                    speech = await synthesize_external_agent_speech(
                        uid,
                        spoken_report,
                        record,
                        adapter,
                        discovered=discovered,
                        voice_override=voice_id,
                        response_format=tts_format,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        'Detached completed-reply TTS failed for agent=%s uid=%s: %s',
                        record.id,
                        uid,
                        type(exc).__name__,
                    )
                    speech = None

            if speech is not None:
                audio_url = _store_voice_audio(
                    uid,
                    record.id,
                    speech.audio,
                    speech.content_type,
                    persistent_callback=True,
                )
                audio_ct = speech.content_type

            await run_blocking(
                db_executor,
                lambda: create_and_notify_ring(
                    uid,
                    agent_id=record.id,
                    agent_name=record.name,
                    reason='callback_ready',
                    title=f'{record.name} is ready',
                    message=format_ring_preview(reply_text),
                    audio_url=audio_url,
                    audio_content_type=audio_ct,
                    chat_session_id=ctx.chat_session.id,
                    message_id=getattr(ai_msg, 'id', None),
                    reply_text=reply_text[:600],
                    source_device=resolved_source_device,
                    priority='normal',
                    ttl_seconds=1800,
                ),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                'Detached completed-reply ring failed for agent=%s uid=%s: %s',
                record.id,
                uid,
                type(exc).__name__,
            )

    async def _build_delegated_response(
        ack_text: str,
        *,
        job_id: str,
        routing_mode: str,
    ) -> ExternalAgentVoiceTurnResponse:
        audio_url, audio_b64, audio_ct, tts_source, tts_voice, tts_error = await _synthesize_reply_audio(ack_text)
        return ExternalAgentVoiceTurnResponse(
            agent_id=record.id,
            chat_session_id=ctx.chat_session.id,
            external_thread_id=ctx.stored_external_thread_id,
            user_message_id=ctx.user_message.id,
            ai_message_id='',
            transcript=cleaned_transcript,
            reply_text=ack_text,
            delegated=True,
            job_id=job_id,
            routing_mode=routing_mode,
            audio_url=audio_url,
            audio_base64=audio_b64,
            audio_content_type=audio_ct,
            tts_source=tts_source,
            tts_voice_id=tts_voice,
            tts_error=tts_error,
        )

    if wants_stream:
        async def _voice_turn_sse():
            if decision.action == 'delegate':
                yield _sse_event(
                    'transcript',
                    {
                        'transcript': cleaned_transcript,
                        'agent_id': record.id,
                        'chat_session_id': ctx.chat_session.id,
                        'user_message_id': ctx.user_message.id,
                    },
                )
                job_id = uuid.uuid4().hex[:16]
                ack_text = decision.text or DEFAULT_DELEGATE_ACK
                event_queue, producer_task = _start_voice_stream_producer(uid, ctx, adapter)
                _spawn_background_voice_task(
                    _finalize_background_voice_job(
                        uid,
                        record,
                        ctx,
                        adapter,
                        discovered,
                        voice_id=voice_id,
                        tts_format=tts_format,
                        job_id=job_id,
                        event_queue=event_queue,
                        producer_task=producer_task,
                        source_device=resolved_source_device,
                    )
                )
                result = await _build_delegated_response(
                    ack_text,
                    job_id=job_id,
                    routing_mode='frontdesk_delegate',
                )
                if result.audio_url is not None:
                    yield _sse_event(
                        'audio',
                        {
                            'audio_url': result.audio_url,
                            'audio_base64': result.audio_base64,
                            'audio_content_type': result.audio_content_type,
                            'tts_source': result.tts_source,
                            'tts_voice_id': result.tts_voice_id,
                        },
                    )
                payload = result.model_dump(mode='json')
                yield _sse_event('delegated', payload)
                yield _sse_event('done', payload)
                return

            accumulated: list[str] = []
            final_text: Optional[str] = None
            returned_thread_id: Optional[str] = None
            event_queue, producer_task = _start_voice_stream_producer(uid, ctx, adapter)
            disconnect_task: asyncio.Task[None] = asyncio.create_task(_watch_client_disconnect(request))
            handed_off = False
            finished_stream = False
            delivered_done = False
            completed_reply_text: Optional[str] = None
            finalized_ai_message: Any = None
            first_delta_seen = False
            sentence_splitter = SentenceStreamSplitter() if wants_stream_audio else None
            tts_sem = asyncio.Semaphore(2)
            pending_tts: deque[tuple[int, str, asyncio.Task[Any]]] = deque()
            next_chunk_index = 0
            emitted_audio_chunks = 0
            first_chunk_meta: dict[str, Any] = {}
            # Detach window applies while waiting for the first text delta (tool/cold-boot wait);
            # once text is actively streaming, let the spoken reply finish instead of cutting mid-sentence.
            deadline = (time.monotonic() + detach_after_seconds) if detach_after_seconds > 0 else None

            def _client_disconnected_now() -> bool:
                return disconnect_task.done() and not disconnect_task.cancelled()

            def _enqueue_streaming_tts_sentence(sentence: str) -> None:
                nonlocal next_chunk_index
                cleaned = sentence.strip()
                if not cleaned:
                    return
                idx = next_chunk_index
                next_chunk_index += 1

                async def _synth_one() -> Any:
                    async with tts_sem:
                        try:
                            return await synthesize_external_agent_speech(
                                uid,
                                cleaned,
                                record,
                                adapter,
                                discovered=discovered,
                                voice_override=voice_id,
                                response_format=tts_format,
                            )
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            logger.warning(
                                'Streaming TTS chunk=%d failed for agent=%s: %s',
                                idx,
                                record.id,
                                type(exc).__name__,
                            )
                            return None

                pending_tts.append((idx, cleaned, asyncio.create_task(_synth_one())))

            def _build_audio_chunk_event(
                chunk_text: str,
                speech: Any,
                *,
                is_final: bool,
            ) -> Optional[str]:
                nonlocal emitted_audio_chunks
                if speech is None or not getattr(speech, 'audio', None):
                    return None
                chunk_idx = emitted_audio_chunks
                chunk_url = _store_voice_audio(uid, record.id, speech.audio, speech.content_type)
                chunk_b64 = (
                    base64.b64encode(speech.audio).decode('ascii')
                    if include_audio and len(speech.audio) <= 256 * 1024
                    else None
                )
                if not first_chunk_meta:
                    first_chunk_meta.update(
                        {
                            'audio_url': chunk_url,
                            'audio_content_type': speech.content_type,
                            'tts_source': speech.source,
                            'tts_voice_id': speech.voice_id,
                        }
                    )
                emitted_audio_chunks += 1
                return _sse_event(
                    'audio_chunk',
                    {
                        'chunk_index': chunk_idx,
                        'text': chunk_text,
                        'audio_url': chunk_url,
                        'audio_base64': chunk_b64,
                        'audio_content_type': speech.content_type,
                        'tts_source': speech.source,
                        'tts_voice_id': speech.voice_id,
                        'final': is_final,
                    },
                )

            try:
                if _client_disconnected_now():
                    raise asyncio.CancelledError()
                yield _sse_event(
                    'transcript',
                    {
                        'transcript': cleaned_transcript,
                        'agent_id': record.id,
                        'chat_session_id': ctx.chat_session.id,
                        'user_message_id': ctx.user_message.id,
                    },
                )
                while True:
                    # Emit any already-finished head TTS chunks immediately in strict order.
                    while pending_tts and pending_tts[0][2].done():
                        if _client_disconnected_now():
                            raise asyncio.CancelledError()
                        _, c_text, c_task = pending_tts.popleft()
                        c_speech = None if c_task.cancelled() else c_task.result()
                        ev_str = _build_audio_chunk_event(c_text, c_speech, is_final=False)
                        if ev_str is not None:
                            yield ev_str

                    if _client_disconnected_now():
                        raise asyncio.CancelledError()
                    wait_timeout: Optional[float] = None
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            handed_off = True
                            job_id = uuid.uuid4().hex[:16]
                            _spawn_background_voice_task(
                                _finalize_background_voice_job(
                                    uid,
                                    record,
                                    ctx,
                                    adapter,
                                    discovered,
                                    voice_id=voice_id,
                                    tts_format=tts_format,
                                    job_id=job_id,
                                    event_queue=event_queue,
                                    producer_task=producer_task,
                                    source_device=resolved_source_device,
                                    initial_accumulated=accumulated,
                                    initial_final_text=final_text,
                                    initial_thread_id=returned_thread_id,
                                )
                            )
                            result = await _build_delegated_response(
                                DEFAULT_TIMEOUT_DETACH_ACK,
                                job_id=job_id,
                                routing_mode='detached_timeout',
                            )
                            if result.audio_url is not None:
                                yield _sse_event(
                                    'audio',
                                    {
                                        'audio_url': result.audio_url,
                                        'audio_base64': result.audio_base64,
                                        'audio_content_type': result.audio_content_type,
                                        'tts_source': result.tts_source,
                                        'tts_voice_id': result.tts_voice_id,
                                    },
                                )
                            payload = result.model_dump(mode='json')
                            yield _sse_event('delegated', payload)
                            yield _sse_event('done', payload)
                            return
                        wait_timeout = remaining

                    queue_task: asyncio.Task[tuple[str, Any]] = asyncio.create_task(event_queue.get())
                    wait_set: set[asyncio.Task[Any]] = {queue_task, disconnect_task}
                    if pending_tts:
                        wait_set.add(pending_tts[0][2])
                    try:
                        done, _ = await asyncio.wait(
                            wait_set,
                            timeout=wait_timeout,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                    except BaseException:
                        if not queue_task.done():
                            queue_task.cancel()
                            try:
                                await queue_task
                            except BaseException:
                                pass
                        raise

                    if queue_task not in done:
                        queue_task.cancel()
                        try:
                            await queue_task
                        except BaseException:
                            pass
                        if _client_disconnected_now():
                            raise asyncio.CancelledError()
                        # Either head TTS chunk finished or deadline hit; next iteration drains head TTS or checks deadline.
                        continue

                    kind, payload = queue_task.result()

                    if kind == 'eof':
                        finished_stream = True
                        break
                    if kind == 'error':
                        finished_stream = True
                        raise payload

                    event = payload
                    if event.type == 'status' and event.text:
                        if _client_disconnected_now():
                            raise asyncio.CancelledError()
                        yield _sse_event('status', {'text': event.text})
                    elif event.type == 'tool':
                        if _client_disconnected_now():
                            raise asyncio.CancelledError()
                        yield _sse_event(
                            'tool',
                            {
                                'tool_name': event.tool_name,
                                'tool_status': event.tool_status,
                                'text': event.text,
                            },
                        )
                    elif event.type == 'approval_request':
                        appr_record = await run_blocking(db_executor, enqueue_turn_approval_event, uid, ctx, event)
                        if _client_disconnected_now():
                            raise asyncio.CancelledError()
                        if appr_record is not None:
                            yield _sse_event(
                                'approval_request',
                                {
                                    'approval_id': appr_record.id,
                                    'agent_id': record.id,
                                    'agent_name': record.name,
                                    'title': appr_record.title,
                                    'summary': appr_record.summary,
                                    'action_type': appr_record.action_type,
                                    'arguments': appr_record.arguments,
                                    'expires_at': appr_record.expires_at.isoformat(),
                                },
                            )
                    elif event.type == 'delta' and event.text:
                        first_delta_seen = True
                        if deadline is not None:
                            deadline = time.monotonic() + max(30.0, detach_after_seconds * 4.0)
                        accumulated.append(event.text)
                        if sentence_splitter is not None:
                            for sentence in sentence_splitter.push(event.text):
                                _enqueue_streaming_tts_sentence(sentence)
                        if _client_disconnected_now():
                            raise asyncio.CancelledError()
                        yield _sse_event('delta', {'text': event.text})
                    elif event.type == 'done':
                        final_text = event.text if event.text is not None else ''.join(accumulated)
                        returned_thread_id = event.external_thread_id

                reply_text = final_text if final_text is not None else ''.join(accumulated)
                if not reply_text.strip():
                    raise ExternalAgentError('External agent returned an empty response.', code='empty_answer')
                completed_reply_text = reply_text.strip()

                if _client_disconnected_now() or await request.is_disconnected():
                    raise asyncio.CancelledError()

                if wants_stream_audio and sentence_splitter is not None:
                    trailing = sentence_splitter.flush()
                    if trailing:
                        _enqueue_streaming_tts_sentence(trailing)
                    if next_chunk_index == 0:
                        fallback_splitter = SentenceStreamSplitter()
                        for s in fallback_splitter.push(completed_reply_text):
                            _enqueue_streaming_tts_sentence(s)
                        rem = fallback_splitter.flush()
                        if rem:
                            _enqueue_streaming_tts_sentence(rem)

                ai_message, resolved_thread_id = await run_blocking(
                    db_executor,
                    finalize_external_agent_turn,
                    uid,
                    ctx,
                    reply_text,
                    external_thread_id=returned_thread_id,
                )
                finalized_ai_message = ai_message
                if _client_disconnected_now() or await request.is_disconnected():
                    raise asyncio.CancelledError()

                audio_url: Optional[str] = None
                audio_b64: Optional[str] = None
                audio_ct: Optional[str] = None
                tts_source: Optional[Any] = None
                tts_voice: Optional[str] = None
                tts_error: Optional[str] = None

                if wants_stream_audio:
                    while pending_tts:
                        if _client_disconnected_now() or await request.is_disconnected():
                            raise asyncio.CancelledError()
                        _, c_text, c_task = pending_tts.popleft()
                        is_last = len(pending_tts) == 0
                        done_wait, _ = await asyncio.wait(
                            {c_task, disconnect_task},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if c_task not in done_wait:
                            raise asyncio.CancelledError()
                        c_speech = None if c_task.cancelled() else c_task.result()
                        ev_str = _build_audio_chunk_event(c_text, c_speech, is_final=is_last)
                        if ev_str is not None:
                            yield ev_str

                    if emitted_audio_chunks > 0:
                        audio_url = first_chunk_meta.get('audio_url')
                        audio_b64 = None
                        audio_ct = first_chunk_meta.get('audio_content_type')
                        tts_source = first_chunk_meta.get('tts_source')
                        tts_voice = first_chunk_meta.get('tts_voice_id')
                    else:
                        audio_url, audio_b64, audio_ct, tts_source, tts_voice, tts_error = (
                            await _synthesize_reply_audio(reply_text)
                        )
                        if _client_disconnected_now() or await request.is_disconnected():
                            raise asyncio.CancelledError()
                        if audio_url is not None:
                            yield _sse_event(
                                'audio',
                                {
                                    'audio_url': audio_url,
                                    'audio_base64': audio_b64,
                                    'audio_content_type': audio_ct,
                                    'tts_source': tts_source,
                                    'tts_voice_id': tts_voice,
                                },
                            )
                else:
                    audio_url, audio_b64, audio_ct, tts_source, tts_voice, tts_error = await _synthesize_reply_audio(
                        reply_text
                    )
                    if _client_disconnected_now() or await request.is_disconnected():
                        raise asyncio.CancelledError()

                    if audio_url is not None:
                        yield _sse_event(
                            'audio',
                            {
                                'audio_url': audio_url,
                                'audio_base64': audio_b64,
                                'audio_content_type': audio_ct,
                                'tts_source': tts_source,
                                'tts_voice_id': tts_voice,
                            },
                        )

                result = ExternalAgentVoiceTurnResponse(
                    agent_id=record.id,
                    chat_session_id=ctx.chat_session.id,
                    external_thread_id=resolved_thread_id,
                    user_message_id=ctx.user_message.id,
                    ai_message_id=ai_message.id,
                    transcript=cleaned_transcript,
                    reply_text=reply_text,
                    delegated=False,
                    routing_mode='live_agent',
                    audio_url=audio_url,
                    audio_base64=audio_b64,
                    audio_content_type=audio_ct,
                    tts_source=tts_source,
                    tts_voice_id=tts_voice,
                    tts_error=tts_error,
                    streamed_audio_chunks=emitted_audio_chunks,
                )
                yield _sse_event('done', result.model_dump(mode='json'))
                delivered_done = True
            except (asyncio.CancelledError, GeneratorExit):
                if not handed_off and not delivered_done:
                    handed_off = True
                    logger.info(
                        'Voice-turn client disconnected; handing off to callback ring agent=%s source_device=%s finished_stream=%s',
                        record.id,
                        resolved_source_device,
                        finished_stream,
                    )
                    if not finished_stream:
                        job_id = uuid.uuid4().hex[:16]
                        _spawn_background_voice_task(
                            _finalize_background_voice_job(
                                uid,
                                record,
                                ctx,
                                adapter,
                                discovered,
                                voice_id=voice_id,
                                tts_format=tts_format,
                                job_id=job_id,
                                event_queue=event_queue,
                                producer_task=producer_task,
                                source_device=resolved_source_device,
                                initial_accumulated=accumulated,
                                initial_final_text=final_text,
                                initial_thread_id=returned_thread_id,
                            )
                        )
                    elif completed_reply_text:
                        _spawn_background_voice_task(
                            _deliver_completed_reply_as_ring(
                                completed_reply_text,
                                returned_thread_id=returned_thread_id,
                                existing_ai_message=finalized_ai_message,
                                existing_speech=last_synthesized_speech[0],
                            )
                        )
                raise
            except Exception as exc:
                if not handed_off and (_client_disconnected_now() or await request.is_disconnected()):
                    handed_off = True
                    err_msg = safe_error_for_chat(exc)
                    _spawn_background_voice_task(
                        run_blocking(
                            db_executor,
                            lambda: create_and_notify_ring(
                                uid,
                                agent_id=record.id,
                                agent_name=record.name,
                                reason='alert',
                                title=f"{record.name} couldn't finish",
                                message=err_msg[:400],
                                chat_session_id=ctx.chat_session.id,
                                source_device=resolved_source_device,
                                priority='normal',
                                ttl_seconds=900,
                            ),
                        )
                    )
                    return
                yield _sse_event('error', {'error': 'external_agent_error', 'message': safe_error_for_chat(exc)})
            finally:
                while pending_tts:
                    _, _, p_task = pending_tts.popleft()
                    if not p_task.done():
                        p_task.cancel()
                        try:
                            await p_task
                        except BaseException:
                            pass
                if not disconnect_task.done():
                    disconnect_task.cancel()
                    try:
                        await disconnect_task
                    except BaseException:
                        pass

        return StreamingResponse(_voice_turn_sse(), media_type='text/event-stream')

    if decision.action == 'delegate':
        job_id = uuid.uuid4().hex[:16]
        ack_text = decision.text or DEFAULT_DELEGATE_ACK
        event_queue, producer_task = _start_voice_stream_producer(uid, ctx, adapter)
        _spawn_background_voice_task(
            _finalize_background_voice_job(
                uid,
                record,
                ctx,
                adapter,
                discovered,
                voice_id=voice_id,
                tts_format=tts_format,
                job_id=job_id,
                event_queue=event_queue,
                producer_task=producer_task,
                source_device=resolved_source_device,
            )
        )
        return await _build_delegated_response(
            ack_text,
            job_id=job_id,
            routing_mode='frontdesk_delegate',
        )

    accumulated_json: list[str] = []
    final_text_json: Optional[str] = None
    returned_thread_id_json: Optional[str] = None
    event_queue_json, producer_task_json = _start_voice_stream_producer(uid, ctx, adapter)
    first_delta_seen_json = False
    deadline_json = (time.monotonic() + detach_after_seconds) if detach_after_seconds > 0 else None

    try:
        while True:
            if deadline_json is not None:
                remaining = deadline_json - time.monotonic()
                if remaining <= 0:
                    job_id = uuid.uuid4().hex[:16]
                    _spawn_background_voice_task(
                        _finalize_background_voice_job(
                            uid,
                            record,
                            ctx,
                            adapter,
                            discovered,
                            voice_id=voice_id,
                            tts_format=tts_format,
                            job_id=job_id,
                            event_queue=event_queue_json,
                            producer_task=producer_task_json,
                            source_device=resolved_source_device,
                            initial_accumulated=accumulated_json,
                            initial_final_text=final_text_json,
                            initial_thread_id=returned_thread_id_json,
                        )
                    )
                    return await _build_delegated_response(
                        DEFAULT_TIMEOUT_DETACH_ACK,
                        job_id=job_id,
                        routing_mode='detached_timeout',
                    )
                try:
                    kind, payload = await asyncio.wait_for(event_queue_json.get(), timeout=remaining)
                except asyncio.TimeoutError:
                    continue
            else:
                kind, payload = await event_queue_json.get()

            if kind == 'eof':
                break
            if kind == 'error':
                raise payload

            event = payload
            if event.type == 'approval_request':
                await run_blocking(db_executor, enqueue_turn_approval_event, uid, ctx, event)
            elif event.type == 'delta' and event.text:
                first_delta_seen_json = True
                if deadline_json is not None:
                    deadline_json = time.monotonic() + max(30.0, detach_after_seconds * 4.0)
                accumulated_json.append(event.text)
            elif event.type == 'done':
                final_text_json = event.text if event.text is not None else ''.join(accumulated_json)
                returned_thread_id_json = event.external_thread_id
    except ExternalAgentError as exc:
        status_code = exc.status_code if exc.status_code in (401, 403, 429, 504) else 502
        raise HTTPException(status_code=status_code, detail=safe_error_for_chat(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=safe_error_for_chat(exc)) from exc

    reply_text = final_text_json if final_text_json is not None else ''.join(accumulated_json)
    if not reply_text.strip():
        raise HTTPException(status_code=502, detail='External agent returned an empty response.')

    ai_message, resolved_thread_id = await run_blocking(
        db_executor,
        finalize_external_agent_turn,
        uid,
        ctx,
        reply_text,
        external_thread_id=returned_thread_id_json,
    )
    audio_url, audio_b64, audio_ct, tts_source, tts_voice, tts_error = await _synthesize_reply_audio(reply_text)
    return ExternalAgentVoiceTurnResponse(
        agent_id=record.id,
        chat_session_id=ctx.chat_session.id,
        external_thread_id=resolved_thread_id,
        user_message_id=ctx.user_message.id,
        ai_message_id=ai_message.id,
        transcript=cleaned_transcript,
        reply_text=reply_text,
        delegated=False,
        routing_mode='live_agent',
        audio_url=audio_url,
        audio_base64=audio_b64,
        audio_content_type=audio_ct,
        tts_source=tts_source,
        tts_voice_id=tts_voice,
        tts_error=tts_error,
    )
