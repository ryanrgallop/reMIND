"""selfhost: LIVE_TEXT_CAPTURE_CLOCK puts clock-only live text past a capture hiatus.

Pendant 19 Nov: no Bluetooth frames for ~10 s mid-stream. Provider time counts audio sent, so text after the gap sat
10 s early, abutted the line before it, and cross-speaker sentence repair (< 3 s apart) merged the two
("...maybe five Draft the offer tonight..."). Mac replay with the flag: merge gone, text at its capture time.
"""

from routers.listen.stt_callbacks import attach_legacy_capture_window
from utils.audio_timeline import CaptureTimeline

RATE = 16000
FRAME = b'\x01\x00' * 320  # 20 ms


def timeline_with_gap(before_seconds=20.0, gap_seconds=10.0, after_seconds=10.0):
    timeline = CaptureTimeline(sample_rate=RATE)
    wall = 1000.0
    for _ in range(int(before_seconds * 50)):
        wall += 0.02
        timeline.accept(FRAME, wall, wall)
    wall += gap_seconds
    for _ in range(int(after_seconds * 50)):
        wall += 0.02
        timeline.accept(FRAME, wall, wall)
    return timeline


def segment(start, end):
    return {'start': start, 'end': end, 'text': 'x',
            '_capture_start_sample': int(start * RATE), '_capture_end_sample': int(end * RATE)}


def test_text_after_a_gap_moves_by_the_gap(monkeypatch):
    monkeypatch.setenv('LIVE_TEXT_CAPTURE_CLOCK', 'true')
    timeline = timeline_with_gap()
    before, after = segment(15.0, 19.0), segment(21.0, 24.0)
    attach_legacy_capture_window(before, timeline)
    attach_legacy_capture_window(after, timeline)
    assert (before['start'], before['end']) == (15.0, 19.0)
    assert round(after['start'], 2) == 31.0 and round(after['end'], 2) == 34.0
    assert '_capture_abs_start' in after  # speaker-ID window unchanged in kind


def test_flag_off_keeps_provider_time(monkeypatch):
    monkeypatch.delenv('LIVE_TEXT_CAPTURE_CLOCK', raising=False)
    after = segment(21.0, 24.0)
    attach_legacy_capture_window(after, timeline_with_gap())
    assert (after['start'], after['end']) == (21.0, 24.0)


def test_no_gap_no_change(monkeypatch):
    monkeypatch.setenv('LIVE_TEXT_CAPTURE_CLOCK', 'true')
    seg = segment(21.0, 24.0)
    attach_legacy_capture_window(seg, timeline_with_gap(gap_seconds=0.0))
    assert (seg['start'], seg['end']) == (21.0, 24.0)


def test_line_starting_in_pre_roll_starts_at_the_hiatus(monkeypatch):
    # Pause replay 19 Nov (scan/biz77/pause_replay.py): the first line after a 30 s pause started 0.2 s before the
    # hiatus anchor (pre-roll captured before the pause), so only its end moved and it merged into the line before.
    monkeypatch.setenv('LIVE_TEXT_CAPTURE_CLOCK', 'true')
    timeline = timeline_with_gap(gap_seconds=30.0)
    seg = segment(19.8, 23.0)
    attach_legacy_capture_window(seg, timeline)
    assert round(seg['start'], 2) == 50.0 and round(seg['end'], 2) == 53.0


def test_line_with_real_speech_before_a_gap_keeps_its_start(monkeypatch):
    # More than the pre-roll tolerance before the hiatus is speech captured before it: the start stays.
    monkeypatch.setenv('LIVE_TEXT_CAPTURE_CLOCK', 'true')
    timeline = timeline_with_gap()
    seg = segment(18.0, 23.0)
    attach_legacy_capture_window(seg, timeline)
    assert round(seg['start'], 2) == 18.0 and round(seg['end'], 2) == 33.0
