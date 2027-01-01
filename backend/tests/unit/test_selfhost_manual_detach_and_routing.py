"""Tests for manual-by-default voice detach and device-aware callback ring routing."""

from __future__ import annotations

import asyncio

from database import approval_queue as approval_queue_db
from models.approval_queue import AgentRingResponse
from utils.external_agents.voice_frontdesk import resolve_detach_seconds


def test_resolve_detach_seconds_defaults_to_manual_off(monkeypatch):
    monkeypatch.delenv('EXTERNAL_AGENT_VOICE_DETACH_SECONDS', raising=False)
    assert resolve_detach_seconds() == 0.0
    assert resolve_detach_seconds(15.0) == 15.0
    monkeypatch.setenv('EXTERNAL_AGENT_VOICE_DETACH_SECONDS', '20')
    assert resolve_detach_seconds() == 20.0
    assert resolve_detach_seconds(0.0) == 0.0


def test_agent_ring_persists_and_serializes_source_device():
    class _FakeDoc:
        def __init__(self, store, doc_id):
            self._store = store
            self._id = doc_id

        def set(self, data, merge=False):
            if merge and self._id in self._store:
                self._store[self._id].update(data)
            else:
                self._store[self._id] = dict(data)

    class _FakeCollection:
        def __init__(self):
            self.docs = {}

        def document(self, doc_id):
            return _FakeDoc(self.docs, doc_id)

        def stream(self):
            for doc_id, data in self.docs.items():
                yield type('Snap', (), {'id': doc_id, 'to_dict': lambda self, d=data: dict(d)})()

    class _FakeUserDoc:
        def __init__(self, col):
            self._col = col

        def collection(self, name):
            return self._col

    class _FakeUsersCol:
        def __init__(self, col):
            self._col = col

        def document(self, uid):
            return _FakeUserDoc(self._col)

    class _FakeDB:
        def __init__(self):
            self.col = _FakeCollection()

        def collection(self, name):
            return _FakeUsersCol(self.col)

    db = _FakeDB()
    ring_watch = approval_queue_db.create_agent_ring(
        'uid-1',
        agent_id='agent-1',
        agent_name='Gaia',
        reason='callback_ready',
        title='Gaia is ready',
        message='Done',
        source_device='watch',
        firestore_client=db,
    )
    ring_phone = approval_queue_db.create_agent_ring(
        'uid-1',
        agent_id='agent-1',
        agent_name='Gaia',
        reason='callback_ready',
        title='Gaia is ready',
        message='Done',
        source_device='phone',
        firestore_client=db,
    )
    ring_invalid = approval_queue_db.create_agent_ring(
        'uid-1',
        agent_id='agent-1',
        agent_name='Gaia',
        reason='completed_work',
        title='Proactive',
        message='Heads up',
        source_device='tablet',
        firestore_client=db,
    )
    assert ring_watch.source_device == 'watch'
    assert ring_phone.source_device == 'phone'
    assert ring_invalid.source_device is None

    listed = approval_queue_db.list_agent_rings('uid-1', firestore_client=db)
    by_id = {r.id: AgentRingResponse.from_record(r) for r in listed}
    assert by_id[ring_watch.id].source_device == 'watch'
    assert by_id[ring_phone.id].source_device == 'phone'
    assert by_id[ring_invalid.id].source_device is None


