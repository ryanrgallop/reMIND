"""Tests for acoustic voice grouping in sync speaker identification."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import numpy as np

from models.transcript_segment import TranscriptSegment
from utils.stt.speaker_match import select_speaker_match
from utils.sync.speaker_identity import (
    PersonEmbeddingsCache,
    SpeakerIdentityDependencies,
    USER_SELF_PERSON_ID,
    identify_speakers_for_segments,
)


def _unit(vec: list[float]) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32).reshape(1, -1)
    return arr / float(np.linalg.norm(arr))


def _cosine_distance(a: np.ndarray, b: np.ndarray) -> float:
    aa = np.asarray(a, dtype=np.float32).reshape(-1)
    bb = np.asarray(b, dtype=np.float32).reshape(-1)
    return float(1.0 - np.dot(aa, bb) / (np.linalg.norm(aa) * np.linalg.norm(bb)))


class _DummyMetric:
    def labels(self, **kwargs):
        return self

    def inc(self):
        return None


def _run_sync(segments, clip_embeddings_by_speaker, cache):
    def _collect(audio_bytes, spans):
        # Identify which speaker owns this span by start time.
        start = spans[0][0]
        return SimpleNamespace(clips=[(f'spk:{int(start)}'.encode(), 6.0)], available_seconds=6.0)

    def _extract(clip_wav, filename):
        key = int(clip_wav.decode().split(':')[1])
        return clip_embeddings_by_speaker[key]

    deps = SpeakerIdentityDependencies(
        speaker_embedding_configured=lambda: True,
        extract_embedding_from_bytes=_extract,
        compare_embeddings=_cosine_distance,
        select_speaker_match=select_speaker_match,
        detect_speaker_from_text=lambda *args, **kwargs: None,
        collect_speaker_audio=_collect,
        logger=logging.getLogger('test.sync_speaker_matching'),
        speaker_decisions=_DummyMetric(),
    )
    identify_speakers_for_segments(
        segments,
        b'fake-wav',
        cache,
        'uid-1',
        dependencies=deps,
    )


def test_split_owner_and_person_chunks_group_and_both_accept():
    owner_emb = _unit([1.0, 0.0, 0.0, 0.0])
    alice_emb = _unit([0.0, 1.0, 0.0, 0.0])
    cache = PersonEmbeddingsCache(named_allowed=True)
    cache[USER_SELF_PERSON_ID] = {'name': 'Owner', 'embedding': owner_emb}
    cache['person-alice'] = {'name': 'Alice', 'embedding': alice_emb}

    # Two split chunks of Owner (<0.55 apart) and two split chunks of Alice (<0.55 apart).
    owner_chunk_a = _unit([0.92, 0.0, 0.39, 0.0])
    owner_chunk_b = _unit([0.88, 0.0, 0.47, 0.0])
    alice_chunk_a = _unit([0.0, 0.90, 0.0, 0.43])
    alice_chunk_b = _unit([0.0, 0.86, 0.0, 0.51])
    assert _cosine_distance(owner_chunk_a, owner_chunk_b) < 0.55
    assert _cosine_distance(alice_chunk_a, alice_chunk_b) < 0.55

    segments = [
        TranscriptSegment(id='s0', text='hi', speaker='SPEAKER_00', speaker_id=0, is_user=False, start=0.0, end=6.0),
        TranscriptSegment(id='s1', text='hey', speaker='SPEAKER_01', speaker_id=1, is_user=False, start=10.0, end=16.0),
        TranscriptSegment(id='s2', text='more', speaker='SPEAKER_02', speaker_id=2, is_user=False, start=20.0, end=26.0),
        TranscriptSegment(id='s3', text='yep', speaker='SPEAKER_03', speaker_id=3, is_user=False, start=30.0, end=36.0),
    ]
    _run_sync(
        segments,
        {0: owner_chunk_a, 10: owner_chunk_b, 20: alice_chunk_a, 30: alice_chunk_b},
        cache,
    )

    assert segments[0].is_user is True
    assert segments[1].is_user is True
    assert segments[2].person_id == 'person-alice'
    assert segments[3].person_id == 'person-alice'


def test_distinct_voice_matching_already_claimed_person_stays_duplicate_person():
    alice_emb = _unit([0.0, 1.0, 0.0, 0.0])
    cache = PersonEmbeddingsCache(named_allowed=True)
    cache['person-alice'] = {'name': 'Alice', 'embedding': alice_emb}

    # Two voices that both land <0.65 from Alice, but are >0.55 apart from each other.
    voice_a = _unit([0.82, 0.57, 0.0, 0.0])
    voice_b = _unit([-0.82, 0.57, 0.0, 0.0])
    assert _cosine_distance(voice_a, alice_emb) < 0.65
    assert _cosine_distance(voice_b, alice_emb) < 0.65
    assert _cosine_distance(voice_a, voice_b) > 0.55

    segments = [
        TranscriptSegment(id='s0', text='first', speaker='SPEAKER_00', speaker_id=0, is_user=False, start=0.0, end=8.0),
        TranscriptSegment(id='s1', text='second', speaker='SPEAKER_01', speaker_id=1, is_user=False, start=10.0, end=16.0),
    ]
    _run_sync(segments, {0: voice_a, 10: voice_b}, cache)

    assert segments[0].person_id == 'person-alice'
    assert segments[1].person_id is None
    assert segments[1].speaker_identity_status == 'no_match'


def test_noisy_same_person_chunks_between_055_and_064_group_and_both_accept():
    alice_emb = _unit([0.0, 1.0, 0.0, 0.0])
    cache = PersonEmbeddingsCache(named_allowed=True)
    cache['person-alice'] = {'name': 'Alice', 'embedding': alice_emb}

    # Two noisy chunks of Alice ~0.58 apart from each other, both strongly matching Alice (<0.30).
    chunk_a = _unit([0.54, 0.84, 0.0, 0.0])
    chunk_b = _unit([-0.54, 0.84, 0.0, 0.0])
    assert 0.55 < _cosine_distance(chunk_a, chunk_b) < 0.64
    assert _cosine_distance(chunk_a, alice_emb) < 0.30
    assert _cosine_distance(chunk_b, alice_emb) < 0.30

    segments = [
        TranscriptSegment(id='s0', text='first', speaker='SPEAKER_00', speaker_id=0, is_user=False, start=0.0, end=8.0),
        TranscriptSegment(id='s1', text='second', speaker='SPEAKER_01', speaker_id=1, is_user=False, start=10.0, end=18.0),
    ]
    _run_sync(segments, {0: chunk_a, 10: chunk_b}, cache)

    assert segments[0].person_id == 'person-alice'
    assert segments[1].person_id == 'person-alice'


def test_distinct_voices_near_owner_still_contend_as_ambiguous():
    owner_emb = _unit([1.0, 0.0, 0.0, 0.0])
    cache = PersonEmbeddingsCache(named_allowed=True)
    cache[USER_SELF_PERSON_ID] = {'name': 'Owner', 'embedding': owner_emb}

    # Two acoustically distinct voices (>=0.55 apart from each other) that both
    # sit ~0.45 from the owner (within 0.10 margin) must still contend as ambiguous.
    voice_a = _unit([0.55, 0.835, 0.0, 0.0])
    voice_b = _unit([0.55, -0.835, 0.0, 0.0])
    assert _cosine_distance(voice_a, voice_b) > 0.55
    assert _cosine_distance(voice_a, owner_emb) < 0.65
    assert _cosine_distance(voice_b, owner_emb) < 0.65

    segments = [
        TranscriptSegment(id='s0', text='one', speaker='SPEAKER_00', speaker_id=0, is_user=False, start=0.0, end=6.0),
        TranscriptSegment(id='s1', text='two', speaker='SPEAKER_01', speaker_id=1, is_user=False, start=10.0, end=16.0),
    ]
    _run_sync(segments, {0: voice_a, 10: voice_b}, cache)

    assert segments[0].is_user is False
    assert segments[1].is_user is False
    assert segments[0].speaker_identity_status == 'ambiguous'
    assert segments[1].speaker_identity_status == 'ambiguous'
