from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import requests
from core.analytics import advisory


class AdvisoryFailoverTests(TestCase):
    def settings(self, enabled=True):
        return SimpleNamespace(
            FLOODGUARD_AI_ADVISORY_ENABLED=enabled,
            GEMINI_API_KEY='synthetic', GEMINI_ADVISORY_MODEL='synthetic-model',
            GROQ_API_KEY='synthetic', GROQ_ADVISORY_MODEL='synthetic-model',
        )

    def test_default_disabled_uses_no_provider(self):
        with patch.object(advisory, 'settings', self.settings(False)), patch.object(advisory, '_gemini') as first:
            self.assertEqual(advisory.advisory_summary({'LOW': 2}), (None, 'local'))
            first.assert_not_called()

    def test_primary_timeout_calls_secondary_with_aggregate_only(self):
        with patch.object(advisory, 'settings', self.settings()), patch.object(
            advisory, '_gemini', side_effect=requests.Timeout
        ), patch.object(advisory, '_groq', return_value='Two low-index zones.') as second:
            self.assertEqual(advisory.advisory_summary({'LOW': 2}), ('Two low-index zones.', 'groq'))
            self.assertIn('LOW: 2', second.call_args.args[0])

    def test_both_providers_unavailable_keeps_local_summary(self):
        with patch.object(advisory, 'settings', self.settings()), patch.object(
            advisory, '_gemini', side_effect=requests.Timeout
        ), patch.object(advisory, '_groq', return_value='<invalid>'):
            self.assertEqual(advisory.advisory_summary({'LOW': 2}), (None, 'local'))
