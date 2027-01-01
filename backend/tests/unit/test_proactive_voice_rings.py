from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import threading

import pytest

from models.approval_queue import AgentRingCreate, AgentRingRecord
from routers import approvals as approvals_router
from utils import approval_queue as approval_queue_utils


def test_jwt_auth_helpers_await_get_current_user_id(monkeypatch):
    async def _fake_get_uid(authorization: str) -> str:
        assert authorization == 'Bearer jwt-token'
        return 'user-123'

    monkeypatch.setattr(approvals_router, 'get_current_user_id', _fake_get_uid)

    uid_read = asyncio.run(approvals_router._get_uid_from_user_or_mcp_key('Bearer jwt-token'))
    uid_notify = asyncio.run(approvals_router._get_uid_for_agent_notify('Bearer jwt-token'))
    assert uid_read == 'user-123'
    assert uid_notify == 'user-123'


def test_ring_endpoint_speak_synthesizes_and_attaches_audio(monkeypatch):
    now = datetime.now(timezone.utc)
    fake_agent = SimpleNamespace(id='agent-1', name='Atlas', adapter='remind_agent')
    captured: dict = {}

    monkeypatch.setattr(approvals_router, '_enforce_agent_action_rate_limit', lambda uid, bucket: None)
    monkeypatch.setattr(approvals_router.external_agents_db, 'get_external_agent', lambda uid, aid: fake_agent)
    monkeypatch.setattr(approvals_router, 'create_external_agent_adapter', lambda agent, uid: object())

    async def _fake_discover(uid, agent, force_refresh=False):
        return SimpleNamespace(native_tts=True, voice_id='voice-1')

    async def _fake_synth(uid, text, agent, adapter, discovered=None, voice_override=None, response_format='mp3'):
        captured['spoken_text'] = text
        captured['voice_override'] = voice_override
        captured['response_format'] = response_format
        return SimpleNamespace(audio=b'ID3fake-mp3', content_type='audio/mpeg')

    def _fake_store(uid, agent_id, audio_bytes, content_type, *, persistent_callback=False):
        captured['stored'] = (uid, agent_id, audio_bytes, content_type, persistent_callback)
        return f'/v1/external-agents/{agent_id}/voice-audio/audio-42'

    def _fake_create_ring(uid, **kwargs):
        captured['ring_kwargs'] = kwargs
        return AgentRingRecord(
            id='ring-1',
            uid=uid,
            agent_id=kwargs['agent_id'],
            agent_name=kwargs['agent_name'],
            reason=kwargs['reason'],
            title=kwargs['title'],
            message=kwargs['message'],
            audio_url=kwargs['audio_url'],
            audio_content_type=kwargs['audio_content_type'],
            reply_text=kwargs['reply_text'],
            priority=kwargs['priority'],
            status='pending',
            created_at=now,
            expires_at=now + timedelta(seconds=1800),
        )

    import routers.external_agents as ext_agents_router

    monkeypatch.setattr(ext_agents_router, 'discover_agent_metadata', _fake_discover)
    monkeypatch.setattr(approvals_router, 'synthesize_external_agent_speech', _fake_synth)
    monkeypatch.setattr(ext_agents_router, '_store_voice_audio', _fake_store)
    monkeypatch.setattr(approvals_router, 'create_and_notify_ring', _fake_create_ring)

    body = AgentRingCreate(
        reason='callback_ready',
        title='Quick check-in',
        message='Disk usage hit 91 percent. Want me to clear five unused images?',
        speak=True,
        voice_id='custom-voice',
    )
    resp = asyncio.run(approvals_router.ring_external_agent_watch_endpoint('agent-1', body, uid='user-1'))

    assert resp.audio_url == '/v1/external-agents/agent-1/voice-audio/audio-42'
    assert resp.audio_content_type == 'audio/mpeg'
    assert resp.reply_text == body.message
    assert captured['voice_override'] == 'custom-voice'
    assert captured['stored'][4] is True


