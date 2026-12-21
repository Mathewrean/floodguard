"""Native PostGIS integration tests; run with manage.py test and isolated settings."""
from datetime import date, timedelta
from unittest.mock import MagicMock, patch

import h3
from django.contrib.auth.models import Group, User
from django.contrib.gis.geos import Point, Polygon
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from core.data_sources.forecast import ForecastUnavailable
from core.models import AlertLog, AlertZone, FloodPrediction, UserProfile
from core.tasks import dispatch_alerts, generate_7day_forecasts


@override_settings(
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}},
    CHANNEL_LAYERS={'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}},
    FLOODGUARD_EXTERNAL_ALERTS_ENABLED=False,
    FLOODGUARD_AUTOMATIC_ALERTS_ENABLED=False,
)
class NativeWarningFlowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.zone = AlertZone.objects.create(
            name='Synthetic Pilot Zone', polygon=Polygon.from_bbox((34.8, -0.3, 35, -0.1)),
            risk_threshold=0.7, risk_score=0.8, is_active=True,
        )
        authority = User.objects.create_user('pilot_operator')
        authority.groups.add(Group.objects.get_or_create(name='EmergencyTeam')[0])
        UserProfile.objects.update_or_create(user=authority, defaults={'role': 'emergency_responder'})
        self.authority = authority
        for name, location, age in [
            ('inside', (34.9, -0.2), 1), ('outside', (36.0, -0.2), 1),
            ('stale', (34.9, -0.2), 48),
        ]:
            user = User.objects.create_user(name, email=f'{name}@example.invalid')
            UserProfile.objects.update_or_create(user=user, defaults={
                'location': Point(*location, srid=4326),
                'location_updated_at': timezone.now() - timedelta(hours=age),
                'sms_enabled': True, 'phone_verified': True, 'phone_number': '+254700000001',
            })

    def test_gis_route_polygon_and_empty_viewport(self):
        self.assertRedirects(self.client.get('/map/'), '/gis/', status_code=301, fetch_redirect_response=False)
        self.assertEqual(self.client.get('/gis/').status_code, 200)
        outside = self.client.get('/api/v1/zones/', {'bbox': '36,-2,37,-1'})
        self.assertNotIn('Synthetic Pilot Zone', outside.content.decode())
        hit = self.client.get('/api/v1/zones/', {'bbox': '34.85,-0.25,34.95,-0.15'})
        self.assertEqual(hit.status_code, 200)
        self.assertContains(hit, 'Synthetic Pilot Zone')
        self.assertContains(hit, 'Polygon')

    def test_daily_rows_and_unavailable_hourly_api(self):
        today = timezone.now().date()
        with patch('core.data_sources.forecast.daily_discharge', return_value={today: 50, today + timedelta(days=1): None}):
            self.assertEqual(generate_7day_forecasts(), 1)
        saved = FloodPrediction.objects.get()
        self.assertIsNone(saved.water_level_metres)
        self.assertEqual(saved.river_discharge_m3s, 50)
        self.assertEqual(saved.metadata['method'], 'uncalibrated_discharge_index')
        cell = h3.latlng_to_cell(-0.2, 34.9, 7)
        route = f'/api/v1/h3-cells/{cell}/timeline/'
        with patch('core.data_sources.forecast.cell_timeline', side_effect=ForecastUnavailable):
            unavailable = self.client.get(route)
        self.assertEqual(unavailable.status_code, 503)
        self.assertEqual(unavailable.json()['timeline'], [])
        fixture = [{'hour': 0, 'predicted_score': 0.7}]
        with patch('core.data_sources.forecast.cell_timeline', return_value=fixture):
            available = self.client.get(route)
        self.assertEqual(available.status_code, 200)
        self.assertEqual(available.json()['forecast_status'], 'experimental')

    def test_authorized_alert_dry_run_filters_by_location_without_transport(self):
        route = reverse('alertzone-dispatch-alert', args=[self.zone.pk])
        with patch('core.tasks.dispatch_manual_alert.delay') as send:
            self.assertIn(self.client.post(route, {'channels': ['sms']}, format='json').status_code, (401, 403))
            self.client.force_authenticate(self.authority)
            preview = self.client.post(route, {'channels': ['sms']}, format='json')
            self.assertEqual(preview.status_code, 200)
            self.assertEqual(preview.json()['target_user_count'], 1)
            live = self.client.post(route, {'channels': ['sms'], 'test_mode': False}, format='json')
            self.assertEqual(live.status_code, 409)
            send.assert_not_called()

    def test_automatic_opt_in_and_mocked_fallback(self):
        with patch('core.tasks._send_sms_alert') as sms:
            self.assertEqual(dispatch_alerts(self.zone.pk, 0.9), [])
            sms.assert_not_called()

        with override_settings(FLOODGUARD_EXTERNAL_ALERTS_ENABLED=True, FLOODGUARD_AUTOMATIC_ALERTS_ENABLED=True):
            redis = MagicMock()
            redis.exists.return_value = False
            with patch('core.tasks._send_sms_alert', return_value=('rejected', None)) as sms, patch(
                'core.tasks._send_email_alert_fallback', return_value=True
            ) as email, patch('core.tasks.get_redis_client', return_value=redis):
                dispatch_alerts(self.zone.pk, 0.9)
                sms.assert_called_once()
                email.assert_called_once()
                self.assertEqual(email.call_args.args[0].username, 'inside')
        self.assertEqual(AlertLog.objects.get().channel, 'Email')

    @override_settings(GRAPHOPPER_API_KEY='test-only')
    def test_route_crosses_polygon_between_vertices_and_deduplicates_options(self):
        self.zone.metadata = {'route_risk_observed_at': timezone.now().isoformat()}
        self.zone.save(update_fields=['metadata'])
        crossed = {'distance': 42000, 'time': 1800000, 'points': {'coordinates': [[34.7, -0.2], [35.1, -0.2]]}}
        unknown = {'distance': 47000, 'time': 1800000, 'points': {'coordinates': [[34.7, -0.2], [34.7, -0.05], [35.1, -0.05], [35.1, -0.2]]}}
        with patch('requests.get', return_value=MagicMock(status_code=200, json=lambda: {'paths': [crossed, crossed, unknown]})) as provider:
            result = self.client.post('/api/v1/safe-route/', {
                'origin': {'lat': -0.2, 'lng': 34.7},
                'destination': {'lat': -0.2, 'lng': 35.1},
                'vehicle': 'car',
            }, format='json')
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result['Cache-Control'], 'no-store')
            self.assertIn(('profile', 'car'), provider.call_args.kwargs['params'])
            self.assertIn(('algorithm', 'alternative_route'), provider.call_args.kwargs['params'])
        routes = result.json()['routes']
        self.assertEqual([route['risk_status'] for route in routes], ['unknown', 'known_hazard'])
        self.assertEqual(routes[1]['hazards'][0]['name'], self.zone.name)
        self.assertIsNone(routes[0]['flood_risk'])

    @override_settings(GRAPHOPPER_API_KEY='')
    def test_route_unavailable_does_not_invent_alternative(self):
        with patch('requests.get') as provider:
            response = self.client.post('/api/v1/safe-route/', {
                'origin': {'lat': -0.2, 'lng': 34.7}, 'destination': {'lat': -0.2, 'lng': 35.1},
            }, format='json')
        provider.assert_not_called()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('routes', response.json())

    def test_gps_accuracy_crosses_zone_and_county_read_is_cache_only(self):
        self.zone.metadata = {'route_risk_observed_at': timezone.now().isoformat()}
        self.zone.save(update_fields=['metadata'])
        response = self.client.post('/api/v1/location-coverage/', {'lat': -0.2, 'lon': 35.0002, 'accuracy_m': 50}, format='json')
        self.assertEqual(response.json()['coverage_status'], 'partial')
        self.assertEqual(response.json()['risk_status'], 'known_hazard')
        with patch('requests.get') as provider:
            response = self.client.get('/api/v1/kenya-screening/')
        provider.assert_not_called()
        self.assertEqual(len(response.json()['counties']), 47)
        self.assertEqual(response.json()['status'], 'unknown')
        with patch('requests.get') as provider:
            response = self.client.get('/api/v1/kenya-basins/')
        provider.assert_not_called()
        self.assertEqual(len(response.json()['basins']), 6)
        self.assertEqual(sum(len(basin['points']) for basin in response.json()['basins']), 12)


    def test_legacy_location_outside_coverage_does_not_claim_low_risk(self):
        result = self.client.get('/api/v1/user-zone/', {'lat': -1.3, 'lon': 36.8})
        self.assertEqual(result.json()['severity'], 'UNKNOWN')
        self.assertIsNone(result.json()['risk_score'])
        self.assertFalse(result.json()['live_assessment'])

    def test_ai_public_summary_requires_source_freshness_and_keeps_advisory_private(self):
        path = '/api/v1/ai-analysis/'
        with patch('core.analytics.advisory.advisory_summary') as advisory:
            result = self.client.post(path, {}, format='json')
            self.assertEqual(result.json()['analysis']['overall_risk'], 'UNKNOWN')
            advisory.assert_not_called()
        self.zone.metadata = {'route_risk_observed_at': timezone.now().isoformat()}
        self.zone.save(update_fields=['metadata'])
        with patch('core.analytics.advisory.advisory_summary', return_value=('Draft', 'gemini')) as advisory:
            result = self.client.post(path, {}, format='json')
            self.assertEqual(result.json()['analysis']['overall_risk'], 'HIGH')
            self.assertNotIn('operator_advisory', result.json())
            advisory.assert_not_called()
            self.client.force_login(User.objects.create_superuser('test-pilot-admin'))
            result = self.client.post(path, {}, format='json')
            self.assertEqual(result.json()['operator_advisory']['source'], 'gemini')
            advisory.assert_called_once_with({'LOW': 0, 'MODERATE': 0, 'HIGH': 1, 'CRITICAL': 0})

    def test_community_report_is_private_and_enters_responder_review(self):
        from core.models import IncidentReport

        citizen = User.objects.create_user('citizen')
        viewer = User.objects.create_user('unrelated-citizen')
        self.client.force_authenticate(citizen)
        with patch('core.tasks.notify_responders_of_report.apply_async') as enqueue, self.captureOnCommitCallbacks(execute=True):
            created = self.client.post('/api/v1/reports/', {
                'latitude': -1.2864, 'longitude': 36.8172, 'severity': 4,
                'description': 'Synthetic report: water on the public road.', 'water_depth_cm': 26,
                'status': 'verified', 'reviewed_by': viewer.pk,
            }, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        record = IncidentReport.objects.get(pk=created.json()['id'])
        self.assertEqual(record.status, 'pending')
        self.assertEqual(record.water_depth_cm, 26)
        self.assertEqual(record.submitted_by, citizen)
        self.assertIsNone(record.reviewed_by)
        enqueue.assert_called_once_with(args=(record.pk,), retry=False)
        path = f'/api/v1/reports/{record.pk}/'
        self.assertEqual(self.client.get(path).status_code, 200)
        self.assertEqual(self.client.patch(path + 'verify/', {'status': 'verified'}, format='json').status_code, 403)
        self.client.force_authenticate(viewer)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.client.force_login(viewer)
        self.assertNotContains(self.client.get('/reports/'), 'Synthetic report')
        self.client.force_authenticate(User.objects.get(username='pilot_operator'))
        verified = self.client.patch(path + 'verify/', {'status': 'verified'}, format='json')
        self.assertEqual(verified.status_code, 200)
        self.assertEqual(verified.json()['status'], 'verified')

    def test_invalid_report_photo_and_point_create_no_records(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from core.models import IncidentReport

        invalid = self.client.post('/reports/submit/', {
            'latitude': -1.2864, 'longitude': 36.8172, 'severity': 2,
            'description': 'Synthetic report with a malformed image.',
            'photo': SimpleUploadedFile('sample.png', b'not an image', content_type='image/png'),
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(invalid.status_code, 400)
        result = self.client.post('/api/v1/reports/', {
            'latitude': 151, 'longitude': 36.8172, 'severity': 2,
            'description': 'Synthetic report outside Earth bounds.',
        }, format='json')
        self.assertEqual(result.status_code, 400)
        self.assertEqual(IncidentReport.objects.count(), 0)

    def test_private_alert_delivery_fields_never_appear_in_public_history(self):
        AlertLog.objects.create(alert_zone=self.zone, message='Internal delivery note',
                                channel='SMS', delivery_status='sent',
                                provider_message_id='test-private-provider-number', recipient_count=5)
        AlertLog.objects.create(alert_zone=self.zone, message='Failed internal alert', channel='SMS', delivery_status='failed')
        response = self.client.get('/api/v1/alerts/')
        self.assertEqual(response.status_code, 200)
        results = response.json()['results']
        self.assertEqual(len(results), 1)
        self.assertEqual(set(results[0]), {'id', 'zone_name', 'triggered_at'})
        self.assertNotContains(self.client.get('/alerts/history/'), 'Internal delivery note')
        self.client.force_authenticate(User.objects.get(username='pilot_operator'))
        response = self.client.get('/api/v1/alerts/')
        self.assertEqual(response.json()['count'], 2)
        self.assertIn('provider_message_id', response.json()['results'][0])

    def test_report_notification_transport_is_off_even_for_high_severity(self):
        from core.models import IncidentReport
        from core.tasks import notify_responders_of_report

        record = IncidentReport.objects.create(location=Point(36.8, 0, srid=4326), severity=5,
                                               description='Synthetic severe report')
        with patch('core.tasks._send_sms_alert') as sms, patch('core.tasks._send_email_alert_fallback') as email:
            self.assertEqual(notify_responders_of_report(record.pk), {'notified': 0})
            sms.assert_not_called()
            email.assert_not_called()

    @override_settings(FLOODGUARD_EXTERNAL_ALERTS_ENABLED=True, FLOODGUARD_AUTOMATIC_ALERTS_ENABLED=True)
    def test_unknown_sms_outcome_does_not_resend_or_fall_back(self):
        cache_lock = MagicMock()
        cache_lock.set.side_effect = [True, False]
        with patch('core.tasks.get_redis_client', return_value=cache_lock), patch(
            'core.tasks._send_sms_alert', return_value=('unconfirmed', None)
        ) as sms, patch('core.tasks._send_email_alert_fallback') as email:
            self.assertEqual(len(dispatch_alerts(self.zone.pk, .9)), 1)
            self.assertEqual(dispatch_alerts(self.zone.pk, .9), [])
            sms.assert_called_once()
            email.assert_not_called()
        self.assertEqual(AlertLog.objects.get().delivery_status, 'pending')
        self.assertIsNone(AlertLog.objects.get().delivered_at)

    @override_settings(FLOODGUARD_EXTERNAL_ALERTS_ENABLED=True)
    def test_manual_sms_acceptance_never_sends_a_second_email(self):
        from core.tasks import dispatch_manual_alert

        inside = User.objects.get(username='inside')
        lock = MagicMock()
        lock.set.return_value = True
        with patch('core.tasks.get_redis_client', return_value=lock), patch(
            'core.tasks._send_sms_alert', return_value=('accepted', 'pilot-test')
        ) as sms, patch('core.tasks._send_email_alert_fallback') as email:
            result = dispatch_manual_alert(self.zone.pk, [inside.pk, inside.pk], ['sms', 'email'], 'TEST only')
        self.assertEqual(result['provider_accepted'], 1)
        sms.assert_called_once()
        email.assert_not_called()
        self.assertIsNone(AlertLog.objects.get().delivered_at)
