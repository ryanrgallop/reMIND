"""selfhost: AUDIO_TIMELINE_INTERIOR_START_SNAP_SECONDS.

A live line whose provider start lies a few hundred ms before an interior VAD cut (Parakeet's early first word) keeps
its capture clock by starting at the cut, instead of being refused ``discontinuous_interval``. Off by default.
"""

import pytest

from utils.audio_timeline import CaptureTimeline, ProviderEpochTranslator, SendMap

RATE = 16000


def _pcm(samples: int) -> bytes:
    return b'\x00\x00' * samples


def _translator(project_times: bool = False) -> ProviderEpochTranslator:
    # 12 s captured at real time; sends: capture [0, 5) s as provider [0, 5), then (VAD cut of 2 s) capture [7, 12) s
    # as provider [5, 10).
    timeline = CaptureTimeline(sample_rate=RATE)
    for i in range(120):
        timeline.accept(_pcm(RATE // 10), arrival_wall=1000.0 + i * 0.1, arrival_monotonic=10.0 + i * 0.1)
    translator = ProviderEpochTranslator(timeline, RATE, project_times=project_times)
    translator.note_accepted(0, 5 * RATE)
    translator.note_accepted(7 * RATE, 5 * RATE)
    return translator


def test_send_map_snap_only_for_short_leading_sliver():
    sm = SendMap(RATE)
    sm.add_accepted(0, 0, 5 * RATE)
    sm.add_accepted(5 * RATE, 7 * RATE, 5 * RATE)
    tol = int(0.4 * RATE)
    assert sm.interior_start_snap(int(4.8 * RATE), int(8 * RATE), tol) == 5 * RATE
    assert sm.interior_start_snap(int(4.5 * RATE), int(8 * RATE), tol) is None  # sliver longer than the limit
    assert sm.interior_start_snap(int(4.8 * RATE), int(4.9 * RATE), tol) is None  # ends before the cut
    assert sm.interior_start_snap(int(4.8 * RATE), int(5.2 * RATE), tol) is None  # half the line before the cut
    assert sm.interior_start_snap(int(4.8 * RATE), int(8 * RATE), 0) is None  # off
    assert sm.interior_start_snap(int(6 * RATE), int(8 * RATE), tol) is None  # inside the last span


def test_send_map_no_snap_across_contiguous_spans():
    sm = SendMap(RATE)
    sm.add_accepted(0, 0, 5 * RATE)
    sm._spans.append([5 * RATE, 5 * RATE, 5 * RATE])  # contiguous on both axes, kept as two spans
    assert sm.interior_start_snap(int(4.8 * RATE), int(8 * RATE), int(0.4 * RATE)) is None


def test_translate_default_off_keeps_upstream_refusal(monkeypatch):
    monkeypatch.delenv('AUDIO_TIMELINE_INTERIOR_START_SNAP_SECONDS', raising=False)
    out = _translator().translate([{'start': 4.86, 'end': 8.0, 'text': 'I live in Portland'}])
    assert '_capture_start_sample' not in out[0]
    assert out[0]['start'] == 4.86


@pytest.mark.parametrize('value', ['0.4', '1'])
def test_translate_snaps_start_to_the_cut(monkeypatch, value):
    monkeypatch.setenv('AUDIO_TIMELINE_INTERIOR_START_SNAP_SECONDS', value)
    out = _translator().translate([{'start': 4.86, 'end': 8.0, 'text': 'I live in Portland'}])
    assert out[0]['_capture_start_sample'] == 7 * RATE
    assert out[0]['_capture_end_sample'] == 10 * RATE
    # Text start moves to the cut (1 us past it, so the gate remap's float checkpoint takes the later piece);
    # text and capture windows keep the same duration.
    assert out[0]['start'] == pytest.approx(5.0 + 1e-6)
    assert (out[0]['_capture_end_sample'] - out[0]['_capture_start_sample']) / RATE == pytest.approx(
        out[0]['end'] - out[0]['start'], abs=1e-5
    )


def test_translate_long_sliver_still_refused(monkeypatch):
    monkeypatch.setenv('AUDIO_TIMELINE_INTERIOR_START_SNAP_SECONDS', '0.4')
    out = _translator().translate([{'start': 4.0, 'end': 8.0, 'text': 'really spans the cut'}])
    assert '_capture_start_sample' not in out[0]
    assert out[0]['start'] == 4.0


def test_invalid_values_are_off(monkeypatch):
    from config.audio_timeline import interior_start_snap_seconds

    for value in ('', 'x', '-1', '5'):
        monkeypatch.setenv('AUDIO_TIMELINE_INTERIOR_START_SNAP_SECONDS', value)
        assert interior_start_snap_seconds() == 0.0
