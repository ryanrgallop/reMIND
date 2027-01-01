from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
import os
import re
from typing import Callable, Literal, Optional

import httpx

logger = logging.getLogger(__name__)

FrontdeskAction = Literal['live', 'delegate']

DEFAULT_FRONTDESK_TIMEOUT_SECONDS = 4.0
DEFAULT_VOICE_DETACH_SECONDS = 0.0
DEFAULT_DELEGATE_ACK = "Got it — give me a minute to work on that, and I'll call you back when it's ready."
DEFAULT_TIMEOUT_DETACH_ACK = "Still checking that for you — I'll ring you as soon as it's ready."

_FRONTDESK_SYSTEM_PROMPT = """You are the fast voice routing front-desk for an AI assistant named {agent_name}.
The user is talking over a hands-free watch or phone voice link.

Decide whether the user's latest spoken message should run live or detach immediately to a background callback, and return STRICT JSON only:
{{"action": "live" | "delegate", "text": "..."}}

Rules:
1. "live": For greetings, chitchat, quick questions, short lookups (calendar, recent messages, tasks, reminders, weather, contacts), or anything the agent can answer directly. Set "text" to "".
2. "delegate": ONLY for heavy, open-ended, or multi-step jobs that will clearly take noticeable time — e.g. deep research, analyzing documents or codebases, writing long drafts/reports, or multi-step investigations. Write ONE short, natural spoken handoff sentence (no markdown) in "text" telling the user you're on it and will call them back when it's ready.

Return ONLY the JSON object, with no extra prose or markdown fences."""

_CODE_BLOCK_RE = re.compile(r'```[\s\S]*?```')
_INLINE_CODE_RE = re.compile(r'`([^`]+)`')
_MD_LINK_RE = re.compile(r'\[([^\]]+)\]\(([^)]+)\)')
_BARE_URL_RE = re.compile(r'https?://\S+')
_HEADING_RE = re.compile(r'^\s{0,3}#{1,6}\s+', re.MULTILINE)
_BULLET_RE = re.compile(r'^\s*[-*•]\s+', re.MULTILINE)
_EMPHASIS_RE = re.compile(r'[*_~]+')
_WHITESPACE_RE = re.compile(r'\s+')


@dataclass(frozen=True)
class FrontdeskDecision:
    action: FrontdeskAction
    text: str = ''


def is_frontdesk_enabled(override: Optional[bool] = None) -> bool:
    if override is not None:
        return override
    # Opt-in by default so stock BYO-LLM stacks (e.g. local reasoning models) never stall
    # or waste GPU cycles before the external agent starts.
    raw = os.getenv('EXTERNAL_AGENT_VOICE_FRONTDESK_ENABLED', 'false').strip().lower()
    return raw in {'1', 'true', 'yes', 'on'}


def resolve_detach_seconds(override: Optional[float] = None) -> float:
    if override is not None:
        return max(0.0, min(float(override), 120.0))
    raw = os.getenv('EXTERNAL_AGENT_VOICE_DETACH_SECONDS', '').strip()
    if not raw:
        return DEFAULT_VOICE_DETACH_SECONDS
    try:
        return max(0.0, min(float(raw), 120.0))
    except ValueError:
        return DEFAULT_VOICE_DETACH_SECONDS


def _frontdesk_timeout_seconds(override: Optional[float] = None) -> float:
    if override is not None:
        return max(1.0, min(float(override), 15.0))
    raw = os.getenv('EXTERNAL_AGENT_VOICE_FRONTDESK_TIMEOUT_SECONDS', '').strip()
    if not raw:
        return DEFAULT_FRONTDESK_TIMEOUT_SECONDS
    try:
        return max(1.0, min(float(raw), 15.0))
    except ValueError:
        return DEFAULT_FRONTDESK_TIMEOUT_SECONDS


def _resolve_frontdesk_llm_config() -> Optional[tuple[str, str, str]]:
    base_url = (
        os.getenv('EXTERNAL_AGENT_VOICE_FRONTDESK_BASE_URL', '').strip()
        or os.getenv('OPENAI_BASE_URL', '').strip()
        or os.getenv('OPENAI_API_BASE', '').strip()
    )
    api_key = (
        os.getenv('EXTERNAL_AGENT_VOICE_FRONTDESK_API_KEY', '').strip()
        or os.getenv('OPENAI_API_KEY', '').strip()
    )
    if not base_url:
        if not api_key:
            return None
        base_url = 'https://api.openai.com/v1'
    if not api_key:
        api_key = 'local'
    model = (
        os.getenv('EXTERNAL_AGENT_VOICE_FRONTDESK_MODEL', '').strip()
        or os.getenv('LLM_MODEL', '').strip()
        or 'gpt-4o-mini'
    )
    return base_url.rstrip('/'), api_key, model


def _parse_frontdesk_json(raw_content: str) -> FrontdeskDecision:
    cleaned = raw_content.strip()
    if not cleaned:
        return FrontdeskDecision(action='live')
    if cleaned.startswith('```'):
        cleaned = re.sub(r'^```(?:json)?\s*', '', cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r'\s*```$', '', cleaned)
    start = cleaned.find('{')
    end = cleaned.rfind('}')
    if start < 0 or end <= start:
        return FrontdeskDecision(action='live')
    try:
        parsed = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return FrontdeskDecision(action='live')
    if not isinstance(parsed, dict):
        return FrontdeskDecision(action='live')

    action = str(parsed.get('action') or '').strip().lower()
    text = str(parsed.get('text') or '').strip()
    if action == 'delegate':
        return FrontdeskDecision(action='delegate', text=(text[:260] if text else DEFAULT_DELEGATE_ACK))
    return FrontdeskDecision(action='live')


