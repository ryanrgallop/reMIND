"""selfhost: undetermined pre-recorded language served on Parakeet, not Modulate."""

import os
import unittest
from unittest.mock import patch

from utils.stt.pre_recorded import PrerecordedSTTService, get_prerecorded_service

_MODELS = 'utils.stt.pre_recorded.get_prerecorded_models'


class TestSelfhostPrerecordedAutoLanguage(unittest.TestCase):
    @patch(_MODELS, new=lambda: ('parakeet',))
    def test_unset_keeps_upstream_multilingual_route(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('SELFHOST_PRERECORDED_AUTO_LANGUAGE', None)
            self.assertEqual(get_prerecorded_service('multi'), (PrerecordedSTTService.MODULATE, 'multi', 'velma-2'))

    @patch(_MODELS, new=lambda: ('parakeet',))
    def test_undetermined_languages_go_to_parakeet(self):
        with patch.dict(os.environ, {'SELFHOST_PRERECORDED_AUTO_LANGUAGE': 'en'}):
            for language in ('multi', 'auto', 'und', 'unknown', '', None):
                with self.subTest(language=language):
                    self.assertEqual(
                        get_prerecorded_service(language), (PrerecordedSTTService.PARAKEET, 'en', 'parakeet')
                    )

    @patch(_MODELS, new=lambda: ('parakeet',))
    def test_declared_languages_unchanged(self):
        with patch.dict(os.environ, {'SELFHOST_PRERECORDED_AUTO_LANGUAGE': 'en'}):
            self.assertEqual(get_prerecorded_service('es'), (PrerecordedSTTService.PARAKEET, 'es', 'parakeet'))
            # A declared language Parakeet does not cover keeps upstream's route.
            self.assertEqual(get_prerecorded_service('hi'), (PrerecordedSTTService.MODULATE, 'multi', 'velma-2'))


if __name__ == '__main__':
    unittest.main()
