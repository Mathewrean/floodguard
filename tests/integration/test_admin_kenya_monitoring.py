from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.test import TestCase, override_settings
from django.urls import reverse

from core.models import FloodReading


@override_settings(CACHES={'default':{'BACKEND':'django.core.cache.backends.locmem.LocMemCache','LOCATION':'kenya-monitor-unit'}})
class AdminKenyaMonitoringTests(TestCase):
    place_path = '/dashboard/admin/monitoring/places/'
    path = '/dashboard/admin/monitoring/'

    def setUp(self):
        self.admin = User.objects.create_superuser('monitoring-admin')
        self.reader = User.objects.create_user('public-reader')

    def test_read_requires_admin_and_never_refreshes_providers(self):
        for path in (self.path, self.place_path + '?q=Bondo'):
            self.assertEqual(self.client.get(path).status_code, 403)
            self.client.force_login(self.reader)
            self.assertEqual(self.client.get(path).status_code, 403)
        self.client.force_login(self.admin)
        with patch('requests.get') as upstream:
            response = self.client.get(self.path)
        upstream.assert_not_called()
        self.assertContains(response, '0/47')
        self.assertContains(response, '0/12')
        self.assertContains(response, 'No verified Kenya gauge records')
        self.assertIn('no-store', response['Cache-Control'])
        dashboard = self.client.get(reverse('admin_dashboard'))
        self.assertContains(dashboard, 'Kenya Monitoring')

    def test_gauge_records_do_not_misrepresent_model_unverified_or_foreign_data(self):
        layers = [
            ('gauge', True, 'KE', 'TEST-VERIFIED'),
            ('gauge', False, 'KE', 'TEST-NOT-VERIFIED'),
            ('forecast', True, 'KE', 'TEST-MODEL'),
            ('gauge', True, 'XX', 'TEST-OUTSIDE'),
        ]
        for source, verified, country, station in layers:
            FloodReading.objects.create(location=Point(34.2, -.2, srid=4326), water_level_metres=0,
                                        source=source, verified=verified,
                                        metadata={'station_id': station, 'country_code': country, 'private': 'test provenance'})
        self.client.force_login(self.admin)
        response = self.client.get(self.path)
        self.assertContains(response, 'TEST-VERIFIED')
        self.assertContains(response, '0.00 m')
        self.assertContains(response, 'Not provided')
        for key in ('TEST-NOT-VERIFIED','TEST-MODEL','TEST-OUTSIDE'):
            self.assertNotContains(response, key)
        self.client.logout()
        self.assertNotContains(self.client.get('/api/v1/readings/'), 'test provenance')

    def test_named_place_disambiguation_uses_local_reference_index(self):
        self.client.force_login(self.admin)
        with patch('requests.get') as upstream:
            response = self.client.get(self.place_path, {'q': 'bondo'})
        upstream.assert_not_called()
        self.assertEqual(response.status_code, 200)
        matches = response.json()['places']
        self.assertEqual(sum(p['name'] == 'Bondo' for p in matches), 2)
        self.assertNotEqual(matches[0]['lat'], matches[1]['lat'])
        self.assertLessEqual(len(matches), 12)

    def test_zero_weather_is_shown_as_zero_but_missing_is_unavailable(self):
        county = {'name':'Public example county','latitude':0,'longitude':35,'status':'fresh',
                  'rainfall_next_24h_mm':0, 'as_of':'2026-12-21T14:00:00+00:00',
                  'forecast_start':'2026-12-21T15:00:00+00:00','forecast_end':'2026-12-22T15:00:00+00:00'}
        self.client.force_login(self.admin)
        with patch('core.kenya_monitoring.county_screening', return_value={'counties': [county]}):
            response = self.client.get(self.path)
        self.assertContains(response, '0.0 mm')
        self.assertContains(response, '21 Dec 2026 17:00 EAT')
        self.assertContains(response, '21 Dec 2026 18:00 EAT')
