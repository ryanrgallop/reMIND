"""selfhost: SYNC_SAFETY_WAL_TILE_CLOCK gives every six-second tile of the energy cut its own clock.

Pendant run 19 Nov 17:41Z: the app names a WAL piece `now - delay - frames/50`, so a piece holding frames from both
sides of a Bluetooth gap is stamped late by the gap and jumps inside (measured per-piece offsets +0.11, -6.27, +0.13 s).
One offset per job fitted nothing (`unreliable_clock`) and the whole WAL was re-transcribed beside live. Every sample
here is synthetic.
"""

import wave

import numpy as np
import pytest

from utils.sync import safety_wal_coverage as coverage
from tests.unit.test_safety_wal_dual_write import T, storage, wav_file  # noqa: F401  (storage is a fixture)
from tests.unit.test_selfhost_safety_wal_edge_tiles import amplitudes, live_chunks, pcm


def pieces(outputs):
    result = []
    for path in outputs:
        with wave.open(path, 'rb') as source:
            result.append((round(coverage.get_timestamp_from_path(path) - T, 2), source.getnframes() / coverage.RATE))
    return result


def gap_case(tmp_path, monkeypatch, storage):
    # 40 s of speech; the pendant sent nothing for 10 s after the first 20 s. Live missed the first 3 s, stored
    # 3-20 s at its true time and the rest at 30-50 s (wall clock). The WAL holds all 40 s of frames back to back and,
    # named like the app names it (end - frames/50), starts at T + 10: late by the gap.
    amps = amplitudes(91, 400)
    live_chunks(monkeypatch, storage, [(T + 3, pcm(amps[30:200])), (T + 30, pcm(amps[200:400]))])
    return wav_file(tmp_path, pcm(amps), timestamp=T + 10)


def test_one_job_clock_cannot_cut_a_wal_that_jumps(tmp_path, storage, monkeypatch):
    path = gap_case(tmp_path, monkeypatch, storage)
    monkeypatch.setenv('SYNC_SAFETY_WAL_EDGE_TILES', 'true')
    outputs, reason, skipped, _ = coverage.cut_live_coverage('synthetic', {'id': 'live'}, path)
    # Whatever the single offset, one side of the jump is never proven and comes back beside live.
    kept = sum(length for _, length in pieces(outputs)) if reason == 'energy_match' else 40.0
    assert kept >= 17


def test_tile_clock_cuts_both_sides_of_the_jump(tmp_path, storage, monkeypatch):
    path = gap_case(tmp_path, monkeypatch, storage)
    monkeypatch.setenv('SYNC_SAFETY_WAL_TILE_CLOCK', 'true')
    outputs, reason, skipped, _ = coverage.cut_live_coverage('synthetic', {'id': 'live'}, path)
    assert reason == 'energy_match'
    kept = pieces(outputs)
    # The opening live missed stays, renamed onto the true clock (T + 0, not the app's T + 10) ...
    assert kept[0][0] == pytest.approx(0.0)
    assert 3.0 <= kept[0][1] <= 4.0
    # ... and at most a short boundary where the frames jump; nothing else.
    assert len(kept) <= 2
    assert sum(length for _, length in kept) <= 3.0 + 1.0 + 2.0
    assert skipped >= 34


def test_tile_clock_refuses_an_ambiguous_envelope(tmp_path, storage, monkeypatch):
    # A pattern repeating every 3 s matches at many offsets: no tile has a unique clock, nothing is cut.
    amps = np.tile(amplitudes(92, 30), 10)
    live_chunks(monkeypatch, storage, [(T, pcm(amps))])
    path = wav_file(tmp_path, pcm(amps[:200]), timestamp=T)
    monkeypatch.setenv('SYNC_SAFETY_WAL_TILE_CLOCK', 'true')
    outputs, reason, skipped, _ = coverage.cut_live_coverage('synthetic', {'id': 'live'}, path)
    assert (outputs, reason, skipped) == ([path], 'no_coverage', 0.0)


def test_tile_clock_needs_every_bin_to_match(tmp_path, storage, monkeypatch):
    # Same shape, one bin per second off by 40%: correlation stays high but the bin-for-bin test refuses every tile.
    amps = amplitudes(93, 200)
    other = amps.astype(np.float32)
    other[::10] *= 1.4
    live_chunks(monkeypatch, storage, [(T, pcm(np.clip(other, 0, 32767).astype('<i2')))])
    path = wav_file(tmp_path, pcm(amps), timestamp=T)
    monkeypatch.setenv('SYNC_SAFETY_WAL_TILE_CLOCK', 'true')
    outputs, reason, _, _ = coverage.cut_live_coverage('synthetic', {'id': 'live'}, path)
    assert (outputs, reason) == ([path], 'no_coverage')


