"""selfhost: re-planning a finished v3 copy while its recording grows keeps one audio alias.

Synthetic data only; no model calls.
"""

import os

os.environ.setdefault('ENCRYPTION_SECRET', '0' * 32)

from datetime import datetime, timedelta, timezone  # noqa: E402

from utils.conversations.v3 import outline, planner, superseded_aliases  # noqa: E402

NOW = datetime(2026, 11, 16, 12, tzinfo=timezone.utc)
T0 = NOW.timestamp()


def _file(fid, chunks, legacy=()):
    stamps = [T0 + 60 * i for i in range(chunks)]
    return {'id': fid, 'chunk_timestamps': stamps, 'duration': 60.0 * chunks, 'legacy_ids': list(legacy)}


def _row(audio_file):
    return {
        'id': 'r',
        'started_at': NOW,
        'source': 'omi',
        'recording': True,
        'audio_files': [audio_file],
        'transcript_segments': [{'text': 'hello world again', 'start': 0, 'end': 50, 'is_user': True}],
    }


def _plan(row, existing=None):
    groups = outline.stretches([row], NOW + timedelta(hours=1))
    entry = {'first_line': 1, 'title': 'A subject', 'line': 'You talked.', 'kind': 'conversation', 'emoji': '🛠',
             'people': [], 'sections': [{'title': 'Talk'}]}
    [window] = planner.windows(groups, [[entry]])
    return planner.build('synthetic', window, {'r': row}, existing)


def test_replans_while_the_recording_grows_keep_one_alias():
    built = _plan(_row(_file('f1', 1)))
    assert [af['recording_file_id'] for af in built['audio_files']] == ['f1']
    legacy = ['f1']
    for version in range(2, 6):
        existing = {**built, 'status': 'completed'}
        fid = f'f{version}'
        built = _plan(_row(_file(fid, version, legacy)), existing)
        legacy = legacy + [fid]
        assert [af['recording_file_id'] for af in built['audio_files']] == [fid]


def test_alias_of_an_unrelated_or_unknown_file_is_kept():
    recordings = {'r': {'audio_files': [_file('f2', 2, ['f1'])]}}
    other = {'id': 'x', 'recording_id': 'q', 'recording_file_id': 'g1'}
    stale = {'id': 'y', 'recording_id': 'r', 'recording_file_id': 'f1'}
    out = superseded_aliases.current([other, stale], recordings)
    assert out[0] == other
    assert out[1]['recording_file_id'] == 'f2' and out[1]['recording_id'] == 'r'


def test_legacy_id_that_is_still_a_live_file_is_not_remapped():
    recordings = {'r': {'audio_files': [_file('f2', 2, ['f1']), _file('f1', 1)]}}
    alias = {'id': 'y', 'recording_id': 'r', 'recording_file_id': 'f1'}
    assert superseded_aliases.current([alias], recordings) == [alias]