def test_disconnect_after_text_complete_before_done_still_creates_callback_ring(monkeypatch):
    from types import SimpleNamespace
    from routers import external_agents as router_mod

    created_rings = []
    spawned_tasks = []

    record = SimpleNamespace(id='agent-1', name='Gaia', adapter='openai', voice_id='af_heart')
    ctx = SimpleNamespace(
        chat_session=SimpleNamespace(id='sess-1'),
        user_message=SimpleNamespace(id='user-msg-1'),
        stored_external_thread_id='thread-1',
        history=[],
    )

    monkeypatch.setattr(router_mod.external_agents_db, 'get_external_agent', lambda uid, aid: record)
    monkeypatch.setattr(router_mod, 'resolve_voice_message_language', lambda uid, lang: 'en')
    monkeypatch.setattr(router_mod, 'transcribe_pcm_bytes', lambda *a, **kw: ('Ring me', 'en'))
    monkeypatch.setattr(router_mod, 'prepare_external_agent_turn', lambda *a, **kw: ctx)
    monkeypatch.setattr(router_mod, 'create_external_agent_adapter', lambda *a, **kw: SimpleNamespace())

    async def _discover(uid, rec):
        return SimpleNamespace(default_voice=None)

    monkeypatch.setattr(router_mod, 'discover_agent_metadata', _discover)

    async def _stream_events(uid, ctx_arg, platform, adapter):
        yield SimpleNamespace(type='delta', text='All done!')
        yield SimpleNamespace(type='done', text='All done!', external_thread_id='thread-1')

    monkeypatch.setattr(router_mod, 'stream_external_agent_turn_events', _stream_events)
    monkeypatch.setattr(
        router_mod,
        'finalize_external_agent_turn',
        lambda *a, **kw: (SimpleNamespace(id='ai-msg-1'), 'thread-1'),
    )

    async def _fake_tts(*a, **kw):
        return SimpleNamespace(audio=b'ID3fake', content_type='audio/mpeg', source='kokoro', voice_id='af_heart')

    monkeypatch.setattr(router_mod, 'synthesize_external_agent_speech', _fake_tts)
    monkeypatch.setattr(
        router_mod,
        '_store_voice_audio',
        lambda uid, aid, audio, ct, persistent_callback=False: f'/v1/external-agents/{aid}/voice-audio/cb1',
    )
    monkeypatch.setattr(
        router_mod,
        'create_and_notify_ring',
        lambda uid, **kw: created_rings.append((uid, kw)),
    )

    real_spawn = router_mod._spawn_background_voice_task

    def _track_spawn(coro):
        t = real_spawn(coro)
        spawned_tasks.append(t)
        return t

    monkeypatch.setattr(router_mod, '_spawn_background_voice_task', _track_spawn)

    class _FakeRequest:
        query_params = {'stream': 'true', 'source_device': 'watch'}
        headers = {'content-type': 'audio/wav', 'accept': 'text/event-stream'}

        async def body(self):
            return b'RIFF' + b'\x00' * 100

        async def is_disconnected(self):
            # Simulate client tapping RING ME right after text completes.
            return True

    async def _fake_decode(*a, **kw):
        return b'\x00' * 3200, 16000, 1

    monkeypatch.setattr(router_mod, '_decode_voice_turn_audio_to_pcm', _fake_decode)

    async def _run():
        resp = await router_mod.external_agent_voice_turn_endpoint('agent-1', _FakeRequest(), uid='uid-1')
        try:
            async for _chunk in resp.body_iterator:
                pass
        except asyncio.CancelledError:
            pass
        if spawned_tasks:
            await asyncio.gather(*spawned_tasks, return_exceptions=True)

    asyncio.run(_run())
    assert len(created_rings) == 1
    uid, kw = created_rings[0]
    assert uid == 'uid-1'
    assert kw['reason'] == 'callback_ready'
    assert kw['source_device'] == 'watch'
    assert kw['reply_text'] == 'All done!'
    assert kw['audio_url'] == '/v1/external-agents/agent-1/voice-audio/cb1'


