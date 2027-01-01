"""a late synced line that starts inside a finished v3 conversation and runs past its end must end up in
exactly one derived conversation, and no conversation may hold a line outside its own [started_at, finished_at].

Regression case: after a phone backfill re-send, 18 segment ids sat in 2-3 derived rows,
and row 2cf7fef8 held lines up to 20:57:04 while its finished_at was 20:55:49. Read from code (selfhost 417fae03d3):
service._match time-matches a fresh window onto any overlapping existing row; planner.build freezes a finished row's
bounds but appends every window line; preserve_finished_windows later finds no owner for a line outside the row's span,
so the line goes to a fresh window and a new row.

Runs the real service.reconcile pass after pass on the strict Firestore fixture (harness copied from upstream's
tests/unit/test_conversations_v3_live_passes.py). Copy into <omi checkout>/backend/tests/unit/ and run with pytest.
Optional patches use raising=False so the same file runs on selfhost and on upstream main.
"""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import pytest

from database import conversations_v3 as store
from utils.conversations.v3 import service
from tests.unit.test_conversations_v3_claim_growth import strict, owners_import, path, UID  # noqa: F401

T0 = datetime(2026, 11, 18, 10, 0, tzinfo=timezone.utc)


def seg(sid, start, end):
    # Distinct words per line: outline.stretches drops near-identical text from another recording at an
    # overlapping time as duplicate capture, so shared filler text would hide lines from the test.
    import hashlib
    words = [hashlib.sha256(f'{sid}:{i}'.encode()).hexdigest()[:7] for i in range(30)]
    return {'id': sid, 'text': ' '.join(words), 'start': float(start), 'end': float(end), 'is_user': True}


def put_recording(strict, segments, landed, cid='r', start=T0):
    current = strict.rows.get(path(cid), {})
    strict.rows[path(cid)] = {
        **current,
        'id': cid,
        'recording': True,
        'source': 'omi',
        'status': 'completed',
        'started_at': start,
        'finished_at': start + timedelta(seconds=max(s['end'] for s in segments)),
        'data_protection_level': 'standard',
        'transcript_segments': sorted(segments, key=lambda s: s['start']),
        'claims': current.get('claims', []),
        'v3_pending': True,
        'v3_pending_since': current.get('v3_pending_since') or landed,
        'v3_speech_landed_at': landed,
    }


async def reconcile_at(strict, monkeypatch, now):
    for row in strict.rows.values():
        row['_test_revision'] = 1

    def load(uid, **kwargs):
        recordings = {
            p[3]: {**deepcopy(r), '_v3_revision': 1}
            for p, r in strict.rows.items()
            if len(p) == 4 and p[2] == 'conversations' and r.get('recording')
        }
        existing = {
            p[3]: {**deepcopy(r), '_v3_revision': 1}
            for p, r in strict.rows.items()
            if len(p) == 4 and p[2] == 'conversations' and r.get('v3_derived')
        }
        return recordings, existing, []

    async def blocking(pool, fn, *args, **kwargs):
        if fn is store.load:
            return load(*args, **kwargs)
        if fn is getattr(store, 'adoptable', None):
            return {}
        return fn(*args, **kwargs)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    def outline(uid, messages):
        return json.dumps(
            {'conversations': [{'first_line': 1, 'kind': 'conversation', 'title': 'Talk', 'line': '', 'people': [], 'sections': []}]}
        )

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(service, 'datetime', Clock)
    monkeypatch.setattr(store, 'datetime', Clock)
    monkeypatch.setattr(service, 'run_blocking', blocking)
    monkeypatch.setattr(service, 'drain_processing', nothing)
    monkeypatch.setattr(service, 'has_pending', lambda *a, **k: False)
    monkeypatch.setattr(service, 'enqueue', lambda *a, **k: None, raising=False)
    monkeypatch.setattr(service.models, 'outline', outline)
    monkeypatch.setattr(service.visibility, 'hydrate_recognition', lambda uid, recordings, windows: None)
    if hasattr(service, 'context'):
        monkeypatch.setattr(service.context, 'outline_sources', lambda *a: ({}, [], []), raising=False)
    return await service.reconcile(UID)


def derived(strict):
    return sorted(
        (r for p, r in strict.rows.items() if len(p) == 4 and r.get('v3_derived') and not r.get('deleted')),
        key=lambda r: r['started_at'],
    )


def dump_all(strict):
    return [(p[3][:8], r.get('status'), 'deleted' if r.get('deleted') else '', 'discarded' if r.get('discarded') else '',
             sorted(x['id'] for x in r.get('transcript_segments') or []),
             sorted((c['conversation_id'][:8], c['start'].isoformat()[11:19], c['end'].isoformat()[11:19]) for c in r.get('claims') or []) if r.get('recording') else '')
            for p, r in strict.rows.items() if len(p) == 4]


def check(rows):
    owners, outside = {}, []
    for row in rows:
        span = (row['finished_at'] - row['started_at']).total_seconds()
        for s in row.get('transcript_segments') or []:
            owners.setdefault(s['id'], []).append(row['id'][:8])
            if s['end'] > span + 0.001 or s['start'] < -0.001:
                outside.append((row['id'][:8], s['id'], s['start'], s['end'], round(span, 1)))
    shared = {k: v for k, v in owners.items() if len(v) > 1}
    return shared, outside


