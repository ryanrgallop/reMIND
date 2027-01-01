"""selfhost: speaker audio read caps come from SELFHOST_SPEAKER_READ_* with upstream defaults."""

import importlib
import os
import unittest
from unittest.mock import patch

_KEYS = (
    'SELFHOST_SPEAKER_READ_MAX_DOWNLOADS',
    'SELFHOST_SPEAKER_READ_MAX_BYTES',
    'SELFHOST_SPEAKER_READ_SECONDS',
    'SELFHOST_SPEAKER_READ_PCM_POOL_BYTES',
)


def _reload():
    import utils.other.audio_chunks as audio_chunks

    return importlib.reload(audio_chunks)


class TestSelfhostSpeakerReadCaps(unittest.TestCase):
    def tearDown(self):
        _reload()

    def test_unset_keeps_upstream_caps(self):
        env = {k: v for k, v in os.environ.items() if k not in _KEYS}
        with patch.dict(os.environ, env, clear=True):
            ac = _reload()
        self.assertEqual(ac.MAX_SPEAKER_DOWNLOADS, 32)
        self.assertEqual(ac.MAX_SPEAKER_BYTES, 64 * 1024 * 1024)
        self.assertEqual(ac.MAX_SPEAKER_READ_SECONDS, 30.0)
        self.assertEqual(ac.MAX_SPEAKER_PCM_POOL_BYTES, 512 * 1024 * 1024)

    def test_env_raises_caps(self):
        with patch.dict(
            os.environ,
            {
                'SELFHOST_SPEAKER_READ_MAX_DOWNLOADS': '2000',
                'SELFHOST_SPEAKER_READ_MAX_BYTES': str(1 << 30),
                'SELFHOST_SPEAKER_READ_SECONDS': '120',
                'SELFHOST_SPEAKER_READ_PCM_POOL_BYTES': str(2 << 30),
            },
        ):
            ac = _reload()
        self.assertEqual(ac.MAX_SPEAKER_DOWNLOADS, 2000)
        self.assertEqual(ac.MAX_SPEAKER_BYTES, 1 << 30)
        self.assertEqual(ac.MAX_SPEAKER_READ_SECONDS, 120.0)
        self.assertEqual(ac.MAX_SPEAKER_PCM_POOL_BYTES, 2 << 30)


if __name__ == '__main__':
    unittest.main()
