from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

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

    def test_pilot_distinguishes_access_model_and_quota_without_leaking_provider_body(self):
        for status, message in ((403, "Access denied"), (404, "Model not available"), (429, "Quota or rate limit")):
            with self.subTest(status=status), patch.object(advisory.requests, 'post', return_value=MagicMock(status_code=status, text="private-body")):
                ok, diagnostic = advisory.gemini_pilot_check('private-key', 'synthetic-model')
                self.assertFalse(ok)
                self.assertIn(message, diagnostic)
                self.assertIn(str(status), diagnostic)
                self.assertNotIn('private', diagnostic)

    def test_pilot_timeout_and_missing_key(self):
        with patch.object(advisory, '_gemini', side_effect=requests.Timeout) as call:
            self.assertEqual(advisory.gemini_pilot_check('', 'synthetic-model'), (False, 'No key entered'))
            call.assert_not_called()
            self.assertEqual(advisory.gemini_pilot_check('synthetic', 'synthetic-model'), (False, 'Connection or response timed out'))

    def test_pilot_accepts_plain_text_but_not_empty_output(self):
        with patch.object(advisory, '_gemini', return_value='One low-index zone.'):
            self.assertTrue(advisory.gemini_pilot_check('synthetic', 'synthetic-model')[0])
        with patch.object(advisory, '_gemini', return_value='   '):
            self.assertFalse(advisory.gemini_pilot_check('synthetic', 'synthetic-model')[0])
