"""selfhost: a live line may span a short interior VAD-gate cut (AUDIO_TIMELINE_INTERIOR_GAP_BRIDGE_SECONDS)."""

import pytest

from config.audio_timeline import interior_gap_bridge_seconds
from utils.audio_timeline import SendMap


def _gated_map() -> SendMap:
    # Provider axis continuous (0-100, 100-150); capture skips 48 samples the gate did not send (100-148).
    m = SendMap(1000)
    m.add_accepted(0, 0, 100)
    m.add_accepted(100, 148, 50)
    return m


def test_upstream_refuses_a_line_across_the_cut():
    assert _gated_map().map_interval(50, 120) is None


def test_bridge_covers_a_gap_up_to_the_limit():
    assert _gated_map().map_interval(50, 120, bridge_samples=48) == (50, 168)


def test_bridge_refuses_a_longer_gap():
    assert _gated_map().map_interval(50, 120, bridge_samples=47) is None


def test_bridge_never_joins_a_provider_hole():
    m = SendMap(1000)
    m.add_accepted(0, 0, 100)
    m.add_accepted(110, 110, 50)  # provider axis jumps: not gate-skipped capture, a different send
    assert m.map_interval(50, 120, bridge_samples=1000) is None


def test_bridge_never_joins_capture_going_backwards():
    m = SendMap(1000)
    m.add_accepted(0, 100, 100)
    m.add_accepted(100, 150, 50)  # capture overlaps the previous span (duplicate/reorder)
    assert m.map_interval(50, 120, bridge_samples=1000) is None


def test_lines_inside_one_span_are_unchanged():
    assert _gated_map().map_interval(10, 90, bridge_samples=48) == (10, 90)


@pytest.mark.parametrize(
    'value,expected', [(None, 0.0), ('', 0.0), ('0', 0.0), ('0.6', 0.6), ('2', 2.0), ('9', 0.0), ('x', 0.0), ('-1', 0.0)]
)
def test_config_parser(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv('AUDIO_TIMELINE_INTERIOR_GAP_BRIDGE_SECONDS', raising=False)
    else:
        monkeypatch.setenv('AUDIO_TIMELINE_INTERIOR_GAP_BRIDGE_SECONDS', value)
    assert interior_gap_bridge_seconds() == expected