async def frontdesk_decide(
    prompt: str,
    *,
    agent_name: str,
    recent_messages: Optional[list[dict[str, str]]] = None,
    timeout_seconds: Optional[float] = None,
    client_factory: Optional[Callable[[httpx.Timeout], httpx.AsyncClient]] = None,
) -> FrontdeskDecision:
    """Classify a voice turn into live / delegate using an opt-in fast LLM.

    Never synthesizes a substitute reply on behalf of the external agent, keeping
    Option-A canonical thread ownership intact. Always fails open to `live`.
    """
    cfg = _resolve_frontdesk_llm_config()
    if cfg is None:
        return FrontdeskDecision(action='live')

    base_url, api_key, model = cfg
    timeout = _frontdesk_timeout_seconds(timeout_seconds)
    url = f'{base_url}/chat/completions' if not base_url.endswith('/chat/completions') else base_url

    messages: list[dict[str, str]] = [
        {'role': 'system', 'content': _FRONTDESK_SYSTEM_PROMPT.format(agent_name=agent_name.strip() or 'your assistant')}
    ]
    for item in (recent_messages or [])[-6:]:
        role = item.get('role')
        content = (item.get('content') or '').strip()
        if role in ('user', 'assistant') and content:
            messages.append({'role': role, 'content': content[:600]})
    messages.append({'role': 'user', 'content': prompt.strip()[:1500]})

    payload = {
        'model': model,
        'messages': messages,
        'temperature': 0.2,
        'max_tokens': 160,
        'reasoning_effort': 'low',
        'response_format': {'type': 'json_object'},
    }
    headers = {
        'Authorization': f'Bearer {api_key}',
        'Content-Type': 'application/json',
    }
    http_timeout = httpx.Timeout(connect=min(2.0, timeout), read=timeout, write=min(2.0, timeout), pool=2.0)

    try:
        client = client_factory(http_timeout) if client_factory is not None else httpx.AsyncClient(timeout=http_timeout)
        async with client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 400:
                payload.pop('response_format', None)
                payload.pop('reasoning_effort', None)
                resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code != 200:
                logger.debug('Voice front-desk HTTP %s; routing to live agent', resp.status_code)
                return FrontdeskDecision(action='live')
            data = resp.json()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug('Voice front-desk skipped (%s); routing to live agent', type(exc).__name__)
        return FrontdeskDecision(action='live')

    choices = data.get('choices') if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices:
        return FrontdeskDecision(action='live')
    msg = choices[0].get('message') if isinstance(choices[0], dict) else None
    content = msg.get('content') if isinstance(msg, dict) else None
    if not isinstance(content, str):
        return FrontdeskDecision(action='live')
    return _parse_frontdesk_json(content)


def _strip_markdown_for_speech(text: str) -> str:
    cleaned = _CODE_BLOCK_RE.sub(' See the code snippet in your chat. ', text)
    cleaned = _MD_LINK_RE.sub(r'\1', cleaned)
    cleaned = _BARE_URL_RE.sub('', cleaned)
    cleaned = _HEADING_RE.sub('', cleaned)
    cleaned = _BULLET_RE.sub('', cleaned)
    cleaned = _INLINE_CODE_RE.sub(r'\1', cleaned)
    cleaned = _EMPHASIS_RE.sub('', cleaned)
    cleaned = _WHITESPACE_RE.sub(' ', cleaned).strip()
    return cleaned


def summarize_for_spoken_callback(reply_text: str, *, max_chars: int = 420) -> str:
    """Produce a concise, markdown-free spoken report suitable for wrist/phone playback."""
    cleaned = _strip_markdown_for_speech(reply_text or '')
    if not cleaned:
        return "I finished your request. The full reply is in your chat."
    if len(cleaned) <= max_chars:
        return cleaned

    suffix = ' The full details are in your chat.'
    budget = max(80, max_chars - len(suffix))
    snippet = cleaned[:budget]
    sentence_cut = max(snippet.rfind('. '), snippet.rfind('! '), snippet.rfind('? '))
    if sentence_cut >= budget // 2:
        snippet = snippet[: sentence_cut + 1].rstrip()
    else:
        word_cut = snippet.rfind(' ')
        if word_cut >= budget // 2:
            snippet = snippet[:word_cut].rstrip(' ,;:-')
        if snippet and snippet[-1] not in '.!?':
            snippet += '.'
    return f'{snippet}{suffix}'


def format_ring_preview(reply_text: str, *, max_chars: int = 240) -> str:
    cleaned = _strip_markdown_for_speech(reply_text or '')
    if not cleaned:
        return 'Reply ready in chat.'
    if len(cleaned) <= max_chars:
        return cleaned
    clipped = cleaned[: max_chars - 3]
    cut = clipped.rfind(' ')
    if cut >= max_chars // 2:
        clipped = clipped[:cut]
    return clipped.rstrip(' ,;:-') + '...'
