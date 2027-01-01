"""selfhost: SYNC_SAFETY_WAL_EDGE_TILES lets the energy cut prove a safety WAL's edges.

Pendant run 19 Nov (recording 65bd4b59): a ~10 s Bluetooth gap split the phone's WAL into pieces whose ends never fill a
whole six-second grid tile, and live began 2 s into the first piece. Upstream's grid could only test the middle tiles,
then eroded a further second at every edge, so ~15 s that live had already stored were re-transcribed beside it and 9
fragments repeated. The flag adds tiles ending at the WAL's last bin and starting/ending at each stored live piece
(each still needs its own full envelope match), does not erode an edge that is the file's own, and places an inner edge
at the quietest bin of its margin. Every sample here is synthetic.
"""

import wave

import numpy as np
import pytest

from utils.sync import safety_wal_coverage as coverage
from tests.unit.test_safety_wal_dual_write import T, storage, wav_file  # noqa: F401  (storage is a fixture)


def amplitudes(seed, bins):
    return np.random.default_rng(seed).integers(100, 14000, bins).astype('<i2')


def pcm(amps):
    return np.repeat(amps, coverage.HOP).tobytes()


def live_chunks(monkeypatch, storage, pieces):
    chunks = [dict(timestamp=start, path=str(i), size=100) for i, (start, _) in enumerate(pieces)]
    payloads = {str(i): payload for i, (_, payload) in enumerate(pieces)}
    monkeypatch.setattr(storage, 'list_audio_chunks', lambda *args, **kwargs: chunks)
    monkeypatch.setattr(storage, 'download_and_decode_chunk_blob', lambda bucket, path, *a, **k: payloads[path])


def kept(outputs):
    result = []
    for path in outputs:
        with wave.open(path, 'rb') as source:
            result.append((round(coverage.get_timestamp_from_path(path) - T, 2), source.getnframes() / coverage.RATE))
    return result


@pytest.mark.parametrize('edges', [False, True])
def test_live_starting_inside_the_wal(tmp_path, storage, monkeypatch, edges):
    # WAL piece before the Bluetooth gap: 23 s; live missed its first 2 s.
    amps = amplitudes(77, 230)
    amps[22:30] = np.array([900, 700, 400, 120, 300, 800, 1200, 1500], dtype='<i2')  # a pause just after live began
    path = wav_file(tmp_path, pcm(amps))
    live_chunks(monkeypatch, storage, [(T + 2, pcm(amps[20:]))])
    if edges:
        monkeypatch.setenv('SYNC_SAFETY_WAL_EDGE_TILES', 'true')
    outputs, reason, skipped, _ = coverage.cut_live_coverage('synthetic', {'id': 'live'}, path)
    assert reason == 'energy_match'
    if not edges:
        # Upstream: grid tiles 6-12 and 12-18 only, eroded by 1 s: the last 6 s (stored live) come back.
        assert kept(outputs) == [(0, 7.0), (17.0, 6.0)]
        assert skipped == pytest.approx(10)
    else:
        # Proven from where live began to the file's end; the cut sits in the pause (bin 25), not 1 s in.
        assert kept(outputs) == [(0, 2.55)]
        assert skipped == pytest.approx(23 - 2.55)


@pytest.mark.parametrize('edges', [False, True])
def test_wal_piece_live_fully_stored(tmp_path, storage, monkeypatch, edges):
    # WAL piece after the gap: 10.3 s, all of it stored live (live continued afterwards).
    amps = amplitudes(78, 353)
    path = wav_file(tmp_path, pcm(amps[:103]), timestamp=T)
    live_chunks(monkeypatch, storage, [(T, pcm(amps))])
    if edges:
        monkeypatch.setenv('SYNC_SAFETY_WAL_EDGE_TILES', 'true')
    outputs, reason, skipped, _ = coverage.cut_live_coverage('synthetic', {'id': 'live'}, path)
    assert reason == 'energy_match'
    if not edges:
        assert kept(outputs) == [(0, 1.0), (5.0, pytest.approx(5.3))]
    else:
        # Never suppress all of a WAL: its last 100 ms stays (too short for any transcript).
        assert kept(outputs) == [(pytest.approx(10.2), pytest.approx(0.1))]
        assert skipped == pytest.approx(10.2)