def test_ring_endpoint_speak_falls_back_cleanly_on_tts_error(monkeypatch):
    now = datetime.now(timezone.utc)
    fake_agent = SimpleNamespace(id='agent-1', name='Atlas', adapter='remind_agent')

    monkeypatch.setattr(approvals_router, '_enforce_agent_action_rate_limit', lambda uid, bucket: None)
    monkeypatch.setattr(approvals_router.external_agents_db, 'get_external_agent', lambda uid, aid: fake_agent)
    monkeypatch.setattr(approvals_router, 'create_external_agent_adapter', lambda agent, uid: object())

    async def _fake_discover(uid, agent, force_refresh=False):
        return None

    async def _failing_synth(*args, **kwargs):
        raise RuntimeError('tts backend offline')

    def _fake_create_ring(uid, **kwargs):
        return AgentRingRecord(
            id='ring-2',
            uid=uid,
            agent_id=kwargs['agent_id'],
            agent_name=kwargs['agent_name'],
            reason=kwargs['reason'],
            title=kwargs['title'],
            message=kwargs['message'],
            audio_url=kwargs['audio_url'],
            audio_content_type=kwargs['audio_content_type'],
            reply_text=kwargs['reply_text'],
            priority=kwargs['priority'],
            status='pending',
            created_at=now,
            expires_at=now + timedelta(seconds=1800),
        )

    import routers.external_agents as ext_agents_router

    monkeypatch.setattr(ext_agents_router, 'discover_agent_metadata', _fake_discover)
    monkeypatch.setattr(approvals_router, 'synthesize_external_agent_speech', _failing_synth)
    monkeypatch.setattr(approvals_router, 'create_and_notify_ring', _fake_create_ring)

    body = AgentRingCreate(
        reason='callback_ready',
        title='Quick check-in',
        message='Fallback test',
        speak=True,
    )
    resp = asyncio.run(approvals_router.ring_external_agent_watch_endpoint('agent-1', body, uid='user-1'))
    assert resp.audio_url is None
    assert resp.reply_text == 'Fallback test'


def test_watch_inbox_pubsub_notifies_across_threads():
    async def _run():
        sub = approval_queue_utils.subscribe_watch_inbox('user-pubsub')
        _, queue = sub
        try:
            t = threading.Thread(target=lambda: approval_queue_utils.notify_watch_inbox_changed('user-pubsub', 'ring'))
            t.start()
            t.join()
            got = await asyncio.wait_for(queue.get(), timeout=2.0)
            assert got == 'ring'
        finally:
            approval_queue_utils.unsubscribe_watch_inbox('user-pubsub', sub)

    asyncio.run(_run())


def test_watch_inbox_keepalive_and_subscriber_cap():
    assert approvals_router._WATCH_INBOX_STREAM_KEEPALIVE_SECONDS == 55.0

    async def _run():
        subs = []
        try:
            for _ in range(approval_queue_utils._MAX_WATCH_INBOX_SUBSCRIBERS_PER_USER + 1):
                subs.append(approval_queue_utils.subscribe_watch_inbox('user-cap'))
            # Oldest subscriber should have received eviction marker.
            evicted = await asyncio.wait_for(subs[0][1].get(), timeout=1.0)
            assert evicted == approval_queue_utils._WATCH_INBOX_EVICTED_EVENT
            # Remaining subscribers still receive normal notifications.
            notified = approval_queue_utils.notify_watch_inbox_changed('user-cap', 'ring')
            assert notified == approval_queue_utils._MAX_WATCH_INBOX_SUBSCRIBERS_PER_USER
            got = await asyncio.wait_for(subs[-1][1].get(), timeout=1.0)
            assert got == 'ring'
        finally:
            for sub in subs:
                approval_queue_utils.unsubscribe_watch_inbox('user-cap', sub)

    asyncio.run(_run())


