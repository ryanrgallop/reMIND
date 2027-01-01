"""Selfhost (selfhost): the gateway sends the route's lane to an OpenAI-compatible upstream as X-Omi-Lane, never in the body."""
import asyncio
import json

import httpx

from llm_gateway.gateway.cache_policy import UPSTREAM_LANE, provider_cache_request, upstream_lane_headers
from llm_gateway.gateway.providers import OpenAICompatibleChatCompletionProvider


class _Caller:
    tenant_id = 't'
    user_uid = 'u'


class _Credentials:
    caller = _Caller()


def _provider(seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen['headers'] = dict(request.headers)
        seen['body'] = json.loads(request.content)
        return httpx.Response(200, json={'id': 'x', 'object': 'chat.completion', 'model': 'm', 'choices': [
            {'index': 0, 'message': {'role': 'assistant', 'content': 'ok'}, 'finish_reason': 'stop'}],
            'usage': {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2}})

    return OpenAICompatibleChatCompletionProvider(
        base_url='http://upstream.test/v1', http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_lane_is_gateway_metadata_not_body():
    request = {'model': 'm', 'messages': [], UPSTREAM_LANE: 'omi:auto:memory-l1'}
    assert UPSTREAM_LANE not in provider_cache_request(request, owner=None)
    assert upstream_lane_headers(request) == {'X-Omi-Lane': 'omi:auto:memory-l1'}
    assert upstream_lane_headers({'model': 'm'}) == {}


def test_chat_completion_sends_lane_header(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'test-key')
    seen = {}
    provider = _provider(seen)
    from llm_gateway.gateway import providers as mod

    monkeypatch.setattr(mod, '_resolve_provider_api_key', lambda **_: 'test-key')
    request = {'model': 'm', 'messages': [{'role': 'user', 'content': 'hi'}], UPSTREAM_LANE: 'omi:auto:chat-agent'}
    try:
        asyncio.run(provider.create_chat_completion(request, provider_ref=None, credentials=_Credentials(), timeout_ms=5000))
    except Exception:
        pass  # response parsing is not under test; the request already went out
    assert seen['headers'].get('x-omi-lane') == 'omi:auto:chat-agent'
    assert UPSTREAM_LANE not in seen['body']
