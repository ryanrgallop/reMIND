"""selfhost: the user's custom vocabulary reaches Parakeet on the window lane and the recorded lane.

Upstream drops `keywords` for Parakeet; with PARAKEET_KEYTERMS_ENABLED=true each Parakeet POST carries them in the
X-Omi-Lab-Keyterms header (URL-quoted JSON). Off (the default), requests are exactly upstream's.
"""

import io
import json
import wave
from contextlib import asynccontextmanager
from urllib.parse import unquote

import httpx
import pytest

import utils.stt.parakeet_window as window
import utils.stt.pre_recorded as pre
from utils.stt import selfhost_keyterms
from utils.stt.window_replicas import post_window

TERMS = ['Omi', 'Szczepanski', 'Siobhán', 'Szczepanski', '', 'x' * 51]


def _decode(value):
    return json.loads(unquote(value))


def test_off_by_default(monkeypatch):
    monkeypatch.delenv(selfhost_keyterms.ENV, raising=False)
    assert selfhost_keyterms.headers(TERMS) == {}


def test_header_round_trip_bounded(monkeypatch):
    monkeypatch.setenv(selfhost_keyterms.ENV, 'true')
    (value,) = selfhost_keyterms.headers(TERMS + [f't{i}' for i in range(200)]).values()
    value.encode('latin-1')  # a valid header value
    terms = _decode(value)
    assert terms[:3] == ['Omi', 'Szczepanski', 'Siobhán']  # de-duplicated, empty and >50 chars dropped
    assert len(terms) == selfhost_keyterms.MAX_TERMS
    assert selfhost_keyterms.headers([]) == {} and selfhost_keyterms.headers(None) == {}


class _Client:
    def __init__(self):
        self.calls = []

    async def post(self, url, **kw):
        self.calls.append((url, kw))
        return httpx.Response(200, json={'text': '', 'segments': []})


@asynccontextmanager
async def _sem():
    yield


@pytest.mark.asyncio
@pytest.mark.parametrize('on', [True, False])
async def test_window_post_carries_terms(monkeypatch, on):
    if on:
        monkeypatch.setenv(selfhost_keyterms.ENV, 'true')
    else:
        monkeypatch.delenv(selfhost_keyterms.ENV, raising=False)
    client = _Client()
    socket = window.WindowedParakeetSocket(lambda segs: None, 'http://tdt.invalid/v1/transcribe', 16000, lambda: None)
    socket.keyterms = ['Omi', 'Quellbrook']
    monkeypatch.setattr(window, 'get_stt_client', lambda: client)
    monkeypatch.setattr(window, 'get_stt_semaphore', _sem)
    await socket._post_window(b'\x00\x00' * 1600, url='http://tdt.invalid/v1/transcribe', timeout_seconds=5)
    (_, kw) = client.calls[0]
    assert kw['headers']['X-Omi-STT-Surface'] == 'live-window'  # upstream headers kept
    if on:
        assert _decode(kw['headers'][selfhost_keyterms.HEADER]) == ['Omi', 'Quellbrook']
    else:
        assert selfhost_keyterms.HEADER not in kw['headers']


@pytest.mark.asyncio
async def test_post_window_without_extra_is_upstream():
    client = _Client()
    await post_window(b'wav', url='http://x/v1/transcribe', budget=5, get_client=lambda: client, get_semaphore=_sem)
    assert set(client.calls[0][1]['headers']) == {'X-Omi-STT-Surface', 'X-Omi-STT-Timeout-Seconds'}


def _wav():
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000), w.writeframes(b'\x00\x00' * 16000)
    return buf.getvalue()


def test_recorded_provider_sends_terms(monkeypatch):
    monkeypatch.setenv(selfhost_keyterms.ENV, 'true')
    monkeypatch.setenv('HOSTED_PARAKEET_API_URL', 'http://parakeet.invalid')
    monkeypatch.setattr('config.live_stt_gpu_fleet.gpu_fleet_off', lambda: False)
    monkeypatch.setattr(pre, 'require_provider_environment', lambda *_: None)
    seen = {}

    def handler(request):
        seen['url'] = str(request.url)
        seen['terms'] = request.headers.get(selfhost_keyterms.HEADER)
        return httpx.Response(
            200, json={'text': 'hi', 'segments': [{'text': 'hi', 'start': 0, 'end': 1, 'speaker': 'SPEAKER_0'}]}
        )

    real = httpx.Client
    monkeypatch.setattr(pre.httpx, 'Client', lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    pre.ParakeetPrerecordedProvider().transcribe_bytes(_wav(), keywords=['Omi', 'Wexcombe'])
    assert seen['url'].endswith('/v2/transcribe')
    assert _decode(seen['terms']) == ['Omi', 'Wexcombe']