def test_generator_exit_on_yield_disconnect_still_creates_callback_ring(monkeypatch):
    from types import SimpleNamespace
    from routers import external_agents as router_mod

    created_rings = []
    spawned_tasks = []

    record = SimpleNamespace(id='agent-1', name='Gaia', adapter='openai', voice_id='af_heart')
    ctx = SimpleNamespace(
        chat_session=SimpleNamespace(id='sess-1'),
        user_message=SimpleNamespace(id='user-msg-1'),
        stored_external_thread_id='thread-1',
        history=[],
    )

    monkeypatch.setattr(router_mod.external_agents_db, 'get_external_agent', lambda uid, aid: record)
    monkeypatch.setattr(router_mod, 'resolve_voice_message_language', lambda uid, lang: 'en')
    monkeypatch.setattr(router_mod, 'transcribe_pcm_bytes', lambda *a, **kw: ('Check this', 'en'))
    monkeypatch.setattr(router_mod, 'prepare_external_agent_turn', lambda *a, **kw: ctx)
    monkeypatch.setattr(router_mod, 'create_external_agent_adapter', lambda *a, **kw: SimpleNamespace())

    async def _discover(uid, rec):
        return SimpleNamespace(default_voice=None)

    monkeypatch.setattr(router_mod, 'discover_agent_metadata', _discover)

    async def _stream_events(uid, ctx_arg, platform, adapter):
        yield SimpleNamespace(type='status', text='Working...')
        await asyncio.sleep(0.05)
        yield SimpleNamespace(type='done', text='Finished in background', external_thread_id='thread-1')

    monkeypatch.setattr(router_mod, 'stream_external_agent_turn_events', _stream_events)
    monkeypatch.setattr(
        router_mod,
        'finalize_external_agent_turn',
        lambda *a, **kw: (SimpleNamespace(id='ai-msg-2'), 'thread-1'),
    )

    async def _fake_tts(*a, **kw):
        return SimpleNamespace(audio=b'ID3fake', content_type='audio/mpeg', source='kokoro', voice_id='af_heart')

    monkeypatch.setattr(router_mod, 'synthesize_external_agent_speech', _fake_tts)
    monkeypatch.setattr(
        router_mod,
        '_store_voice_audio',
        lambda uid, aid, audio, ct, persistent_callback=False: f'/v1/external-agents/{aid}/voice-audio/cb2',
    )
    monkeypatch.setattr(
        router_mod,
        'create_and_notify_ring',
        lambda uid, **kw: created_rings.append((uid, kw)),
    )

    real_spawn = router_mod._spawn_background_voice_task

    def _track_spawn(coro):
        t = real_spawn(coro)
        spawned_tasks.append(t)
        return t

    monkeypatch.setattr(router_mod, '_spawn_background_voice_task', _track_spawn)

    class _FakeRequest:
        query_params = {'stream': 'true', 'source_device': 'watch'}
        headers = {'content-type': 'audio/wav', 'accept': 'text/event-stream'}

        async def body(self):
            return b'RIFF' + b'\x00' * 100

        async def is_disconnected(self):
            # Simulate Starlette ASGI 2.4+ where send() fails on yield and closes the generator with GeneratorExit.
            return False

    async def _fake_decode(*a, **kw):
        return b'\x00' * 3200, 16000, 1

    monkeypatch.setattr(router_mod, '_decode_voice_turn_audio_to_pcm', _fake_decode)

    async def _run():
        resp = await router_mod.external_agent_voice_turn_endpoint('agent-1', _FakeRequest(), uid='uid-1')
        gen = resp.body_iterator
        # Read first frame (transcript), then close generator like Starlette does on ClientDisconnect (GeneratorExit).
        first = await gen.__anext__()
        assert 'transcript' in first
        await gen.aclose()
        if spawned_tasks:
            await asyncio.gather(*spawned_tasks, return_exceptions=True)

    asyncio.run(_run())
    assert len(created_rings) == 1
    uid, kw = created_rings[0]
    assert uid == 'uid-1'
    assert kw['reason'] == 'callback_ready'
    assert kw['source_device'] == 'watch'
    assert kw['reply_text'] == 'Finished in background'
    assert kw['audio_url'] == '/v1/external-agents/agent-1/voice-audio/cb2'