def test_short_tail_after_the_jump_is_proven_at_the_jobs_clock(tmp_path, storage, monkeypatch):
    # Replay 19 Nov (dlg-mixed, gap 22.6 s + 10.5 s, app-named 15 s pieces): the piece spanning the gap held only 3.5 s
    # after it, shorter than a full tile, so it was kept and named on the pre-gap clock: one sentence repeated.
    # Here: 23.5 s of speech; the pendant paused 10 s after 20 s. Piece 1 = frames 0-12 s (named T, true). Piece 2 =
    # 12-20 s and 30-33.5 s of wall clock, named T + 22 (end - frames/50). Live missed the first 3 s. (A part before
    # the jump shorter than a full tile has no provable clock of its own and stays kept.)
    amps = amplitudes(94, 235)
    live_chunks(monkeypatch, storage, [(T + 3, pcm(amps[30:200])), (T + 30, pcm(amps[200:235]))])
    first = wav_file(tmp_path / 'a' if (tmp_path / 'a').mkdir() is None else None, pcm(amps[:120]), timestamp=T)
    second = wav_file(tmp_path / 'b' if (tmp_path / 'b').mkdir() is None else None, pcm(amps[120:235]), timestamp=T + 22)
    monkeypatch.setenv('SYNC_SAFETY_WAL_TILE_CLOCK', 'true')
    snapshot = coverage.load_live_coverage('synthetic', {'id': 'live'}, T, T + 34)
    snapshot.job_files = {first: (T, 12.0), second: (T + 22, 11.5)}
    outputs, reason, _, _ = coverage.cut_live_coverage('synthetic', {'id': 'live'}, first, snapshot)
    assert reason == 'energy_match' and pieces(outputs)[0][0] == pytest.approx(0.0) and pieces(outputs)[0][1] < 4.0
    outputs, reason, skipped, _ = coverage.cut_live_coverage('synthetic', {'id': 'live'}, second, snapshot)
    assert reason == 'energy_match'
    # All but the last 100 ms is proven: the 8 s before the jump by full tiles on its own clock, the 3.5 s after it by
    # short tiles at the clock piece 1 proved.
    assert skipped == pytest.approx(11.4)
    assert pieces(outputs) == [(pytest.approx(33.4), pytest.approx(0.1))]


def test_short_piece_spanning_the_jump_continues_the_previous_piece(tmp_path, storage, monkeypatch):
    # Replay 19 Nov, 4 s pieces: the piece spanning the gap held 2.6 s before it and 1.4 s after, too short for any
    # full tile, so it was kept whole and "under. Then let's offer slightly" came back beside live. Here: piece 1 =
    # 0-16 s (named T), piece 2 = 16-18.6 s then (after 10 s with no frames) 28.6-30 s, named T + 26 (end - frames/50).
    amps = amplitudes(95, 300)
    live_chunks(monkeypatch, storage, [(T + 3, pcm(amps[30:186])), (T + 28.6, pcm(amps[186:300]))])
    first = wav_file(tmp_path / 'a' if (tmp_path / 'a').mkdir() is None else None, pcm(amps[:160]), timestamp=T)
    second = wav_file(tmp_path / 'b' if (tmp_path / 'b').mkdir() is None else None, pcm(amps[160:200]), timestamp=T + 26)
    monkeypatch.setenv('SYNC_SAFETY_WAL_TILE_CLOCK', 'true')
    snapshot = coverage.load_live_coverage('synthetic', {'id': 'live'}, T, T + 30)
    snapshot.job_files = {first: (T, 16.0), second: (T + 26, 4.0)}
    outputs, reason, skipped, _ = coverage.cut_live_coverage('synthetic', {'id': 'live'}, second, snapshot)
    assert reason == 'energy_match'
    # The 2.6 s before the jump is proven at the hand-off clock (it starts where piece 1 ended: T + 16); the 1.4 s
    # after the jump is shorter than a short tile and stays, with the usual 0.2-1.0 s margin at that inner edge.
    assert 1.6 <= skipped <= 2.4
    kept = pieces(outputs)
    assert len(kept) == 1 and kept[0][1] == pytest.approx(4.0 - skipped)
    # Without the hand-off candidate nothing in this piece has a clock.
    monkeypatch.setattr(coverage, 'handoff_clock', lambda *args: None)
    snapshot.clocks = None
    assert coverage.cut_live_coverage('synthetic', {'id': 'live'}, second, snapshot)[1] == 'no_coverage'
