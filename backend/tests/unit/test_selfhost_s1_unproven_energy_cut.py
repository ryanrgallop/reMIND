"""selfhost: an S1-mapped safety WAL keeps the energy cut unless the live row proved source positions.

The live envelope is `unknown` when the STT lane reports no words or the committed runs overflow S1's 4 KB envelope.
S1 frame coverage then subtracts nothing, so skipping the energy cut (`s1_mapped`) re-transcribed the whole WAL beside
the live transcript (pendant run 18 Nov, conversation b0a3a3fb).
"""

import asyncio

import pytest

from utils.sync import safety_wal_coverage as coverage
from tests.unit.test_safety_wal_dual_write import pcm_envelope, wav_file

POSITIONED = {'version': 1, 'capability': 'source_position', 'origin': 'live', 'coverage': 'mapped', 'runs': []}
UNKNOWN = {'version': 1, 'capability': 'unknown', 'coverage': 'unknown', 'origin': 'live', 'reason': 'missing_source_position'}
SYNC_WRITTEN = {'version': 1, 'capability': 'source_position', 'origin': 'sync_vad', 'coverage': 'incomplete'}


def _run(tmp_path, monkeypatch, evidence):
    from database import conversations

    monkeypatch.setenv('SYNC_SAFETY_WAL_DEDUPE_ENABLED', 'true')
    path = wav_file(tmp_path, pcm_envelope(7, 40))
    row = dict(id='live', source='omi', client_device_id='pendant', is_locked=False)
    if evidence is not None:
        row['capture_evidence'] = evidence
    monkeypatch.setattr(conversations, 'get_conversation', lambda *args: row)
    cuts = []

    def cut(uid, candidate, source, snapshot):
        cuts.append(source)
        return coverage._materialize(source, [(19, 31)], 35), 'energy_match', 28, 28 * 32000

    monkeypatch.setattr(coverage, 'cut_live_coverage', cut)
    monkeypatch.setattr(coverage, 'load_live_coverage', lambda *args: coverage.LiveCoverage())

    async def worker(pool, fn, *args):
        return fn(*args)

    outputs, _ = asyncio.run(
        coverage.apply_safety_wal_coverage(
            'synthetic',
            [path],
            'live',
            run_blocking=worker,
            db_executor=None,
            storage_executor=None,
            job_ref='synthetic',
            protected_paths={path},
            capture_partition=row,
        )
    )
    return path, outputs, cuts


def test_positioned_live_evidence_keeps_s1_protection(tmp_path, monkeypatch):
    path, outputs, cuts = _run(tmp_path, monkeypatch, POSITIONED)
    assert outputs == [path] and cuts == []


@pytest.mark.parametrize('evidence', [UNKNOWN, SYNC_WRITTEN, None])
def test_unproven_live_evidence_falls_back_to_energy_cut(tmp_path, monkeypatch, evidence):
    path, outputs, cuts = _run(tmp_path, monkeypatch, evidence)
    assert cuts == [path] and path not in outputs
