from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from utils.external_agents.voice import SentenceStreamSplitter, sanitize_for_streaming_tts


def test_sentence_stream_splitter_handles_abbreviations_decimals_and_markdown():
    splitter = SentenceStreamSplitter()
    chunks: list[str] = []
    for delta in [
        'You have an appointment with Dr. ',
        'Smith at 10.5 miles away at 9:30 a.m. ',
        'Then **lunch** with Alex at noon! ',
        'Want me to move anything?',
    ]:
        chunks.extend(splitter.push(delta))
    tail = splitter.flush()
    if tail:
        chunks.append(tail)

    assert len(chunks) == 3
    assert chunks[0] == 'You have an appointment with Dr. Smith at 10.5 miles away at 9:30 a.m.'
    assert chunks[1] == 'Then lunch with Alex at noon!'
    assert chunks[2] == 'Want me to move anything?'
    assert sanitize_for_streaming_tts('Check [the calendar](https://example.com) **now**') == 'Check the calendar now'

    # Lowercase continuation after a.m. stays in the same sentence.
    s2 = SentenceStreamSplitter()
    assert s2.push('Meet at 9:30 a.m. tomorrow morning. ') == ['Meet at 9:30 a.m. tomorrow morning.']


def test_voice_turn_stream_audio_midstream_disconnect_cancels_tts_and_rings(monkeypatch):
    import routers.external_agents as router_mod

    monkeypatch.setenv('EXTERNAL_AGENT_VOICE_DETACH_SECONDS', '0')
    monkeypatch.setenv('EXTERNAL_AGENT_VOICE_FRONTDESK_ENABLED', 'false')

    record = SimpleNamespace(id='agent-ring-s', name='Gaia', adapter='remind_agent', voice_id='breeze-gaia-warm')
    ctx = SimpleNamespace(
        chat_session=SimpleNamespace(id='sess-rs1'),
        user_message=SimpleNamespace(id='umsg-rs1'),
        stored_external_thread_id=None,
        history=[],
    )
    monkeypatch.setattr(router_mod.external_agents_db, 'get_external_agent', lambda uid, aid: record)
    monkeypatch.setattr(router_mod, 'create_external_agent_adapter', lambda *a, **kw: SimpleNamespace())

    async def _discover(*a, **kw):
        return SimpleNamespace(source='manifest', default_voice=None)

    monkeypatch.setattr(router_mod, 'discover_agent_metadata', _discover)
    monkeypatch.setattr(router_mod, 'resolve_voice_message_language', lambda uid, lang: 'en')
    monkeypatch.setattr(router_mod, 'transcribe_pcm_bytes', lambda *a, **kw: ('Do a long check', 'en'))
    monkeypatch.setattr(router_mod, 'prepare_external_agent_turn', lambda *a, **kw: ctx)
    monkeypatch.setattr(
        router_mod,
        'finalize_external_agent_turn',
        lambda *a, **kw: (SimpleNamespace(id='aimsg-rs1'), 'thread-rs1'),
    )

    async def _decode(*a, **kw):
        return b'\x00' * 3200, 16000, 1

    monkeypatch.setattr(router_mod, '_decode_voice_turn_audio_to_pcm', _decode)

    tts_cancelled = False
    tts_started = asyncio.Event()
    release_disconnect = asyncio.Event()
    ring_calls: list[dict] = []

    async def _stream_events(*a, **kw):
        yield SimpleNamespace(type='delta', text='Starting the slow check now and gathering details. ')
        await asyncio.sleep(0.05)
        yield SimpleNamespace(type='done', text='All done with the slow check.', external_thread_id='thread-rs1')

    monkeypatch.setattr(router_mod, 'stream_external_agent_turn_events', _stream_events)

    async def _slow_tts(uid, text, *a, **kw):
        nonlocal tts_cancelled
        if 'Starting' in text:
            tts_started.set()
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                tts_cancelled = True
                raise
        return SimpleNamespace(
            audio=b'CALLBACK_MP3',
            content_type='audio/mpeg',
            source='adapter_native',
            voice_id='breeze-gaia-warm',
        )

    monkeypatch.setattr(router_mod, 'synthesize_external_agent_speech', _slow_tts)
    monkeypatch.setattr(
        router_mod,
        '_store_voice_audio',
        lambda uid, aid, audio, ct, persistent_callback=False: f'/v1/external-agents/{aid}/voice-audio/cb',
    )
    monkeypatch.setattr(
        router_mod,
        'create_and_notify_ring',
        lambda uid, **kw: ring_calls.append(kw),
    )

    class _DisconnectingRequest:
        query_params = {'stream': 'true', 'stream_audio': 'true', 'include_audio': 'true', 'source_device': 'watch'}
        headers = {'content-type': 'audio/wav', 'accept': 'text/event-stream'}

        async def body(self):
            return b'RIFF' + b'\x00' * 100

        async def receive(self):
            await release_disconnect.wait()
            return {'type': 'http.disconnect'}

        async def is_disconnected(self):
            return release_disconnect.is_set()

    async def _run():
        resp = await router_mod.external_agent_voice_turn_endpoint('agent-ring-s', _DisconnectingRequest(), uid='uid-1')
        gen = resp.body_iterator
        try:
            async for raw in gen:
                if 'event: delta' in raw:
                    await asyncio.wait_for(tts_started.wait(), timeout=1.0)
                    release_disconnect.set()
        except asyncio.CancelledError:
            pass
        # Allow background callback job to finish and ring.
        for _ in range(40):
            if ring_calls:
                break
            await asyncio.sleep(0.02)

    asyncio.run(_run())
    assert tts_cancelled is True
    assert len(ring_calls) == 1
    assert ring_calls[0]['reason'] == 'callback_ready'
    assert ring_calls[0]['source_device'] == 'watch'


