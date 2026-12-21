from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import requests
from core import tasks


class SmsSendContractTests(TestCase):
    def setUp(self):
        self.user = SimpleNamespace(profile=SimpleNamespace(phone_number='+254700000000', phone_verified=True, sms_enabled=True))
        self.config = SimpleNamespace(FLOODGUARD_EXTERNAL_ALERTS_ENABLED=True, SMS_ENABLED=True,
                                      FLOODGUARD_SMS_SANDBOX=True, AFRICASTALKING_USERNAME='sandbox',
                                      AFRICASTALKING_API_KEY='not-a-real-key')

    def attempt(self, response=None, error=None):
        with patch.object(tasks, 'settings', self.config), patch.object(tasks.requests, 'post', return_value=response, side_effect=error) as post:
            result = tasks._send_sms_alert(self.user, None, 'Synthetic test', 'unit-test')
        return result, post

    def test_acceptance_codes_are_not_delivery(self):
        for code in (100, 101, 102):
            with self.subTest(code=code):
                response = MagicMock(status_code=200)
                response.json.return_value = {'SMSMessageData': {'Recipients': [{'statusCode': code, 'messageId': 'example'}]}}
                result, post = self.attempt(response)
                self.assertEqual(result, ('accepted', 'example'))
                self.assertFalse(post.call_args.kwargs['allow_redirects'])

    def test_ambiguous_timeout_and_definite_connection_failure(self):
        self.assertEqual(self.attempt(error=requests.ReadTimeout())[0], ('unconfirmed', None))
        self.assertEqual(self.attempt(error=requests.ConnectTimeout())[0], ('rejected', None))
        self.assertEqual(self.attempt(MagicMock(status_code=503))[0], ('unconfirmed', None))

    def test_missing_id_and_unverified_recipient_are_not_accepted(self):
        response = MagicMock(status_code=200)
        response.json.return_value = {'SMSMessageData': {'Recipients': [{'statusCode': 101}]}}
        self.assertEqual(self.attempt(response)[0], ('unconfirmed', None))
        self.user.profile.phone_verified = False
        result, post = self.attempt(response)
        self.assertEqual(result, ('rejected', None))
        post.assert_not_called()
