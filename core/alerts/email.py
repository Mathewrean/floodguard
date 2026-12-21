"""
Email alert system for FloodGuard.
Supports opt-in Resend delivery and optional SMTP failover.
"""

import logging
import requests
from django.core.mail import EmailMultiAlternatives, get_connection
from django.conf import settings
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.html import strip_tags

logger = logging.getLogger(__name__)


def build_email_alert(zone, risk_score, recipient_email, *, idempotency_key=None):
    """
    Build and send email alert for flood warning.
    
    Args:
        zone: AlertZone instance
        risk_score: float (0.0-1.0)
        recipient_email: str - email address of recipient
    
    Returns:
        bool: True if sent successfully, False otherwise
    """
    if risk_score >= 0.85:
        severity = 'CRITICAL'
        subject = f'CRITICAL FLOOD ALERT - {zone.name}'
        template = 'emails/critical_alert.html'
    elif risk_score >= 0.70:
        severity = 'HIGH'
        subject = f'HIGH FLOOD RISK - {zone.name}'
        template = 'emails/high_alert.html'
    elif risk_score >= 0.40:
        severity = 'MODERATE'
        subject = f'MODERATE FLOOD WATCH - {zone.name}'
        template = 'emails/moderate_alert.html'
    else:
        severity = 'SAFE'
        subject = f'SAFE FLOOD UPDATE - {zone.name}'
        template = 'emails/advisory_alert.html'
    
    # Context for email template
    context = {
        'zone_name': zone.name,
        'risk_score': round(risk_score * 100, 1),
        'severity': severity,
        'risk_threshold': round(zone.risk_threshold * 100, 1),
        'timestamp': timezone.now(),
    }
    
    return send_email_alert(
        recipient_email, subject, template, context, idempotency_key=idempotency_key,
    )


# Client errors that explicitly reject this request. Treat 408, 409, generic
# 5xx, and unrecognized responses as potentially already processed.
_RESEND_REJECTIONS = frozenset({400, 401, 403, 404, 405, 413, 415, 422, 429})


def _send_resend(sender, recipient, subject, html, plain, timeout, idempotency_key):
    api_key = getattr(settings, 'RESEND_API_KEY', '') or ''
    if not api_key.strip():
        return 'unavailable'
    headers = {'Authorization': f'Bearer {api_key}', 'User-Agent': 'FloodGuard/1.0'}
    if idempotency_key is not None:
        if not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 256 or not all(
            33 <= ord(char) <= 126 for char in idempotency_key
        ):
            logger.warning("FloodGuard email skipped: invalid idempotency key")
            return 'ambiguous'
        headers['Idempotency-Key'] = idempotency_key
    try:
        response = requests.post(
            'https://api.resend.com/emails',
            json={'from': sender, 'to': [recipient], 'subject': subject, 'html': html, 'text': plain},
            headers=headers,
            timeout=(min(timeout, 3), timeout),
            allow_redirects=False,
        )
    except requests.ConnectTimeout:
        return 'unavailable'
    except requests.RequestException:
        return 'ambiguous'
    if response.status_code in _RESEND_REJECTIONS:
        return 'rejected'
    if 200 <= response.status_code < 300:
        try:
            result = response.json()
        except ValueError:
            return 'ambiguous'
        if isinstance(result, dict) and isinstance(result.get('id'), str) and result['id'].strip():
            return 'accepted'
    return 'ambiguous'


def _send_smtp(sender, recipient, subject, html, plain, timeout):
    backend = 'django.core.mail.backends.smtp.EmailBackend'
    if getattr(settings, 'EMAIL_BACKEND', '') != backend:
        logger.warning("FloodGuard SMTP delivery skipped: SMTP backend not enabled")
        return False
    try:
        connection = get_connection(backend=backend, timeout=timeout, fail_silently=False)
        msg = EmailMultiAlternatives(
            subject=subject, body=plain, from_email=sender, to=[recipient], connection=connection,
        )
        msg.attach_alternative(html, 'text/html')
        return msg.send(fail_silently=False) == 1
    except Exception:
        logger.warning("FloodGuard SMTP delivery not confirmed")
        return False


def send_email_alert(recipient_email, subject, template, context, *, idempotency_key=None):
    """True means one provider accepted the email, not confirmed delivery."""
    transport = getattr(settings, 'FLOODGUARD_EMAIL_TRANSPORT', 'disabled')
    if transport not in ('resend', 'smtp'):
        return False
    try:
        timeout = max(1, min(float(getattr(settings, 'FLOODGUARD_EMAIL_TIMEOUT_SECONDS', 4)), 8))
        sender = settings.DEFAULT_FROM_EMAIL
        if not isinstance(sender, str) or not sender.strip():
            return False
        html = render_to_string(template, context)
        plain = strip_tags(html)
        if transport == 'smtp':
            return _send_smtp(sender, recipient_email, subject, html, plain, timeout)
        result = _send_resend(sender, recipient_email, subject, html, plain, timeout, idempotency_key)
        if result == 'accepted':
            return True
        logger.warning("FloodGuard Resend acceptance not confirmed: %s", result)
        if result in ('rejected', 'unavailable') and getattr(settings, 'FLOODGUARD_EMAIL_SMTP_FAILOVER', False):
            return _send_smtp(sender, recipient_email, subject, html, plain, timeout)
    except Exception:
        logger.warning("FloodGuard email attempt not confirmed")
    return False


def send_email_summary(recipient_email, zone_stats, *, idempotency_key=None):
    """Send a summary through the same safety-controlled transport as alerts."""
    return send_email_alert(
        recipient_email,
        f"FloodGuard Daily Summary - {len(zone_stats)} zones monitored",
        'emails/daily_summary.html',
        {'zone_stats': zone_stats, 'date': timezone.now().strftime('%Y-%m-%d')},
        idempotency_key=idempotency_key,
    )
