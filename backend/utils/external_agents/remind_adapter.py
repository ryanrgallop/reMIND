from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Literal, Mapping, Optional
from urllib.parse import urlparse

from models.external_agent import (
    ExternalAgentDiscoveredMetadata,
    ExternalAgentThreadMode,
    validate_external_agent_url,
)
from utils.external_agents.base import (
    ExternalAgentAdapter,
    ExternalAgentAudio,
    ExternalAgentCancelledError,
    ExternalAgentError,
    ExternalAgentEvent,
    ExternalAgentProtocolError,
    ExternalAgentTimeoutError,
    ExternalAgentUpstreamError,
    iter_sse_frames,
    map_http_status_error,
    map_transport_error,
    parse_agent_manifest,
    remind_fallback_metadata,
)

_NON_AUDIO_CONTENT_TYPES = {
    'application/json',
    'application/problem+json',
    'text/plain',
    'text/html',
    'application/xml',
    'text/xml',
}


def _extract_thread_id(payload: Mapping[str, Any]) -> Optional[str]:
    for key in ('external_thread_id', 'thread_id'):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_header_thread_id(headers: Mapping[str, str]) -> Optional[str]:
    for key in ('x-external-thread-id', 'x-thread-id'):
        val = headers.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _same_origin(url_a: str, url_b: str) -> bool:
    a = urlparse(url_a)
    b = urlparse(url_b)
    port_a = a.port or (443 if a.scheme == 'https' else 80)
    port_b = b.port or (443 if b.scheme == 'https' else 80)
    return (
        a.scheme.lower() == b.scheme.lower()
        and (a.hostname or '').lower() == (b.hostname or '').lower()
        and port_a == port_b
    )


def _first_str(payload: Mapping[str, Any], *keys: str) -> Optional[str]:
    for key in keys:
        val = payload.get(key)
        if isinstance(val, str) and val != '':
            return val
    return None