def test_watch_inbox_stream_exits_on_eviction_and_auth_recheck(monkeypatch):
    from fastapi import HTTPException
    from models.approval_queue import WatchInboxResponse

    async def _fake_snapshot(uid: str) -> WatchInboxResponse:
        return WatchInboxResponse(pending_approvals=[], pending_rings=[], server_time=datetime.now(timezone.utc))

    class _FakeRequest:
        async def is_disconnected(self) -> bool:
            return False

    monkeypatch.setattr(approvals_router, '_load_watch_inbox_snapshot', _fake_snapshot)

    async def _run_eviction():
        resp = await approvals_router.stream_watch_approval_inbox_endpoint(
            _FakeRequest(), authorization='Bearer tok', uid='user-stream-evict'
        )
        gen = resp.body_iterator
        first_chunk = await gen.__anext__()
        assert 'event: inbox' in first_chunk
        approval_queue_utils.notify_watch_inbox_changed(
            'user-stream-evict', approval_queue_utils._WATCH_INBOX_EVICTED_EVENT
        )
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(gen.__anext__(), timeout=2.0)

    asyncio.run(_run_eviction())

    async def _failing_auth(authorization: str) -> str:
        raise HTTPException(status_code=401, detail='Token has been revoked')

    monkeypatch.setattr(approvals_router, 'get_current_user_id', _failing_auth)
    monkeypatch.setattr(approvals_router, '_WATCH_INBOX_STREAM_AUTH_RECHECK_SECONDS', 0.0)

    async def _run_auth_revoked():
        resp = await approvals_router.stream_watch_approval_inbox_endpoint(
            _FakeRequest(), authorization='Bearer revoked', uid='user-stream-auth'
        )
        gen = resp.body_iterator
        first_chunk = await gen.__anext__()
        assert 'event: inbox' in first_chunk
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(gen.__anext__(), timeout=2.0)

    asyncio.run(_run_auth_revoked())


def test_ring_endpoint_stores_voice_audio_off_event_loop(monkeypatch):
    now = datetime.now(timezone.utc)
    fake_agent = SimpleNamespace(id='agent-1', name='Atlas', adapter='remind_agent')
    store_thread_ids: list[int] = []
    main_thread_id = threading.get_ident()

    monkeypatch.setattr(approvals_router, '_enforce_agent_action_rate_limit', lambda uid, bucket: None)
    monkeypatch.setattr(approvals_router.external_agents_db, 'get_external_agent', lambda uid, aid: fake_agent)
    monkeypatch.setattr(approvals_router, 'create_external_agent_adapter', lambda agent, uid: object())

    async def _fake_discover(uid, agent, force_refresh=False):
        return SimpleNamespace(native_tts=True, voice_id='voice-1')

    async def _fake_synth(uid, text, agent, adapter, discovered=None, voice_override=None, response_format='mp3'):
        return SimpleNamespace(audio=b'ID3fake-mp3', content_type='audio/mpeg')

    def _fake_store(uid, agent_id, audio_bytes, content_type, *, persistent_callback=False):
        store_thread_ids.append(threading.get_ident())
        return f'/v1/external-agents/{agent_id}/voice-audio/audio-99'

    def _fake_create_ring(uid, **kwargs):
        return AgentRingRecord(
            id='ring-99',
            uid=uid,
            agent_id=kwargs['agent_id'],
            agent_name=kwargs['agent_name'],
            reason=kwargs['reason'],
            title=kwargs['title'],
            message=kwargs['message'],
            audio_url=kwargs['audio_url'],
            audio_content_type=kwargs['audio_content_type'],
            reply_text=kwargs['reply_text'],
            priority=kwargs['priority'],
            status='pending',
            created_at=now,
            expires_at=now + timedelta(seconds=1800),
        )

    import routers.external_agents as ext_agents_router

    monkeypatch.setattr(ext_agents_router, 'discover_agent_metadata', _fake_discover)
    monkeypatch.setattr(approvals_router, 'synthesize_external_agent_speech', _fake_synth)
    monkeypatch.setattr(ext_agents_router, '_store_voice_audio', _fake_store)
    monkeypatch.setattr(approvals_router, 'create_and_notify_ring', _fake_create_ring)

    body = AgentRingCreate(reason='callback_ready', title='Check-in', message='Hello', speak=True)
    resp = asyncio.run(approvals_router.ring_external_agent_watch_endpoint('agent-1', body, uid='user-1'))
    assert resp.audio_url == '/v1/external-agents/agent-1/voice-audio/audio-99'
    assert store_thread_ids and store_thread_ids[0] != main_thread_id
