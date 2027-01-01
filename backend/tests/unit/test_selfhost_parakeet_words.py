"""selfhost: TDT word timings reach committed live capture coverage on the Parakeet window lane.

Without provider words a live Parakeet session commits no source-frame coverage (`missing_source_position`), so a
pendant safety-WAL upload that carries capture evidence is re-transcribed whole and its sentences are doubled.
"""

from unittest.mock import AsyncMock

import pytest

import utils.stt.parakeet_window as window
from utils.stt.committed_words import PROVIDER_WORD_RANGES_KEY, PROVIDER_WORDS_ABSTAIN_KEY
from utils.stt.window_anchor import RawSegment, parse_tdt_segments

RATE = 16000


def test_parse_keeps_word_timings():
    data = {
        'segments': [
            {
                'text': 'Sounds good.',
                'start': 0.5,
                'end': 1.4,
                'words': [{'text': 'Sounds', 'start': 0.5, 'end': 0.9}, {'word': 'good.', 'start': 0.9, 'end': 1.4}],
            }
        ]
    }
    (segment,) = parse_tdt_segments(data, 6.0)
    assert segment.words == ((0.5, 0.9, 'Sounds'), (0.9, 1.4, 'good.'))
    # Words never change segment identity.
    assert segment == RawSegment(text='Sounds good.', start=0.5, end=1.4)


@pytest.mark.parametrize('words', [None, 'x', [{'text': 'a'}], [{'start': 'x', 'end': 1, 'text': 'a'}], ['a']])
def test_parse_drops_malformed_words(words):
    (segment,) = parse_tdt_segments({'segments': [{'text': 'A.', 'start': 0, 'end': 1, 'words': words}]}, 6.0)
    assert segment.words == ()


@pytest.mark.asyncio
async def test_materialize_records_words_in_stream_time(monkeypatch):
    socket = window.WindowedParakeetSocket(lambda segs: None, 'http://tdt.invalid', RATE, lambda: None)
    monkeypatch.setattr(socket, '_assign_speaker', AsyncMock(return_value=0))
    pcm = b'\x01\x00' * int(6 * RATE)
    segment = RawSegment(text='Sounds good.', start=0.5, end=1.4, words=((0.5, 0.9, 'Sounds'), (0.9, 1.4, 'good.')))
    emitted, _ = await socket._materialize([segment], pcm, 4.0, 6.0)
    assert emitted[0][PROVIDER_WORD_RANGES_KEY] == [(4.5, 4.9), (4.9, 5.4)]
    assert PROVIDER_WORDS_ABSTAIN_KEY not in emitted[0]


@pytest.mark.asyncio
async def test_materialize_without_words_is_unchanged(monkeypatch):
    socket = window.WindowedParakeetSocket(lambda segs: None, 'http://tdt.invalid', RATE, lambda: None)
    monkeypatch.setattr(socket, '_assign_speaker', AsyncMock(return_value=0))
    pcm = b'\x01\x00' * int(6 * RATE)
    emitted, _ = await socket._materialize([RawSegment(text='Hi.', start=0.5, end=1.0)], pcm, 4.0, 6.0)
    assert PROVIDER_WORD_RANGES_KEY not in emitted[0]
