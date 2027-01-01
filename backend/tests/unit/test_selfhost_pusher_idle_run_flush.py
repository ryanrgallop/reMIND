"""selfhost: PUSHER_IDLE_RUN_FLUSH_SECONDS closes an idle live run on the backend's heartbeat.

Upstream stores a live run only when the next audio arrives, 60 s of audio accumulate or the socket closes. On the
pendant the last run of a stretch sat in memory for 6.5 min (19 Nov 16:52:50Z run, stored 16:59:20Z), after the
app's safety WAL had already been checked against stored live audio. Reuses upstream's timeline harness.
"""

import asyncio
import struct
import time

import routers.pusher as pusher
from tests.unit.test_pusher_audio_timeline import (  # noqa: F401  (env is a fixture)
    RATE,
    FakeWebSocket,
    _audio,
    _conversation,
    _run,
    env,
)


def _heartbeat() -> bytes:
    return struct.pack('<I', 100)


class ScriptedWebSocket(FakeWebSocket):
    """Frames are (delay seconds, frame); after the last one it stays open until released."""

    def __init__(self, script, release):
        super().__init__([])
        self.script = list(script)
        self.release = release

    async def receive_bytes(self):
        if not self.script:
            await self.release.wait()
            raise pusher.WebSocketDisconnect(1000)
        delay, frame = self.script.pop(0)
        await asyncio.sleep(delay)
        return frame


async def _uploads_while_open(env, script, wait=3.0):
    release = asyncio.Event()
    task = asyncio.create_task(_run(ScriptedWebSocket(script, release)))
    deadline = time.monotonic() + wait
    while not env and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    while_open = list(env)
    release.set()
    await task
    return while_open


async def test_idle_run_is_stored_while_the_socket_stays_open(env, monkeypatch):
    monkeypatch.setenv('PUSHER_IDLE_RUN_FLUSH_SECONDS', '0.1')
    monkeypatch.setattr(pusher, 'PRIVATE_CLOUD_BATCH_MAX_AGE', 0.05)
    pcm = b'\x01\x00' * (RATE // 2)
    while_open = await _uploads_while_open(
        env, [(0, _conversation('c1')), (0, _audio(1000.0, pcm)), (0.2, _heartbeat())]
    )
    assert [(cid, chunk['timestamp'], chunk['data']) for cid, chunk in while_open] == [('c1', 1000.0, pcm)]
    assert len(env) == 1, 'nothing left to store at disconnect'


async def test_flag_off_keeps_upstream_behaviour(env, monkeypatch):
    monkeypatch.delenv('PUSHER_IDLE_RUN_FLUSH_SECONDS', raising=False)
    monkeypatch.setattr(pusher, 'PRIVATE_CLOUD_BATCH_MAX_AGE', 0.05)
    pcm = b'\x01\x00' * (RATE // 2)
    while_open = await _uploads_while_open(
        env, [(0, _conversation('c1')), (0, _audio(1000.0, pcm)), (0.2, _heartbeat())], wait=2.0
    )
    assert while_open == [], 'upstream holds the run until the socket closes'
    assert len(env) == 1 and env[0][1]['data'] == pcm


async def test_heartbeat_inside_the_idle_window_does_not_split_a_run(env, monkeypatch):
    monkeypatch.setenv('PUSHER_IDLE_RUN_FLUSH_SECONDS', '5')
    pcm = b'\x02\x00' * (RATE // 2)
    ws = FakeWebSocket([_conversation('c1'), _audio(2000.0, pcm), _heartbeat(), _audio(2000.5, pcm)])
    await _run(ws)
    assert len(env) == 1 and env[0][1]['data'] == pcm + pcm