@pytest.mark.asyncio
async def test_late_line_crossing_a_finished_end_gets_one_owner(strict, monkeypatch):
    monkeypatch.setenv('CONVERSATIONS_V3_SILENCE_GAP_SECONDS', '120')
    monkeypatch.setenv('CONVERSATIONS_V3_LOCK_SECONDS', '120')
    first = [seg(f'a{i}', i * 30, i * 30 + 28) for i in range(10)]  # 0-298 s
    put_recording(strict, first, landed=T0 + timedelta(seconds=300))
    log = []
    assert await reconcile_at(strict, monkeypatch, T0 + timedelta(hours=1)) == 'committed'
    log.append(('pass1', [(r['id'][:8], r['status'], len(r['transcript_segments'])) for r in derived(strict)]))
    # Late sync upload: one line from inside A's span to past its end, then more speech right after.
    late = [seg('late', 280, 330)] + [seg(f'b{i}', 335 + i * 30, 335 + i * 30 + 28) for i in range(4)]
    put_recording(strict, first + late, landed=T0 + timedelta(hours=1, minutes=5))
    failures = []
    for n, now in enumerate((T0 + timedelta(hours=2), T0 + timedelta(hours=3), T0 + timedelta(hours=4)), start=2):
        put_recording(strict, first + late, landed=now - timedelta(minutes=1))
        assert await reconcile_at(strict, monkeypatch, now) == 'committed'
        rows = derived(strict)
        shared, outside = check(rows)
        log.append((f'pass{n}', [(r['id'][:8], r['status'], len(r['transcript_segments'])) for r in rows], shared, outside))
        if shared or outside:
            failures.append((n, shared, outside))
    for entry in log:
        print(entry)
    assert not failures, failures


@pytest.mark.asyncio
@pytest.mark.parametrize('late_start', [250, 280])
async def test_late_lines_from_a_second_recording_get_one_owner(strict, monkeypatch, late_start):
    # The gap's speech arrives later as its own sync recording r2 whose first line starts inside A and ends past it.
    monkeypatch.setenv('CONVERSATIONS_V3_SILENCE_GAP_SECONDS', '120')
    monkeypatch.setenv('CONVERSATIONS_V3_LOCK_SECONDS', '120')
    first = [seg(f'a{i}', i * 30, i * 30 + 28) for i in range(10)]  # r1: 0-298 s
    put_recording(strict, first, landed=T0 + timedelta(seconds=300))
    assert await reconcile_at(strict, monkeypatch, T0 + timedelta(hours=1)) == 'committed'
    r2_start = T0 + timedelta(seconds=late_start)
    late = [seg('late', 0, 50)] + [seg(f'b{i}', 55 + i * 30, 55 + i * 30 + 28) for i in range(4)]
    log, failures = [], []
    for n, now in enumerate((T0 + timedelta(hours=2), T0 + timedelta(hours=3), T0 + timedelta(hours=4)), start=2):
        put_recording(strict, late, landed=now - timedelta(minutes=1), cid='r2', start=r2_start)
        put_recording(strict, first, landed=now - timedelta(minutes=1))
        assert await reconcile_at(strict, monkeypatch, now) == 'committed'
        rows = derived(strict)
        shared, outside = check(rows)
        log.append((f'pass{n}', [(r['id'][:8], r['status'], len(r['transcript_segments'])) for r in rows], shared, outside))
        if shared or outside:
            failures.append((n, shared, outside))
    for entry in dump_all(strict):
        print('ROW', entry)
    for entry in log:
        print(entry)
    assert not failures, failures


@pytest.mark.asyncio
@pytest.mark.parametrize('jitter', [0.0, 1e-6, 5e-4])  # observed float jitter: <= 0.2 us
async def test_sync_recording_merged_into_another_keeps_one_owner(strict, monkeypatch, jitter):
    # Regression: a sync recording deleted and merged into another recording after its lines were built.
    # Here r2's lines get their own row first; then r2 is merged into r: r2 deleted, its segments (same ids)
    # appended to r on r's clock (optionally with float jitter from the re-basing), and the builder runs again.
    monkeypatch.setenv('CONVERSATIONS_V3_SILENCE_GAP_SECONDS', '120')
    monkeypatch.setenv('CONVERSATIONS_V3_LOCK_SECONDS', '120')
    first = [seg(f'a{i}', i * 30, i * 30 + 28) for i in range(10)]  # r: 0-298 s
    put_recording(strict, first, landed=T0 + timedelta(seconds=300))
    assert await reconcile_at(strict, monkeypatch, T0 + timedelta(hours=1)) == 'committed'
    offset = 400.0
    second = [seg(f'b{i}', i * 30, i * 30 + 28) for i in range(6)]  # r2 starts at +400 s
    put_recording(strict, second, landed=T0 + timedelta(hours=1, minutes=1), cid='r2', start=T0 + timedelta(seconds=offset))
    assert await reconcile_at(strict, monkeypatch, T0 + timedelta(hours=2)) == 'committed'
    before = [(r['id'][:8], sorted(s['id'] for s in r['transcript_segments'])) for r in derived(strict)]
    # Merge r2 into r.
    moved = [{**s, 'start': s['start'] + offset + jitter, 'end': s['end'] + offset + jitter} for s in second]
    strict.rows[path('r2')].update(deleted=True, discarded=True, sync_merged_into='r', v3_pending=False)
    log, failures = [('before merge', before)], []
    for n, now in enumerate((T0 + timedelta(hours=3), T0 + timedelta(hours=4)), start=3):
        put_recording(strict, first + moved, landed=now - timedelta(minutes=1))
        assert await reconcile_at(strict, monkeypatch, now) == 'committed'
        rows = derived(strict)
        shared, outside = check(rows)
        log.append((f'pass{n}', [(r['id'][:8], r['status'], len(r['transcript_segments'])) for r in rows], shared, outside))
        if shared or outside:
            failures.append((n, shared, outside))
    for entry in log:
        print(entry)
    assert not failures, failures
