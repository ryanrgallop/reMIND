"""selfhost: live lines are proven on the live store when the safety WAL copy overlaps it.

Mirror of test_speaker_sync_store.two_stores with the stores swapped: the live .batch.enc chunks carry the voices
and the pendant's re-uploaded WAL (.opus.enc) overlaps them with one wrong voice. Without the seam every live line
is refused as ambiguous and the pass ends 'unavailable'.
"""

import pytest

from tests.unit.test_conversation_speaker_resolution_stage import (
    STARTED,
    FakeAudio,
    _conversation,
    _span_manifest,
    env,  # noqa: F401
    stage,
)
from tests.unit.test_speaker_sync_store import _chunk, _session_class
from utils.conversations import speaker_sync_store as store
from utils.speakers import processing as speaker_evidence

SR = stage.SAMPLE_RATE
ORIGIN = STARTED.timestamp()
PLAN = [0, 1] * 4


@pytest.fixture
def live_and_wal(monkeypatch):
    audio = FakeAudio(PLAN)
    live = [(f'{i}.batch.enc', start, data) for i, (start, data) in enumerate(audio.chunks)]
    wal_pcm = b"\x70\x17" * int(32 * SR)  # 6000: FakeDiarizer reads this as voice 5.
    chunks = [_chunk(path, start, len(data) / 2 / SR, is_batch=True) for path, start, data in live]
    chunks.append(_chunk('0.opus.enc', ORIGIN + 1.0, 32))
    pcm = {path: data for path, _, data in live} | {'0.opus.enc': wal_pcm}
    reads = []
    session = _session_class(chunks, pcm, reads)
    monkeypatch.setattr(stage, 'AudioChunkReadSession', session)
    monkeypatch.setattr(store, 'AudioChunkReadSession', session)
    monkeypatch.setenv('SPEAKER_EVIDENCE_MODE', 'serve')
    monkeypatch.setenv('SPEAKER_EVIDENCE_MODE_SERVE_PERCENT', '100')
    monkeypatch.setenv('AUDIO_TIMELINE_V2', 'false')
    monkeypatch.setattr(speaker_evidence, '_roster', lambda *_: [])
    monkeypatch.setattr(speaker_evidence.storage, 'store_evidence', lambda *a, **kw: None)
    files = [
        _span_manifest(
            ORIGIN, [(c['span']['start'], c['span']['start'] + c['span']['samples'] / SR) for c in chunks[:-1]]
        ),
        _span_manifest(ORIGIN, [(ORIGIN + 1.0, ORIGIN + 33.0)], file_id='af2'),
    ]
    return files, reads


def _resolve(files):
    conversation = _conversation(PLAN, scopes=[f'{i // 4:012x}' for i in range(len(PLAN))])
    for segment in conversation.transcript_segments:
        segment.audio_capture_start = ORIGIN + segment.start
        segment.audio_capture_end = ORIGIN + segment.end
    conversation.audio_files = files
    stage.resolve_speakers_for_processing('u1', conversation)
    return conversation


def test_live_lines_resolve_from_the_live_store_and_the_wal_is_never_read(env, live_and_wal, monkeypatch):  # noqa: F811
    _, diarizer = env
    files, reads = live_and_wal
    monkeypatch.setenv(store.SELFHOST_LIVE_BATCH_STORE_ENV, 'true')
    conversation = _resolve(files)
    assert diarizer.calls == len(PLAN)
    assert reads and all(path.endswith('.batch.enc') for path in reads)
    assert conversation.speaker_resolution.status == 'resolved'
    ids = [s.speaker_id for s in conversation.transcript_segments]
    assert len(set(ids)) == 2 and ids[:2] == ids[2:4] and ids[0] != ids[1]


def test_flag_off_keeps_omis_refusal(env, live_and_wal, monkeypatch):  # noqa: F811
    _, diarizer = env
    monkeypatch.delenv(store.SELFHOST_LIVE_BATCH_STORE_ENV, raising=False)
    conversation = _resolve(live_and_wal[0])
    assert diarizer.calls == 0
    assert conversation.speaker_resolution.status == 'unavailable'


def test_live_store_overlapping_itself_still_refuses(env, live_and_wal, monkeypatch):  # noqa: F811
    _, diarizer = env
    files, _ = live_and_wal
    monkeypatch.setenv(store.SELFHOST_LIVE_BATCH_STORE_ENV, 'true')
    session = store.AudioChunkReadSession
    session_chunks = session(None).chunks
    session_chunks.append(_chunk('dup.batch.enc', ORIGIN + 0.5, 32, is_batch=True))
    conversation = _resolve(files)
    assert diarizer.calls == 0
    assert conversation.speaker_resolution.status == 'unavailable'
