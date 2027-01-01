"""selfhost: the v3 Home word minimum is configurable; unset keeps upstream's 300."""

import os
from unittest.mock import patch

import pytest

from utils.conversations.v3 import visibility

_ENV = 'SELFHOST_V3_HOME_WORD_MINIMUM'


def _project(words, *, finished=True, manual_end=False):
    recordings = {'r': {'transcript_segments': [{'is_user': True}]}}
    return visibility.project('conversation', recordings, {'r'}, words=words, finished=finished, manual_end=manual_end)


@pytest.mark.parametrize('raw', [None, '', 'abc', '-5'])
def test_unset_or_invalid_keeps_upstream_300(raw):
    env = {} if raw is None else {_ENV: raw}
    with patch.dict(os.environ, env):
        if raw is None:
            os.environ.pop(_ENV, None)
        assert visibility.home_word_minimum() == 300
        assert _project(299)[1:] == (True, 'below_word_minimum')
        assert _project(300)[1:] == (False, 'conversation')


def test_lowered_minimum_shows_short_conversations():
    with patch.dict(os.environ, {_ENV: '100'}):
        assert _project(150)[1:] == (False, 'conversation')
        assert _project(99)[1:] == (True, 'below_word_minimum')


def test_zero_hides_none_by_word_count():
    with patch.dict(os.environ, {_ENV: '0'}):
        assert _project(0)[1:] == (False, 'conversation')


def test_unfinished_and_manual_end_unchanged():
    with patch.dict(os.environ, {_ENV: '100'}):
        assert _project(10, finished=False)[1] is False
        assert _project(10, manual_end=True)[1:] == (False, 'manual_end')
