"""selfhost: an energy-cut safety WAL is already on the live clock, so the fleet dedupe needs no anchors.

Pendant replay 19 Nov (proof_wal_repeat.py --evidence --noise-dbfs -60): the energy cut skipped 28 s of the WAL and the
kept slices were renamed onto the live clock, but one sentence where live picked up stayed doubled. The fleet matcher
estimates its clock offset from two exact anchor lines and only one overlapped. The fixture below is that measured pair:
same text, starts 0.08 s apart, durations 4.24 s and 3.68 s, both speakers unidentified, different speaker scopes.
"""

from copy import deepcopy
from datetime import datetime, timezone

import pytest

from tests.unit.fixtures.strict_firestore_transaction import StrictFirestore
from utils.sync.assignment import assign_in_transaction
from utils.sync.merge_dedupe import dedupe_segments_for_merge

T0 = 1795078500.0
BOUNDARY = 'I did. The kitchen is great, but the roof looks like it needs work.'
MISSED = 'Did you get a chance to look at the listing on Maple Street?'
LATER = "The seller says it was replaced eight years ago, so I'm not too worried."


def _seg(start, end, text, speaker_id, scope):
    return dict(start=start, end=end, text=text, speaker_id=speaker_id, speaker_id_scope=scope, is_user=False)


def _live():
    return {
        'id': 'live',
        'started_at': datetime.fromtimestamp(T0, timezone.utc),
        'finished_at': datetime.fromtimestamp(T0 + 10, timezone.utc),
        'source': 'omi',
        'client_device_id': 'pendant',
        'discarded': False,
        'status': 'completed',
        'has_content': True,
        'capture_evidence': {'origin': 'live'},
        'data_protection_level': 'standard',
        'transcript_segments': [
            _seg(0.565, 4.805, BOUNDARY, 0, 'live:0'),
            _seg(5.665, 9.345, LATER, 1, 'live:0'),
        ],
    }


def _wal(aligned):
    # The WAL slices the cut kept: the sentence live missed, plus the boundary sentence again.
    row = {
        'id': 'wal',
        'started_at': datetime.fromtimestamp(T0 - 2.4, timezone.utc),
        'finished_at': datetime.fromtimestamp(T0 + 4.4, timezone.utc),
        'source': 'omi',
        'client_device_id': 'pendant',
        'discarded': False,
        'status': 'completed',
        'data_protection_level': 'standard',
        'transcript_segments': [
            _seg(0.0, 2.72, MISSED, 2, 'sync:x'),
            _seg(3.04, 6.72, BOUNDARY, 3, 'sync:x'),
        ],
    }
    if aligned:
        row['_sync_safety_wal_clock_aligned'] = True
    return row


@pytest.fixture(autouse=True)
def fleet_mode(monkeypatch):
    from database import conversations  # noqa: F401  (assignment imports need it loaded)

    monkeypatch.setenv('SYNC_SAFETY_WAL_DEDUPE_ENABLED', 'true')
    monkeypatch.setenv('SYNC_LINEAGE_LIVE_DEDUPE_ENABLED', 'off')
    monkeypatch.setenv('SYNC_LIVE_OVERLAP_ENABLED', 'true')


def _assign(incoming):
    store = StrictFirestore()
    store.rows[('users', 'u', 'conversations', 'live')] = deepcopy(_live())
    row, _created, survivors = assign_in_transaction(
        store.transaction(),
        store.collection('users').document('u'),
        incoming,
        target_id='live',
        decode=deepcopy,
        encode=deepcopy,
        invalidate=lambda payload: None,
    )
    return row, survivors


def test_unaligned_wal_keeps_boundary_pair_as_upstream_does():
    row, survivors = _assign(_wal(aligned=False))
    texts = [s['text'] for s in row['transcript_segments']]
    assert texts.count(BOUNDARY) == 2 and MISSED in texts


def test_clock_aligned_wal_drops_boundary_repeat_and_keeps_missed_sentence():
    row, survivors = _assign(_wal(aligned=True))
    texts = [s['text'] for s in row['transcript_segments']]
    assert texts.count(BOUNDARY) == 1 and texts.count(MISSED) == 1 and texts.count(LATER) == 1
    assert [s['text'] for s in survivors] == [MISSED]
    assert '_sync_safety_wal_clock_aligned' not in row


def _existing():
    return [dict(s, timestamp=T0 + s['start']) for s in _live()['transcript_segments']]


def _incoming(shift):
    return [dict(s, timestamp=T0 - 2.4 + s['start'] + shift) for s in _wal(False)['transcript_segments']]


def test_zero_offset_still_needs_time_text_and_duration_agreement():
    # Known clock, but the repeat sits 3 s off: tolerance is 2 s, so it is new speech and survives.
    kept = dedupe_segments_for_merge(T0, _existing(), _incoming(3.0), fuzzy_live_overlap=True, estimated_offset_seconds=0.0)
    assert [s['text'] for s in kept] == [MISSED, BOUNDARY]
    kept = dedupe_segments_for_merge(T0, _existing(), _incoming(0.0), fuzzy_live_overlap=True, estimated_offset_seconds=0.0)
    assert [s['text'] for s in kept] == [MISSED]


def test_identified_different_people_are_never_merged():
    incoming = _incoming(0.0)
    incoming[1]['person_id'] = 'someone'
    kept = dedupe_segments_for_merge(T0, _existing(), incoming, fuzzy_live_overlap=True, estimated_offset_seconds=0.0)
    assert [s['text'] for s in kept] == [MISSED, BOUNDARY]
