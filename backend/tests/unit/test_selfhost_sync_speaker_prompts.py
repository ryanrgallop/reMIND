import importlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from utils.speaker_tag_prompts import selection

NOW = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)


def _segment(sid, speaker, start, end, text='hello there how are you doing today', **extra):
    return {'id': sid, 'speaker_id': speaker, 'start': start, 'end': end, 'text': text, **extra}


def _conversation(cid='c1', hours_ago=2, segments=None, **extra):
    return {
        'id': cid,
        'started_at': NOW - timedelta(hours=hours_ago),
        'status': 'completed',
        'audio_files': [{'chunk_timestamps': [(NOW - timedelta(hours=hours_ago)).timestamp()], 'duration': 300.0}],
        'structured': {'title': 'Chat'},
        'transcript_segments': segments or [],
        **extra,
    }


def test_uncropped_dense_run_wins_over_longer_cropped_run_for_same_speaker():
    conv = _conversation(
        segments=[
            _segment('long_sparse', 0, 0, 25, text='yeah okay'),
            _segment('other', 1, 26, 28, text='short reply'),
            _segment('clean_short', 0, 30, 38, text='this is a clean eight second utterance'),
        ]
    )
    prompts = selection.select_prompts(
        [conv], now=NOW, owner_has_voice=False, named_allowed=True, answered=set(), people={}
    )
    assert len(prompts) == 1
    assert prompts[0].segment_ids == ['clean_short']
    assert (prompts[0].clip_start, prompts[0].clip_end) == (30.0, 38.0)


def test_uncropped_dense_candidates_are_verified_before_sparse_cropped_candidates():
    sparse_conv = _conversation(
        cid='sparse',
        hours_ago=1,
        segments=[_segment('s1', 0, 0, 26, text='two words')],
    )
    clean_conv = _conversation(
        cid='clean',
        hours_ago=2,
        segments=[_segment('s2', 0, 0, 8, text='this is a clean eight second clip')],
    )
    order = []
    selection.select_prompts(
        [sparse_conv, clean_conv],
        now=NOW,
        owner_has_voice=False,
        named_allowed=True,
        answered=set(),
        people={},
        verify=lambda row, prompt, text: order.append(row['id']) or False,
        max_verifications=2,
    )
    assert order == ['clean', 'sparse']


def test_service_verify_budget_and_max_verifications_env_overrides(monkeypatch):
    import utils.speaker_tag_prompts.service as service

    monkeypatch.delenv('SELFHOST_SPEAKER_TAG_LIST_VERIFY_BUDGET_SECONDS', raising=False)
    monkeypatch.delenv('SELFHOST_SPEAKER_TAG_MAX_VERIFICATIONS', raising=False)
    service = importlib.reload(service)
    assert service.LIST_VERIFY_BUDGET_SECONDS == 8.0
    assert service.LIST_MAX_VERIFICATIONS == 4

    monkeypatch.setenv('SELFHOST_SPEAKER_TAG_LIST_VERIFY_BUDGET_SECONDS', '20.0')
    monkeypatch.setenv('SELFHOST_SPEAKER_TAG_MAX_VERIFICATIONS', '12')
    service = importlib.reload(service)
    assert service.LIST_VERIFY_BUDGET_SECONDS == 20.0
    assert service.LIST_MAX_VERIFICATIONS == 12


def test_finalize_sync_audio_files_returns_finalized_ids(monkeypatch):
    from utils.sync import pipeline

    class FakeAudioFile:
        def model_dump(self):
            return {'id': 'af1', 'chunk_timestamps': [100.0], 'duration': 10.0}

    monkeypatch.setattr(
        pipeline.conversations_db,
        'create_audio_files_from_chunks',
        lambda uid, cid: [FakeAudioFile()] if cid == 'c1' else [],
    )
    updated = []
    monkeypatch.setattr(
        pipeline.conversations_db,
        'update_conversation',
        lambda uid, cid, payload: updated.append((cid, payload)),
    )
    monkeypatch.setattr(pipeline, 'precache_conversation_audio', lambda *a, **kw: None)
    monkeypatch.setattr(pipeline, 'is_audio_merge_dispatch_enabled', lambda: False)

    finalized = pipeline._finalize_sync_audio_files('u1', {'new_memories': {'c1', 'c2'}, 'updated_memories': set()})
    assert finalized == ['c1']
    assert [cid for cid, _ in updated] == ['c1']


def test_clear_tag_prompts_empty_deletes_field(monkeypatch):
    from google.cloud import firestore
    from database import voice_profiles as vp_db

    writes = []

    class FakeRef:
        def set(self, data, merge=False):
            writes.append((data, merge))

    monkeypatch.setattr(vp_db, '_state_ref', lambda uid, client=None: FakeRef())
    vp_db.clear_tag_prompts_empty('u1')
    assert writes == [({'last_empty_check_at': firestore.DELETE_FIELD}, True)]