def test_dropout_inside_an_edge_tile_is_never_cut(tmp_path, storage, monkeypatch):
    # Live lost 0.3 s near the WAL's end: the end-aligned tile must fail, so that audio is kept.
    amps = amplitudes(79, 103)
    live = amps.copy()
    live[95:98] = 5
    path = wav_file(tmp_path, pcm(amps))
    live_chunks(monkeypatch, storage, [(T, pcm(np.concatenate([live, amplitudes(80, 250)])))])
    monkeypatch.setenv('SYNC_SAFETY_WAL_EDGE_TILES', 'true')
    outputs, reason, _, _ = coverage.cut_live_coverage('synthetic', {'id': 'live'}, path)
    assert reason == 'energy_match'
    first, length = kept(outputs)[-1]
    assert first <= 9.5 and first + length == pytest.approx(10.3)


def test_flag_off_is_upstream():
    snapshot = coverage.LiveCoverage(probes=[(T + 2.3, np.ones(300))])
    assert coverage.tile_starts(230, T, 0.0, snapshot, edges=False) == [0, 60, 120]
    assert coverage.tile_starts(230, T, 0.0, snapshot, edges=True) == [0, 23, 60, 120, 170]
    assert coverage.uncovered_intervals(T, 40, [(T + 6, T + 18)], 0) == [(0, 7), (17, 40)]
    # File-own edges are not eroded; an inner edge with no envelope still moves a full margin.
    assert coverage.uncovered_intervals(T, 23, [(T + 6, T + 23)], 0, 23.0) == [(0, 7)]
    assert coverage.uncovered_intervals(T, 23, [(T, T + 17)], 0, 23.0) == [(16, 23)]


def test_s1_untrimmed_files_go_to_the_energy_cut(monkeypatch):
    # S1 trimmed a.wav into a1.wav; b.wav came back untouched because live evidence proved none of its frames.
    maps = {'/w/a1.wav': {}, '/w/b.wav': {}}
    assert coverage.s1_protected_paths(maps, {'/w/a.wav', '/w/b.wav'}) == {'/w/a1.wav', '/w/b.wav'}
    monkeypatch.setenv('SYNC_SAFETY_WAL_CUT_S1_UNTRIMMED', 'true')
    assert coverage.s1_protected_paths(maps, {'/w/a.wav', '/w/b.wav'}) == {'/w/a1.wav'}


def test_back_to_back_short_files_are_tiled_as_one_stretch(tmp_path, storage, monkeypatch):
    # The app's WAL files of one upload: 3.2 s + 4.8 s back to back, then a 10 s hole (Bluetooth gap), then 5 s.
    amps = amplitudes(81, 400)
    files = {0.0: amps[0:32], 3.2: amps[32:80], 18.0: amps[180:230]}
    paths = {}
    for offset, part in files.items():
        directory = tmp_path / str(offset)
        directory.mkdir()
        paths[offset] = wav_file(directory, pcm(part), timestamp=T + offset)
    live_chunks(monkeypatch, storage, [(T, pcm(amps[0:80])), (T + 18.0, pcm(amps[180:400]))])
    monkeypatch.setenv('SYNC_SAFETY_WAL_EDGE_TILES', 'true')
    bounds = {path: (T + offset, len(files[offset]) / 10) for offset, path in paths.items()}
    stretches = coverage.wal_stretches(bounds)
    assert set(stretches) == {paths[0.0], paths[3.2]}  # the file after the hole stays alone
    assert stretches[paths[0.0]][3] == (32,)  # the bin where the second file begins
    snapshot = coverage.load_live_coverage('synthetic', {'id': 'live'}, T, T + 23)
    results = {
        offset: coverage.cut_live_coverage('synthetic', {'id': 'live'}, path, snapshot, stretches.get(path))
        for offset, path in paths.items()
    }
    # Alone, neither 3.2 s nor 4.8 s holds a tile; as one 8 s stretch both are proven. Each keeps only its last 100 ms
    # (never suppress a whole WAL).
    assert results[0.0][1] == 'energy_match' and kept(results[0.0][0]) == [(pytest.approx(3.1), pytest.approx(0.1))]
    assert results[3.2][1] == 'energy_match' and kept(results[3.2][0]) == [(pytest.approx(7.9), pytest.approx(0.1))]
    # 5 s alone after the hole: no tile fits, kept whole (unchanged behaviour).
    assert results[18.0][0] == [paths[18.0]]


def test_soft_bin_skips_only_the_per_bin_test():
    wal = amplitudes(82, 60).astype(float)
    live = wal.copy()
    live[30] *= 1.5  # a fresh decoder's first bin
    assert not coverage.interval_envelopes_match(wal, live)
    assert coverage.interval_envelopes_match(wal, live, soft=[30])
    live[30] = 5  # a live dropout is still refused, soft or not
    assert not coverage.interval_envelopes_match(wal, live, soft=[30])
