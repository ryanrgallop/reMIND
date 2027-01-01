"""Tests for uncropped speech-dense teaching selection and clean-candidate retry."""

import asyncio

from tests.unit.test_speaker_learning_pool import CONV, CONV_PATH, PERSON, UID, conversation, receipt_segments, seg, world  # noqa: F401
from utils import speaker_identification as teaching
from utils.speaker_learning_policy import plan_pooled_intervals


def test_plan_pooled_intervals_prefers_uncropped_dense_over_sparse_long_segment():
    sparse_long = seg(
        'long-sparse',
        0.0,
        24.0,
        text='one two three four five six seven eight nine ten',
    )
    uncropped_a = seg(
        'dense-a',
        30.0,
        38.5,
        text='this is a completely clean dense spoken segment with plenty of real words inside it',
    )
    uncropped_b = seg(
        'dense-b',
        40.0,
        43.5,
        text='another clean uncropped spoken turn with enough words',
    )
    plan = plan_pooled_intervals([sparse_long, uncropped_a, uncropped_b], [sparse_long, uncropped_a, uncropped_b])
    chosen_ids = [s['id'] for group in plan.contributors for s in group]
    assert chosen_ids == ['dense-a', 'dense-b']
    assert plan.intervals == [(30.0, 38.5), (40.0, 43.5)]


def test_plan_pooled_intervals_prefers_denser_long_segment_over_sparser_long_segment():
    sparse_long = seg(
        'sparse-22s',
        0.0,
        22.0,
        text='only a few words spread across a long silent pause',
    )
    dense_long = seg(
        'dense-11s',
        30.0,
        41.0,
        text='this eleven second segment has continuous speech throughout the entire duration with twenty five real words in it',
    )
    plan = plan_pooled_intervals([sparse_long, dense_long], [sparse_long, dense_long])
    chosen_ids = [s['id'] for group in plan.contributors for s in group]
    assert chosen_ids == ['dense-11s']


def test_extract_speaker_samples_retries_remaining_clean_segments_after_quality_reject(world, monkeypatch):  # noqa: F811
    store = world.store
    s1 = seg('bad-first', 0.0, 9.0, text='first candidate segment that fails verification on its audio')
    s2 = seg('bad-second', 10.0, 14.0, text='second candidate segment paired with first')
    s3 = seg('good-backup', 20.0, 30.5, text='clean backup segment that passes verification cleanly and stores the voiceprint')
    store.rows[CONV_PATH] = conversation(
        [s1, s2, s3],
        receipt=receipt_segments(['bad-first', 'bad-second', 'good-backup']),
    )

    calls = []

    async def fake_verify(wav_bytes, sample_rate, expected_text=None, language=None):
        calls.append(expected_text or '')
        if 'first candidate' in (expected_text or ''):
            return None, False, 'insufficient_words: 0/5'
        return expected_text, True, 'ok'

    monkeypatch.setattr(teaching, 'verify_and_transcribe_sample', fake_verify)

    outcome = asyncio.run(
        teaching.extract_speaker_samples(UID, PERSON, CONV, ['bad-first', 'bad-second', 'good-backup'])
    )
    assert outcome == 'stored'
    assert len(calls) == 2
    assert 'clean backup segment' in calls[1]
    assert store.rows[('users', UID, 'people', PERSON)]['speech_sample_source']['segment_ids'] == ['good-backup']


def test_speaker_sample_min_containment_env_override(monkeypatch):
    from utils import speaker_sample

    monkeypatch.setattr(speaker_sample, 'compute_text_containment', lambda _a, _b: 0.85)
    words = [{'text': 'one two three four five six', 'speaker': 'SPEAKER_00'}]

    monkeypatch.delenv('SELFHOST_SPEAKER_SAMPLE_MIN_CONTAINMENT', raising=False)
    _, ok_default, reason_default = speaker_sample._validate_transcription(words, 'expected', 'en')
    assert ok_default is False
    assert reason_default == 'text_mismatch: containment=0.85'

    monkeypatch.setenv('SELFHOST_SPEAKER_SAMPLE_MIN_CONTAINMENT', '0.80')
    _, ok_override, reason_override = speaker_sample._validate_transcription(words, 'expected', 'en')
    assert ok_override is True
    assert reason_override == 'ok'
