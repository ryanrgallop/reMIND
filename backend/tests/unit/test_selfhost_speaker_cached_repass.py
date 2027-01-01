"""selfhost: a second speaker pass with every line cached must not refuse 'no_proven_window'.

Placed lines are cached as capture-span:<id>:<window>; upstream's "anything cached?" test looked them up by line
id, so a re-pass (reprocess) with nothing pending and one unplaceable line refused and forced the conversation to
'unavailable'.
"""

import pytest

from tests.unit.test_conversation_speaker_resolution_stage import (  # noqa: F401  (env is a fixture)
    env,
    _capture_shifted_conversation,
    _install_audio,
    _span_flags,
)
from utils.conversations import speaker_resolution as stage


@pytest.mark.parametrize('flag', ['false', 'true'])
def test_cached_second_pass(env, monkeypatch, flag):
    monkeypatch.setenv('SELFHOST_SPEAKER_STALE_KEYS', flag)
    plan = [0, 1, 2, 0, 1, 0] * 2
    _span_flags(monkeypatch)
    _install_audio(monkeypatch, plan, offset=180.0)
    conversation = _capture_shifted_conversation(plan)
    last = conversation.transcript_segments[-1]
    last.audio_capture_start = last.audio_capture_end = None  # one line no window can place
    stage.resolve_speakers_for_processing('u', conversation)
    assert conversation.speaker_resolution.status == 'resolved'
    stage.resolve_speakers_for_processing('u', conversation)
    assert conversation.speaker_resolution.status == ('resolved' if flag == 'true' else 'unavailable')