def test_voice_turn_stream_audio_overlaps_tts_with_llm_deltas(monkeypatch):
    import routers.external_agents as router_mod

    monkeypatch.setenv('EXTERNAL_AGENT_VOICE_DETACH_SECONDS', '0')
    monkeypatch.setenv('EXTERNAL_AGENT_VOICE_FRONTDESK_ENABLED', 'false')

    record = SimpleNamespace(id='agent-stream', name='Link', adapter='remind_agent', voice_id='breeze-warm-man')
    ctx = SimpleNamespace(
        chat_session=SimpleNamespace(id='sess-s1'),
        user_message=SimpleNamespace(id='umsg-s1'),
        stored_external_thread_id=None,
        history=[],
    )

    monkeypatch.setattr(router_mod.external_agents_db, 'get_external_agent', lambda uid, aid: record)
    monkeypatch.setattr(router_mod, 'create_external_agent_adapter', lambda *a, **kw: SimpleNamespace())

    async def _discover(*a, **kw):
        return SimpleNamespace(source='manifest', default_voice=None)

    monkeypatch.setattr(router_mod, 'discover_agent_metadata', _discover)
    monkeypatch.setattr(router_mod, 'resolve_voice_message_language', lambda uid, lang: 'en')
    monkeypatch.setattr(router_mod, 'transcribe_pcm_bytes', lambda *a, **kw: ('Check tomorrow', 'en'))
    monkeypatch.setattr(router_mod, 'prepare_external_agent_turn', lambda *a, **kw: ctx)
    monkeypatch.setattr(
        router_mod,
        'finalize_external_agent_turn',
        lambda *a, **kw: (SimpleNamespace(id='aimsg-s1'), 'thread-s1'),
    )

    async def _decode(*a, **kw):
        return b'\x00' * 3200, 16000, 1

    monkeypatch.setattr(router_mod, '_decode_voice_turn_audio_to_pcm', _decode)

    chunk0_emitted = asyncio.Event()
    second_sentence_gate = asyncio.Event()

    async def _stream_events(*a, **kw):
        yield SimpleNamespace(type='delta', text='You have a dentist appointment at ten tomorrow morning. ')
        await asyncio.wait_for(second_sentence_gate.wait(), timeout=2.0)
        yield SimpleNamespace(type='delta', text='Your afternoon is completely open.')
        yield SimpleNamespace(
            type='done',
            text='You have a dentist appointment at ten tomorrow morning. Your afternoon is completely open.',
            external_thread_id='thread-s1',
        )

    monkeypatch.setattr(router_mod, 'stream_external_agent_turn_events', _stream_events)

    tts_calls: list[str] = []

    async def _fake_tts(uid, text, *a, **kw):
        tts_calls.append(text)
        return SimpleNamespace(
            audio=f'MP3:{len(tts_calls)}'.encode(),
            content_type='audio/mpeg',
            source='adapter_native',
            voice_id='breeze-warm-man',
        )

    monkeypatch.setattr(router_mod, 'synthesize_external_agent_speech', _fake_tts)
    monkeypatch.setattr(
        router_mod,
        '_store_voice_audio',
        lambda uid, aid, audio, ct, persistent_callback=False: f'/v1/external-agents/{aid}/voice-audio/{len(tts_calls)}',
    )

    class _FakeRequest:
        query_params = {'stream': 'true', 'stream_audio': 'true', 'include_audio': 'true', 'source_device': 'watch'}
        headers = {'content-type': 'audio/wav', 'accept': 'text/event-stream'}

        async def body(self):
            return b'RIFF' + b'\x00' * 100

        async def is_disconnected(self):
            return False

    frames: list[tuple[str, dict]] = []

    async def _run():
        resp = await router_mod.external_agent_voice_turn_endpoint('agent-stream', _FakeRequest(), uid='uid-1')
        async for raw in resp.body_iterator:
            ev_name = 'message'
            data_str = ''
            for line in raw.splitlines():
                if line.startswith('event:'):
                    ev_name = line.split(':', 1)[1].strip()
                elif line.startswith('data:'):
                    data_str += line.split(':', 1)[1].strip()
            payload = json.loads(data_str) if data_str else {}
            frames.append((ev_name, payload))
            if ev_name == 'audio_chunk' and payload.get('chunk_index') == 0:
                chunk0_emitted.set()
                second_sentence_gate.set()

    asyncio.run(_run())
    assert chunk0_emitted.is_set(), 'chunk 0 must be emitted BEFORE sentence 2 finishes generating'
    audio_chunks = [p for name, p in frames if name == 'audio_chunk']
    assert len(audio_chunks) == 2
    assert audio_chunks[0]['chunk_index'] == 0
    assert audio_chunks[0]['final'] is False
    assert audio_chunks[0]['audio_base64'] is not None
    assert audio_chunks[1]['chunk_index'] == 1
    assert audio_chunks[1]['final'] is True
    done_frames = [p for name, p in frames if name == 'done']
    assert len(done_frames) == 1
    assert done_frames[0]['streamed_audio_chunks'] == 2


