"""selfhost: speaker readers follow v3 recording audio aliases, limited to the conversation's manifest."""

import pytest

from utils.other import audio_chunks, v3_alias_audio_chunks

UID, CONV, REC = 'u1', 'derived-1', 'recording-1'


def _chunk(ts, owner=REC):
    return {'timestamp': ts, 'path': f'chunks/{UID}/{owner}/{ts:.3f}.batch.enc', 'size': 10}


@pytest.fixture
def stores(monkeypatch):
    conversations = {
        CONV: {
            'id': CONV,
            'v3_derived': True,
            'audio_files': [
                {'id': 'a1', 'recording_id': REC, 'recording_file_id': 'f1', 'chunk_timestamps': [100.0, 160.0]}
            ],
        },
        REC: {
            'id': REC,
            'recording': True,
            'claims': [{'conversation_id': CONV}],
            'audio_files': [{'id': 'f1', 'chunk_timestamps': [100.0, 160.0, 300.0]}],
        },
    }
    listings = {REC: [_chunk(100.0), _chunk(160.0), _chunk(300.0)], CONV: []}
    calls = []

    def get_conversation(uid, cid):
        assert uid == UID
        return conversations.get(cid)

    def list_audio_chunks(uid, cid, **kwargs):
        calls.append((uid, cid, kwargs))
        return list(listings.get(cid, []))

    from database import conversations as conversations_db

    monkeypatch.setattr(conversations_db, 'get_conversation', get_conversation)
    monkeypatch.setattr(audio_chunks.storage, 'list_audio_chunks', list_audio_chunks)
    return conversations, listings, calls


def test_off_by_default(monkeypatch, stores):
    monkeypatch.delenv('OMI_V3_SPEAKER_AUDIO_ALIASES', raising=False)
    assert audio_chunks.AudioChunkReadSession(UID, CONV).chunks == []


def test_lists_only_manifest_chunks_of_the_aliased_recording(monkeypatch, stores):
    monkeypatch.setenv('OMI_V3_SPEAKER_AUDIO_ALIASES', 'true')
    _, _, calls = stores
    chunks = audio_chunks.AudioChunkReadSession(UID, CONV).chunks
    assert sorted(c['timestamp'] for c in chunks) == [100.0, 160.0]  # 300.0 belongs to another conversation
    assert [c[1] for c in calls] == [CONV, REC]
    assert all('deadline' in c[2] for c in calls)


def test_superseded_file_version_follows_to_current_file(monkeypatch, stores):
    # the recording grew after the copy was planned; its file is now f2 and f1 is a legacy id.
    monkeypatch.setenv('OMI_V3_SPEAKER_AUDIO_ALIASES', 'true')
    conversations, _, _ = stores
    conversations[REC]['audio_files'] = [{'id': 'f2', 'legacy_ids': ['f1'], 'chunk_timestamps': [100.0, 160.0, 300.0]}]
    chunks = audio_chunks.AudioChunkReadSession(UID, CONV).chunks
    assert sorted(c['timestamp'] for c in chunks) == [100.0, 160.0]  # still only the copy's own manifest


def test_unknown_file_id_still_refused(monkeypatch, stores):
    monkeypatch.setenv('OMI_V3_SPEAKER_AUDIO_ALIASES', 'true')
    conversations, _, _ = stores
    conversations[REC]['audio_files'] = [{'id': 'f3', 'legacy_ids': ['f2'], 'chunk_timestamps': [100.0]}]
    assert audio_chunks.AudioChunkReadSession(UID, CONV).chunks == []


def test_unclaimed_recording_is_refused(monkeypatch, stores):
    monkeypatch.setenv('OMI_V3_SPEAKER_AUDIO_ALIASES', 'true')
    conversations, _, _ = stores
    conversations[REC]['claims'] = [{'conversation_id': 'someone-else'}]
    assert audio_chunks.AudioChunkReadSession(UID, CONV).chunks == []


def test_non_v3_and_own_chunks_unchanged(monkeypatch, stores):
    monkeypatch.setenv('OMI_V3_SPEAKER_AUDIO_ALIASES', 'true')
    conversations, listings, _ = stores
    conversations[CONV]['v3_derived'] = False
    listings[CONV] = [_chunk(5.0, owner=CONV)]
    assert [c['timestamp'] for c in audio_chunks.AudioChunkReadSession(UID, CONV).chunks] == [5.0]


def test_enabled_values(monkeypatch):
    for value, expected in (('true', True), ('1', True), ('off', False), ('', False)):
        monkeypatch.setenv('OMI_V3_SPEAKER_AUDIO_ALIASES', value)
        assert v3_alias_audio_chunks.enabled() is expected