class RemindAgentAdapter(ExternalAgentAdapter):
    """Adapter speaking the OSS reMIND Agent Contract."""

    adapter_kind = 'remind_agent'

    @property
    def manifest_url(self) -> str:
        return f'{self.endpoint_url}/agent.json'

    @property
    def turns_url(self) -> str:
        return f'{self.endpoint_url}/turns'

    @property
    def tts_url(self) -> str:
        return f'{self.endpoint_url}/tts/speak'

    async def discover(self, *, raise_on_error: bool = False) -> ExternalAgentDiscoveredMetadata:
        headers = self._merge_headers({'Accept': 'application/json'})
        timeout = self._make_timeout(read=self.discover_timeout, connect=self.discover_timeout)
        try:
            async with self._make_client(timeout) as client:
                resp = await client.get(self.manifest_url, headers=headers)

            if resp.status_code != 200:
                raise map_http_status_error(resp.status_code, operation='manifest discovery')

            if len(resp.content) > self.max_manifest_bytes:
                raise ExternalAgentProtocolError('External agent manifest exceeds maximum allowed size.')

            try:
                payload = resp.json()
                return parse_agent_manifest(self.endpoint_url, payload)
            except Exception as exc:
                raise ExternalAgentProtocolError('External agent returned an invalid agent.json manifest.') from exc
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            mapped = map_transport_error(exc, phase='discover')
            if raise_on_error:
                raise mapped from exc
            return remind_fallback_metadata(mapped.user_message)

    def _raise_contract_error(self, payload: Mapping[str, Any]) -> None:
        raw_code = str(payload.get('code') or '').strip().lower()
        raw_message = _first_str(payload, 'message', 'error', 'detail', 'text')
        if raw_code in ('cancelled', 'canceled'):
            raise ExternalAgentCancelledError()
        if raw_code == 'timeout':
            raise ExternalAgentTimeoutError()
        safe_msg = self._sanitize_message(raw_message, fallback='External agent reported an error.')
        retryable = bool(payload.get('retryable', False))
        raise ExternalAgentUpstreamError(safe_msg, retryable=retryable)

    async def stream_turn(
        self,
        prompt: str,
        *,
        session_id: Optional[str] = None,
        external_thread_id: Optional[str] = None,
        thread_mode: ExternalAgentThreadMode = 'main',
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> AsyncIterator[ExternalAgentEvent]:
        active_thread_id = external_thread_id.strip() if (external_thread_id and thread_mode != 'new') else None
        extra_headers: dict[str, str] = {
            'Content-Type': 'application/json',
            'Accept': 'text/event-stream, application/json',
        }
        if isinstance(session_id, str) and session_id.strip():
            extra_headers['X-Session-Id'] = session_id.strip()

        headers = self._merge_headers(extra_headers)
        body: dict[str, Any] = {
            'prompt': prompt,
            'thread_mode': thread_mode,
        }
        if isinstance(session_id, str) and session_id.strip():
            body['session_id'] = session_id.strip()
        if active_thread_id:
            body['external_thread_id'] = active_thread_id
        if metadata:
            body['metadata'] = dict(metadata)

        timeout = self._make_timeout(read=self.stream_timeout)
        accumulated: list[str] = []
        resolved_thread_id = active_thread_id
        done_emitted = False

        try:
            async with self._make_client(timeout) as client:
                async with client.stream('POST', self.turns_url, headers=headers, json=body) as resp:
                    if resp.status_code < 200 or resp.status_code >= 300:
                        raise map_http_status_error(resp.status_code, operation='turn')

                    header_thread_id = _extract_header_thread_id(resp.headers)
                    if header_thread_id:
                        resolved_thread_id = header_thread_id

                    content_type = (resp.headers.get('content-type') or '').split(';', 1)[0].strip().lower()
                    if content_type == 'application/json':
                        raw_body = await resp.aread()
                        try:
                            parsed = json.loads(raw_body.decode('utf-8'))
                        except Exception as exc:
                            raise ExternalAgentProtocolError('External agent returned malformed JSON.') from exc

                        if not isinstance(parsed, dict):
                            raise ExternalAgentProtocolError('External agent returned an unexpected response payload.')

                        if parsed.get('error'):
                            self._raise_contract_error(
                                parsed['error'] if isinstance(parsed['error'], Mapping) else parsed
                            )

                        body_thread_id = _extract_thread_id(parsed)
                        if body_thread_id:
                            resolved_thread_id = body_thread_id

                        approval_obj = parsed.get('approval_request')
                        if isinstance(approval_obj, dict):
                            yield ExternalAgentEvent(
                                type='approval_request',
                                text=_first_str(approval_obj, 'summary', 'title', 'message') or 'Action requires approval',
                                tool_name=_first_str(approval_obj, 'action_type', 'tool_name', 'tool') or 'agent_action',
                                external_thread_id=resolved_thread_id,
                                data=approval_obj,
                            )

                        reply_text = _first_str(parsed, 'text', 'reply', 'content') or ''
                        if reply_text:
                            accumulated.append(reply_text)
                            yield ExternalAgentEvent(type='delta', text=reply_text)

                        done_meta = parsed.get('metadata') if isinstance(parsed.get('metadata'), dict) else None
                        yield ExternalAgentEvent(
                            type='done',
                            text=reply_text,
                            external_thread_id=resolved_thread_id,
                            finish_reason=_first_str(parsed, 'finish_reason'),
                            metadata=done_meta,
                        )
                        return

                    async for frame in iter_sse_frames(resp):
                        raw_data = frame.data
                        if not raw_data and frame.event in ('message', 'ping', 'heartbeat', 'keepalive'):
                            continue
                        if raw_data.strip() == '[DONE]':
                            break

                        event_type = frame.event.strip().lower()
                        payload_obj: Optional[dict[str, Any]] = None
                        if raw_data:
                            try:
                                decoded = json.loads(raw_data)
                            except json.JSONDecodeError as exc:
                                if event_type in ('status', 'delta'):
                                    decoded = {'text': raw_data}
                                else:
                                    raise ExternalAgentProtocolError(
                                        'External agent returned malformed SSE data.'
                                    ) from exc
                            if isinstance(decoded, dict):
                                payload_obj = decoded
                            elif event_type in ('status', 'delta'):
                                payload_obj = {'text': str(decoded)}
                            else:
                                raise ExternalAgentProtocolError('External agent returned malformed SSE payload.')
                        else:
                            payload_obj = {}

                        if event_type == 'message':
                            inferred = payload_obj.get('type')
                            if isinstance(inferred, str) and inferred.strip():
                                event_type = inferred.strip().lower()
                            elif payload_obj.get('error'):
                                event_type = 'error'
                            elif payload_obj.get('done') is True:
                                event_type = 'done'
                            elif any(k in payload_obj for k in ('delta', 'text', 'content')):
                                event_type = 'delta'
                            else:
                                continue

                        frame_thread_id = _extract_thread_id(payload_obj)
                        if frame_thread_id:
                            resolved_thread_id = frame_thread_id

                        if event_type in ('ping', 'heartbeat', 'keepalive'):
                            continue

                        if event_type in ('cancelled', 'cancel'):
                            raise ExternalAgentCancelledError()

                        if event_type == 'error':
                            self._raise_contract_error(payload_obj)

                        if event_type == 'status':
                            status_text = _first_str(payload_obj, 'text', 'message', 'status')
                            if status_text:
                                yield ExternalAgentEvent(type='status', text=status_text, data=payload_obj)
                            continue

                        if event_type == 'tool':
                            tool_name = _first_str(payload_obj, 'name', 'tool_name', 'tool')
                            tool_status = _first_str(payload_obj, 'status', 'tool_status', 'state') or 'running'
                            tool_text = _first_str(payload_obj, 'text', 'message')
                            yield ExternalAgentEvent(
                                type='tool',
                                tool_name=tool_name,
                                tool_status=tool_status,
                                text=tool_text,
                                data=payload_obj,
                            )
                            continue

                        if event_type == 'approval_request':
                            appr_summary = _first_str(payload_obj, 'summary', 'title', 'message', 'text') or 'Action requires approval'
                            appr_action = _first_str(payload_obj, 'action_type', 'tool_name', 'tool', 'name') or 'agent_action'
                            yield ExternalAgentEvent(
                                type='approval_request',
                                text=appr_summary,
                                tool_name=appr_action,
                                external_thread_id=resolved_thread_id,
                                data=payload_obj,
                            )
                            continue

                        if event_type == 'delta':
                            chunk_text = _first_str(payload_obj, 'text', 'delta', 'content')
                            if chunk_text:
                                accumulated.append(chunk_text)
                                yield ExternalAgentEvent(type='delta', text=chunk_text)
                            continue

                        if event_type == 'done':
                            final_text = _first_str(payload_obj, 'text', 'reply', 'content')
                            done_meta = (
                                payload_obj.get('metadata') if isinstance(payload_obj.get('metadata'), dict) else None
                            )
                            done_emitted = True
                            yield ExternalAgentEvent(
                                type='done',
                                text=final_text if final_text is not None else ''.join(accumulated),
                                external_thread_id=resolved_thread_id,
                                finish_reason=_first_str(payload_obj, 'finish_reason'),
                                metadata=done_meta,
                            )
                            return

            if not done_emitted:
                yield ExternalAgentEvent(
                    type='done',
                    text=''.join(accumulated),
                    external_thread_id=resolved_thread_id,
                )
        except asyncio.CancelledError:
            raise
        except ExternalAgentError:
            raise
        except Exception as exc:
            raise map_transport_error(exc, phase='stream') from exc

    async def speak(
        self,
        text: str,
        *,
        voice_id: Optional[str] = None,
    ) -> Optional[ExternalAgentAudio]:
        if not isinstance(text, str) or not text.strip():
            return None

        headers = self._merge_headers({'Content-Type': 'application/json', 'Accept': 'audio/*'})
        payload: dict[str, Any] = {'text': text}
        if isinstance(voice_id, str) and voice_id.strip():
            payload['voice_id'] = voice_id.strip()

        timeout = self._make_timeout(read=self.tts_timeout)
        try:
            async with self._make_client(timeout) as client:
                resp = await client.post(self.tts_url, headers=headers, json=payload)

            if resp.status_code in (204, 404, 501):
                return None

            if resp.status_code != 200:
                raise map_http_status_error(resp.status_code, operation='TTS')

            raw_ct = (resp.headers.get('content-type') or '').split(';', 1)[0].strip().lower()
            if raw_ct in _NON_AUDIO_CONTENT_TYPES:
                raise ExternalAgentProtocolError('External agent TTS returned non-audio content.')
            media_type = raw_ct or 'audio/mpeg'
            if not (media_type.startswith('audio/') or media_type == 'application/octet-stream'):
                raise ExternalAgentProtocolError('External agent TTS returned an unsupported content type.')

            audio_bytes = resp.content
            if not audio_bytes:
                raise ExternalAgentProtocolError('External agent TTS returned empty audio.')
            if len(audio_bytes) > self.max_tts_bytes:
                raise ExternalAgentProtocolError('External agent TTS audio exceeds maximum allowed size.')

            return ExternalAgentAudio(audio=audio_bytes, content_type=media_type)
        except asyncio.CancelledError:
            raise
        except ExternalAgentError:
            raise
        except Exception as exc:
            raise map_transport_error(exc, phase='tts') from exc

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
        if callback_url:
            cleaned_cb = callback_url.strip()
            if cleaned_cb.startswith('/'):
                target_url = f'{self.endpoint_url}{cleaned_cb}'
            else:
                try:
                    target_url = validate_external_agent_url(
                        cleaned_cb,
                        field_name='callback_url',
                        strip_trailing_slash=False,
                    )
                except ValueError as exc:
                    raise ExternalAgentProtocolError('Invalid approval callback URL.') from exc
        else:
            target_url = f'{self.endpoint_url}/approvals/{external_approval_id}/decision'

        base_headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        headers = self._merge_headers(base_headers) if _same_origin(target_url, self.endpoint_url) else base_headers
        payload: dict[str, Any] = {
            'approval_id': external_approval_id,
            'decision': decision,
            'decided_via': decided_via,
        }
        if approval_id:
            payload['remind_approval_id'] = approval_id
        if note:
            payload['note'] = note

        timeout = self._make_timeout(read=self.connect_timeout)
        try:
            async with self._make_client(timeout) as client:
                resp = await client.post(target_url, headers=headers, json=payload)

            if resp.status_code < 200 or resp.status_code >= 300:
                raise map_http_status_error(resp.status_code, operation='approval callback')

            if not resp.content:
                return {'ok': True, 'status_code': resp.status_code}
            try:
                parsed = resp.json()
                return parsed if isinstance(parsed, dict) else {'ok': True, 'data': parsed}
            except Exception:
                return {'ok': True, 'status_code': resp.status_code}
        except asyncio.CancelledError:
            raise
        except ExternalAgentError:
            raise
        except Exception as exc:
            raise map_transport_error(exc, phase='request') from exc