def test_warm_external_agent_endpoint_warms_manifest(monkeypatch):
    import routers.external_agents as router_mod

    record = SimpleNamespace(
        id='agent-warm',
        name='Link',
        adapter='remind_agent',
        endpoint_url='http://127.0.0.1:9999/bots/link',
        auth_header_encrypted='enc',
        thread_mode='dedicated',
    )
    monkeypatch.setattr(router_mod.external_agents_db, 'get_external_agent', lambda uid, aid: record)
    monkeypatch.setattr(
        router_mod.external_agents_db,
        'get_decrypted_auth_headers',
        lambda uid, rec: {'Authorization': 'Bearer test-token'},
    )

    async def _discover(*a, **kw):
        return SimpleNamespace(source='manifest')

    monkeypatch.setattr(router_mod, 'discover_agent_metadata', _discover)

    seen_headers: dict[str, str] = {}

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, headers=None):
            seen_headers.update(headers or {})
            return SimpleNamespace(status_code=200)

    monkeypatch.setattr(router_mod, 'make_safe_async_client', lambda timeout: _FakeClient())

    res = asyncio.run(router_mod.warm_external_agent_endpoint('agent-warm', uid='uid-1'))
    assert res['ok'] is True
    assert res['agent_id'] == 'agent-warm'
    assert res['manifest_source'] == 'manifest'
    assert res['bridge_warmed'] is True
    assert seen_headers.get('Authorization') == 'Bearer test-token'