def test_socket_disconnect_behind_base_http_middleware_triggers_callback_ring(monkeypatch):
    import socket
    import uvicorn
    from fastapi import FastAPI
    from starlette.middleware.base import BaseHTTPMiddleware
    from types import SimpleNamespace
    import routers.external_agents as router_mod

    monkeypatch.setenv('EXTERNAL_AGENT_VOICE_DETACH_SECONDS', '0')
    monkeypatch.setenv('EXTERNAL_AGENT_VOICE_FRONTDESK_ENABLED', 'false')

    record = SimpleNamespace(
        id='agent-bhm',
        name='Gaia',
        adapter='remind',
        voice_id='v1',
    )
    ctx = SimpleNamespace(
        chat_session=SimpleNamespace(id='sess-bhm'),
        user_message=SimpleNamespace(id='umsg-bhm'),
        stored_external_thread_id=None,
        history=[],
    )

    monkeypatch.setattr(router_mod.external_agents_db, 'get_external_agent', lambda uid, aid: record)
    monkeypatch.setattr(router_mod, 'create_external_agent_adapter', lambda *a, **kw: SimpleNamespace())

    async def _fake_discover(*a, **kw):
        return SimpleNamespace(default_voice=None)

    monkeypatch.setattr(router_mod, 'discover_agent_metadata', _fake_discover)
    monkeypatch.setattr(router_mod, 'resolve_voice_message_language', lambda uid, lang: 'en')
    monkeypatch.setattr(router_mod, 'transcribe_pcm_bytes', lambda *a, **kw: ('Check calendar', 'en'))
    monkeypatch.setattr(router_mod, 'prepare_external_agent_turn', lambda *a, **kw: ctx)
    monkeypatch.setattr(
        router_mod,
        'finalize_external_agent_turn',
        lambda uid, c, text, external_thread_id=None: (SimpleNamespace(id='aimsg-bhm'), 'thread-bhm'),
    )

    async def _fake_decode(*a, **kw):
        return b'\x00' * 3200, 16000, 1

    monkeypatch.setattr(router_mod, '_decode_voice_turn_audio_to_pcm', _fake_decode)

    agent_can_finish = asyncio.Event()

    async def _slow_stream(*a, **kw):
        await agent_can_finish.wait()
        yield SimpleNamespace(type='delta', text='Calendar checked in background')
        yield SimpleNamespace(type='done', text='Calendar checked in background', external_thread_id='thread-bhm')

    monkeypatch.setattr(router_mod, 'stream_external_agent_turn_events', _slow_stream)

    async def _fake_tts(*a, **kw):
        return SimpleNamespace(audio=b'ID3-bhm', content_type='audio/mpeg', source='kokoro', voice_id='af_bella')

    monkeypatch.setattr(router_mod, 'synthesize_external_agent_speech', _fake_tts)
    monkeypatch.setattr(router_mod, '_store_voice_audio', lambda *a, **kw: '/v1/external-agents/agent-bhm/voice-audio/bhm1')

    created_rings: list[tuple[str, dict]] = []
    ring_created_event = asyncio.Event()

    def _capture_ring(uid, **kw):
        created_rings.append((uid, kw))
        ring_created_event.set()
        return SimpleNamespace(id='ring-bhm')

    monkeypatch.setattr(router_mod, 'create_and_notify_ring', _capture_ring)

    app = FastAPI()

    class _DummyBHM(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            return await call_next(request)

    app.add_middleware(_DummyBHM)
    app.add_middleware(_DummyBHM)
    app.dependency_overrides[router_mod.get_current_user_id] = lambda: 'uid-bhm'
    app.include_router(router_mod.router)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()

    async def _run():
        config = uvicorn.Config(app, host='127.0.0.1', port=port, log_level='warning')
        server = uvicorn.Server(config)
        srv_task = asyncio.create_task(server.serve())
        try:
            for _ in range(50):
                if server.started:
                    break
                await asyncio.sleep(0.05)

            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            payload = b'RIFF' + b'\x00' * 100
            req = (
                f'POST /v1/external-agents/agent-bhm/voice-turn?stream=true&source_device=watch HTTP/1.1\r\n'
                f'Host: 127.0.0.1:{port}\r\n'
                f'Content-Type: audio/wav\r\n'
                f'Accept: text/event-stream\r\n'
                f'Content-Length: {len(payload)}\r\n\r\n'
            ).encode() + payload
            writer.write(req)
            await writer.drain()

            buf = b''
            while b'event: transcript' not in buf:
                chunk = await asyncio.wait_for(reader.read(4096), timeout=3.0)
                assert chunk, 'stream closed before transcript event'
                buf += chunk

            # Client taps RING ME -> closes socket while agent is still thinking.
            writer.close()
            await writer.wait_closed()
            await asyncio.sleep(0.2)

            # Now let the slow agent finish in the background.
            agent_can_finish.set()
            await asyncio.wait_for(ring_created_event.wait(), timeout=3.0)
        finally:
            server.should_exit = True
            await srv_task

    asyncio.run(_run())
    assert len(created_rings) == 1
    uid, kw = created_rings[0]
    assert uid == 'uid-bhm'
    assert kw['reason'] == 'callback_ready'
    assert kw['source_device'] == 'watch'
    assert kw['reply_text'] == 'Calendar checked in background'
    assert kw['audio_url'] == '/v1/external-agents/agent-bhm/voice-audio/bhm1'



