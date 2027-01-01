"""selfhost: SYNC_SAFETY_WAL_RAW_LIVE lets the safety-WAL cut probe committed raw live windows.

A live run is committed as a raw window first and projected into chunks/ ~60 s later (pendant 19 Nov: raw 16:59:20Z,
batch 17:00:22Z). Upstream lists chunks/ only (include_raw False), so a WAL checked inside that minute saw no live audio
for the stretch and was re-transcribed beside it.
"""

import numpy as np

from utils.sync import safety_wal_coverage as coverage
from tests.unit.test_safety_wal_dual_write import T, storage  # noqa: F401  (storage is a fixture)


def pcm(seed, bins):
    return np.repeat(np.random.default_rng(seed).integers(100, 14000, bins).astype('<i2'), coverage.HOP).tobytes()


def listing(monkeypatch, storage, projected, raw):
    calls = []

    def list_audio_chunks(*args, include_raw=False, **kwargs):
        calls.append(include_raw)
        return projected + (raw if include_raw else [])

    payloads = {c['path']: c.pop('pcm') for c in projected + raw}
    monkeypatch.setattr(storage, 'list_audio_chunks', list_audio_chunks)
    monkeypatch.setattr(storage, 'download_and_decode_chunk_blob', lambda bucket, path, *a, **k: payloads[path])
    return calls


def chunk(path, start, payload, batch):
    return {'timestamp': start, 'path': path, 'size': 100, 'is_batch': batch, 'pcm': payload,
            'span': {'start': start, 'samples': len(payload) // 2, 'sample_rate': 16000}}


def test_raw_window_not_yet_projected_is_probed(storage, monkeypatch):
    before, after = pcm(1, 184), pcm(2, 220)
    calls = listing(monkeypatch, storage,
                    [chunk('chunks/a.batch.enc', T, before, True)],
                    [chunk('raw-live/a.bin.enc', T, before, False), chunk('raw-live/b.bin.enc', T + 30, after, False)])
    monkeypatch.setenv('SYNC_SAFETY_WAL_RAW_LIVE', 'true')
    snapshot = coverage.load_live_coverage('synthetic', {'id': 'live'}, T, T + 60)
    assert calls == [True]
    # The stretch before the gap once (listed twice), the stretch after it from its raw window.
    assert sorted(start for start, _ in snapshot.probes) == [T, T + 30]


def test_flag_off_lists_projected_chunks_only(storage, monkeypatch):
    before, after = pcm(1, 184), pcm(2, 220)
    calls = listing(monkeypatch, storage,
                    [chunk('chunks/a.batch.enc', T, before, True)],
                    [chunk('raw-live/b.bin.enc', T + 30, after, False)])
    monkeypatch.delenv('SYNC_SAFETY_WAL_RAW_LIVE', raising=False)
    snapshot = coverage.load_live_coverage('synthetic', {'id': 'live'}, T, T + 60)
    assert calls == [False]
    assert [start for start, _ in snapshot.probes] == [T]


def test_raw_windows_of_one_pack_are_probed_as_their_own_slices(storage, monkeypatch):
    # Our stack, 19 Nov: both raw windows of a session point into one raw pack (raw_offset_samples 0 and 272000) and the
    # download returns the whole pack. Placed at each window's start, the same audio sat in both probes 28 s apart, no
    # tile was unique, and the pre-gap WAL found no clock (3 of 12 sentences doubled when the batch was not projected).
    before, after = pcm(1, 170), pcm(2, 305)
    pack = before + after
    raw = [chunk('raw-live/a.bin.enc', T, pack, False), chunk('raw-live/b.bin.enc', T + 28, pack, False)]
    raw[0] |= {'raw_offset_samples': 0, 'span': {'start': T, 'samples': len(before) // 2, 'sample_rate': 16000}}
    raw[1] |= {'raw_offset_samples': len(before) // 2,
               'span': {'start': T + 28, 'samples': len(after) // 2, 'sample_rate': 16000}}
    raw[1]['path'] = 'raw-live/b.bin.enc'
    listing(monkeypatch, storage, [], raw)
    monkeypatch.setenv('SYNC_SAFETY_WAL_RAW_LIVE', 'true')
    snapshot = coverage.load_live_coverage('synthetic', {'id': 'live'}, T, T + 60)
    probes = dict(snapshot.probes)
    assert sorted(probes) == [T, T + 28]
    assert len(probes[T]) == 170 and len(probes[T + 28]) == 305
    assert np.array_equal(probes[T], coverage.energy_envelope(before))
