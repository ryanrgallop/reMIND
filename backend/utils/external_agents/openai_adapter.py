from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Mapping, Optional

from models.external_agent import ExternalAgentDiscoveredMetadata, ExternalAgentThreadMode
from utils.external_agents.base import (
    ExternalAgentAdapter,
    ExternalAgentAudio,
    ExternalAgentError,
    ExternalAgentEvent,
    ExternalAgentProtocolError,
    ExternalAgentUpstreamError,
    iter_sse_frames,
    map_http_status_error,
    map_transport_error,
    openai_baseline_metadata,
)


def resolve_openai_chat_completions_url(endpoint_url: str) -> str:
    base = endpoint_url.rstrip('/')
    if base.endswith('/chat/completions'):
        return base
    if base.endswith('/v1'):
        return f'{base}/chat/completions'
    return f'{base}/v1/chat/completions'


def _extract_content_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get('text')
                if isinstance(text, str):
                    parts.append(text)
        return ''.join(parts)
    return ''


def _extract_error_message(error_obj: Any) -> Optional[str]:
    if isinstance(error_obj, str):
        return error_obj
    if isinstance(error_obj, dict):
        for key in ('message', 'detail', 'error'):
            val = error_obj.get(key)
            if isinstance(val, str) and val.strip():
                return val
    return None


def _extract_thread_id_from_mapping(mapping: Mapping[str, Any]) -> Optional[str]:
    for key in ('external_thread_id', 'thread_id', 'conversation_id'):
        val = mapping.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_thread_id_from_headers(headers: Mapping[str, str]) -> Optional[str]:
    for key in ('x-external-thread-id', 'x-thread-id', 'x-conversation-id', 'x-session-id'):
        val = headers.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _build_messages(prompt: str, metadata: Optional[Mapping[str, Any]]) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    if metadata:
        system_prompt = metadata.get('system_prompt')
        if isinstance(system_prompt, str) and system_prompt.strip():
            messages.append({'role': 'system', 'content': system_prompt})

        history = metadata.get('history') or metadata.get('messages')
        if isinstance(history, list):
            for entry in history:
                if not isinstance(entry, Mapping):
                    continue
                role = entry.get('role')
                content = entry.get('content')
                if role in ('system', 'user', 'assistant') and isinstance(content, str):
                    messages.append({'role': role, 'content': content})

    messages.append({'role': 'user', 'content': prompt})
    return messages


def _resolve_user_field(session_id: Optional[str], metadata: Optional[Mapping[str, Any]]) -> Optional[str]:
    if metadata:
        for key in ('user', 'uid', 'user_id'):
            val = metadata.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    if isinstance(session_id, str) and session_id.strip():
        return session_id.strip()
    return None


class OpenAICompatibleAdapter(ExternalAgentAdapter):
    """Adapter for generic OpenAI-compatible SSE chat completion servers."""

    adapter_kind = 'openai'

    @property
    def chat_completions_url(self) -> str:
        return resolve_openai_chat_completions_url(self.endpoint_url)

    async def discover(self, *, raise_on_error: bool = False) -> ExternalAgentDiscoveredMetadata:
        return openai_baseline_metadata()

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
        header_session_id = active_thread_id or (session_id.strip() if isinstance(session_id, str) and session_id.strip() else None)
        user_field = _resolve_user_field(session_id, metadata)

        extra_headers: dict[str, str] = {
            'Content-Type': 'application/json',
            'Accept': 'text/event-stream, application/json',
        }
        if header_session_id:
            extra_headers['X-Session-Id'] = header_session_id
        if user_field:
            extra_headers['X-User-Id'] = user_field

        headers = self._merge_headers(extra_headers)
        payload: dict[str, Any] = {
            'messages': _build_messages(prompt, metadata),
            'stream': True,
        }
        if self.model:
            payload['model'] = self.model
        if user_field:
            payload['user'] = user_field

        timeout = self._make_timeout(read=self.stream_timeout)
        accumulated: list[str] = []
        resolved_thread_id = active_thread_id
        finish_reason: Optional[str] = None
        emitted_thinking_status = False

        try:
            async with self._make_client(timeout) as client:
                async with client.stream('POST', self.chat_completions_url, headers=headers, json=payload) as resp:
                    if resp.status_code < 200 or resp.status_code >= 300:
                        raise map_http_status_error(resp.status_code, operation='chat turn')

                    header_thread_id = _extract_thread_id_from_headers(resp.headers)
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
                            msg = self._sanitize_message(
                                _extract_error_message(parsed.get('error')),
                                fallback='External agent returned an error.',
                            )
                            raise ExternalAgentUpstreamError(msg)

                        body_thread_id = _extract_thread_id_from_mapping(parsed)
                        if body_thread_id:
                            resolved_thread_id = body_thread_id

                        choices = parsed.get('choices')
                        if isinstance(choices, list) and choices:
                            first = choices[0] if isinstance(choices[0], dict) else {}
                            message = first.get('message') if isinstance(first.get('message'), dict) else {}
                            text = _extract_content_text(message.get('content'))
                            finish_reason = first.get('finish_reason') if isinstance(first.get('finish_reason'), str) else None
                            if text:
                                accumulated.append(text)
                                yield ExternalAgentEvent(type='delta', text=text)

                        yield ExternalAgentEvent(
                            type='done',
                            text=''.join(accumulated),
                            external_thread_id=resolved_thread_id,
                            finish_reason=finish_reason,
                        )
                        return

                    async for frame in iter_sse_frames(resp):
                        data = frame.data
                        if not data:
                            continue
                        if data.strip() == '[DONE]':
                            break

                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError as exc:
                            raise ExternalAgentProtocolError('External agent returned malformed SSE data.') from exc

                        if not isinstance(chunk, dict):
                            continue

                        if chunk.get('error'):
                            msg = self._sanitize_message(
                                _extract_error_message(chunk.get('error')),
                                fallback='External agent returned an error.',
                            )
                            raise ExternalAgentUpstreamError(msg)

                        chunk_thread_id = _extract_thread_id_from_mapping(chunk)
                        if chunk_thread_id:
                            resolved_thread_id = chunk_thread_id

                        choices = chunk.get('choices')
                        if not isinstance(choices, list) or not choices:
                            continue

                        choice = choices[0]
                        if not isinstance(choice, dict):
                            continue

                        delta = choice.get('delta')
                        if isinstance(delta, dict):
                            if not emitted_thinking_status and (
                                delta.get('reasoning_content') or delta.get('reasoning')
                            ):
                                emitted_thinking_status = True
                                yield ExternalAgentEvent(type='status', text='Thinking...')

                            tool_calls = delta.get('tool_calls')
                            if isinstance(tool_calls, list):
                                for tc in tool_calls:
                                    if not isinstance(tc, dict):
                                        continue
                                    fn = tc.get('function')
                                    fn_name = fn.get('name') if isinstance(fn, dict) else None
                                    if isinstance(fn_name, str) and fn_name.strip():
                                        yield ExternalAgentEvent(
                                            type='tool',
                                            tool_name=fn_name.strip(),
                                            tool_status='running',
                                            text=f'Calling {fn_name.strip()}',
                                        )

                            text = _extract_content_text(delta.get('content'))
                            if text:
                                accumulated.append(text)
                                yield ExternalAgentEvent(type='delta', text=text)

                        if isinstance(choice.get('finish_reason'), str):
                            finish_reason = choice['finish_reason']

            yield ExternalAgentEvent(
                type='done',
                text=''.join(accumulated),
                external_thread_id=resolved_thread_id,
                finish_reason=finish_reason,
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
        return None
