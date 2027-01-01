"""selfhost: a second speaker pass must not erase the owner through stale cluster ids.

Two passes over one conversation (reprocess, or a pass resuming from the cache). A line the second pass does not assign
keeps the first pass's cluster id in the same scope. Upstream: (a) a contradicted short line stays inside the owner's
cluster without an identity, (b) an owner line stays in its own old cluster; either makes speaker_role_map drop the
owner, so confident_owner_segments (memory input) is empty. SELFHOST_SPEAKER_STALE_KEYS settles both.
"""

import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from models.conversation import Conversation
from models.transcript_segment import TranscriptSegment
from utils.conversations.owner_attribution import confident_owner_segments, speaker_role_projection
from utils.conversations.speaker_resolution import apply_speaker_resolution
from utils.stt.conversation_speakers import Identity

OWNER = {101: Identity(is_user=True, person_id=None)}
OTHER = {102: 'no_match'}


def _conversation():
    now = datetime.now(timezone.utc)
    segs = [
        TranscriptSegment(id=f's{i}', text='x', speaker=f'SPEAKER_{spk}', speaker_id=spk, is_user=False, start=a, end=b,
                          speaker_id_scope='live:abc')
        for i, (a, b, spk) in enumerate([(0, 4, 1), (5, 9, 2), (10, 10.6, 1), (11, 15, 1), (16, 20, 3)])
    ]
    return Conversation(id='c1', created_at=now, started_at=now, finished_at=now, transcript_segments=segs,
                        structured={'title': '', 'overview': ''})


def _run(flag, second_pass):
    env = dict(os.environ)
    env.pop('SELFHOST_SPEAKER_STALE_KEYS', None)
    if flag:
        env['SELFHOST_SPEAKER_STALE_KEYS'] = 'true'
    conv = _conversation()
    with patch.dict(os.environ, env, clear=True):
        apply_speaker_resolution(conv, *second_pass[0], owner_voiceprint_available=True)
        apply_speaker_resolution(conv, *second_pass[1], owner_voiceprint_available=True,
                                 contradicted_segment_ids=second_pass[2])
    return conv


# (a) pass 1 puts the short line s2 in the owner cluster; pass 2 contradicts it.
CONTRADICTED = (
    ({'s0': 101, 's1': 102, 's2': 101, 's3': 101}, OWNER, OTHER),
    ({'s0': 101, 's1': 102, 's3': 101}, OWNER, OTHER),
    {'s2'},
)
# (b) pass 1 identifies s4 as the owner in its own cluster 0; pass 2 does not reach s4 and names the owner 101.
STALE_OWNER = (
    ({'s4': 0}, {0: Identity(is_user=True, person_id=None)}, {}),
    ({'s0': 101, 's1': 102, 's3': 101}, OWNER, OTHER),
    set(),
)

# (b') pass 1 identifies s4 as the owner; pass 2 puts s4 alone in cluster 103 with too little evidence (status unknown),
# so apply keeps its owner decision ("cannot revoke") next to owner cluster 101 (seen on test conversation 2825378a).
UNDECIDED_CLUSTER = (
    ({'s0': 101, 's1': 102, 's3': 101, 's4': 101}, OWNER, OTHER),
    ({'s0': 101, 's1': 102, 's3': 101, 's4': 103}, OWNER, {**OTHER, 103: 'unknown'}),
    set(),
)


class TestSelfhostSpeakerStaleKeys(unittest.TestCase):
    def test_undecided_cluster_upstream_drops_owner(self):
        conv = _run(False, UNDECIDED_CLUSTER)
        self.assertEqual(len(confident_owner_segments(conv.transcript_segments)), 0)

    def test_undecided_cluster_flag_keeps_owner(self):
        conv = _run(True, UNDECIDED_CLUSTER)
        self.assertEqual(sorted(s.id for s in confident_owner_segments(conv.transcript_segments)), ['s0', 's3', 's4'])

    def test_contradicted_line_upstream_drops_owner(self):
        conv = _run(False, CONTRADICTED)
        self.assertEqual(len(confident_owner_segments(conv.transcript_segments)), 0)

    def test_contradicted_line_flag_keeps_owner(self):
        conv = _run(True, CONTRADICTED)
        owner = confident_owner_segments(conv.transcript_segments)
        self.assertEqual(sorted(s.id for s in owner), ['s0', 's3'])
        s2 = next(s for s in conv.transcript_segments if s.id == 's2')
        self.assertEqual((s2.speaker_id_scope, s2.speaker_id, s2.is_user), ('live:abc', 1, False))

    def test_stale_owner_cluster_upstream_drops_owner(self):
        conv = _run(False, STALE_OWNER)
        self.assertEqual(len(confident_owner_segments(conv.transcript_segments)), 0)

    def test_stale_owner_cluster_flag_merges_into_owner(self):
        conv = _run(True, STALE_OWNER)
        owner = confident_owner_segments(conv.transcript_segments)
        self.assertEqual(sorted(s.id for s in owner), ['s0', 's3', 's4'])
        roles = speaker_role_projection(conv.transcript_segments)
        self.assertEqual(roles.for_segment(conv.transcript_segments[1]).role, 'unknown')

    def test_single_pass_unchanged(self):
        for flag in (False, True):
            env = {k: v for k, v in os.environ.items() if k != 'SELFHOST_SPEAKER_STALE_KEYS'}
            if flag:
                env['SELFHOST_SPEAKER_STALE_KEYS'] = 'true'
            conv = _conversation()
            with patch.dict(os.environ, env, clear=True):
                apply_speaker_resolution(conv, {'s0': 101, 's1': 102, 's3': 101}, OWNER, OTHER,
                                         owner_voiceprint_available=True, contradicted_segment_ids={'s2'})
            self.assertEqual(sorted(s.id for s in confident_owner_segments(conv.transcript_segments)), ['s0', 's3'])
            self.assertEqual(conv.transcript_segments[2].speaker_id_scope, 'live:abc')


if __name__ == '__main__':
    unittest.main()
