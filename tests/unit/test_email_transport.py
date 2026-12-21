from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from core.alerts import email


@pytest.fixture
def transport(monkeypatch):
    config = SimpleNamespace(
        FLOODGUARD_EMAIL_TRANSPORT='resend',
        FLOODGUARD_EMAIL_SMTP_FAILOVER=True,
        FLOODGUARD_EMAIL_TIMEOUT_SECONDS=50,
        DEFAULT_FROM_EMAIL='alerts@example.test',
        RESEND_API_KEY='fake-key-for-tests',
        EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend',
    )
    post, smtp = Mock(), Mock(return_value=True)
    monkeypatch.setattr(email, 'settings', config)
    monkeypatch.setattr(email.requests, 'post', post)
    monkeypatch.setattr(email, '_send_smtp', smtp)
    monkeypatch.setattr(email, 'render_to_string', Mock(return_value='<p>Test</p>'))
    return config, post, smtp


def _attempt(key=None):
    return email.send_email_alert('user@example.test', 'Subject', 'test.html', {}, idempotency_key=key)


def _response(post, status, body=None):
    post.return_value.status_code = status
    post.return_value.json.return_value = body


def test_transport_disabled_by_default(transport):
    config, post, smtp = transport
    del config.FLOODGUARD_EMAIL_TRANSPORT
    assert not _attempt()
    post.assert_not_called()
    smtp.assert_not_called()


def test_resend_acceptance_keeps_smtp_off(transport):
    _, post, smtp = transport
    _response(post, 200, {'id': 'test-message-id'})
    assert _attempt('fixture-event-1')
    assert post.call_args.args == ('https://api.resend.com/emails',)
    assert post.call_args.kwargs['headers']['Idempotency-Key'] == 'fixture-event-1'
    assert post.call_args.kwargs['json']['to'] == ['user@example.test']
    assert post.call_args.kwargs['timeout'] == (3, 8)
    assert post.call_args.kwargs['allow_redirects'] is False
    smtp.assert_not_called()


@pytest.mark.parametrize('status', [401, 422, 429])
def test_confirmed_rejection_can_fail_over(transport, status):
    config, post, smtp = transport
    _response(post, status)
    assert _attempt()
    smtp.assert_called_once()
    config.FLOODGUARD_EMAIL_SMTP_FAILOVER = False
    assert not _attempt()
    smtp.assert_called_once()


@pytest.mark.parametrize('status,body', [(200, {}), (202, {'id': ''}), (408, None), (409, None), (503, None)])
def test_ambiguous_result_does_not_fail_over(transport, status, body):
    _, post, smtp = transport
    _response(post, status, body)
    assert not _attempt()
    smtp.assert_not_called()


@pytest.mark.parametrize('error', [requests.ReadTimeout, requests.ConnectionError])
def test_ambiguous_network_error_does_not_fail_over(transport, error, caplog):
    _, post, smtp = transport
    post.side_effect = error('fake-key-for-tests user@example.test')
    assert not _attempt()
    smtp.assert_not_called()
    assert 'fake-key-for-tests' not in caplog.text
    assert 'user@example.test' not in caplog.text


def test_connect_timeout_allows_failover(transport):
    _, post, smtp = transport
    post.side_effect = requests.ConnectTimeout
    assert _attempt()
    smtp.assert_called_once()


def test_invalid_idempotency_key_never_sends(transport):
    _, post, smtp = transport
    assert not _attempt('malformed\nheader')
    post.assert_not_called()
    smtp.assert_not_called()
