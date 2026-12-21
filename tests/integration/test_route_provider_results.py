"""Focused route response tests; no credentials, external HTTP or database writes."""

from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIClient


@override_settings(
    GRAPHOPPER_API_KEY='test-only',
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}},
)
class RouteProviderResultTests(SimpleTestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.client = APIClient()

    def request_route(self, status_code, payload):
        with patch('requests.get', return_value=MagicMock(status_code=status_code, json=lambda: payload)):
            return self.client.post('/api/v1/safe-route/', {
                'origin': {'lat': -0.1, 'lng': 34.76},
                'destination': {'lat': -0.17, 'lng': 34.92},
                'vehicle': 'car',
            }, format='json')

    def test_one_route_returns_one_real_geometry_not_an_alternate(self):
        path = {'distance': 21800, 'time': 1223000,
                'points': {'coordinates': [[34.76, -0.1], [34.92, -0.17]]}}
        assessment = {'risk_status': 'known_hazard', 'coverage_status': 'partial',
                      'max_flood_risk': None, 'eligible_for_comparison': False}
        with patch('core.route_assessment.assess_route', return_value=assessment):
            response = self.request_route(200, {'paths': [path, path]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Cache-Control'], 'no-store')
        self.assertEqual(len(response.json()['routes']), 1)
        self.assertEqual(response.json()['routes'][0]['label'], 'Road route')
        self.assertIn('no alternate to compare', response.json()['recommendation'])
        self.assertIn('mapped elevated-risk', response.json()['recommendation'])

    def test_explicit_no_route_is_distinct_from_malformed_or_unavailable_provider(self):
        known_failure = {'hints': [
            {'details': 'com.graphhopper.util.exceptions.ConnectionNotFoundException'}
        ]}
        for upstream_status, data in [(200, {'paths': []}), (400, known_failure)]:
            with self.subTest(upstream_status=upstream_status):
                response = self.request_route(upstream_status, data)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()['code'], 'no_route')
                self.assertNotIn('routes', response.json())

        for upstream_status, data in [(200, {}), (200, {'paths': [None]}), (400, {}), (429, known_failure)]:
            with self.subTest(upstream_status=upstream_status, data=data):
                response = self.request_route(upstream_status, data)
                self.assertEqual(response.status_code, 503)
                self.assertNotEqual(response.json().get('code'), 'no_route')
                self.assertNotIn('routes', response.json())
