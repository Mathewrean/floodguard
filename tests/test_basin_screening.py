from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings

from core import basin_screening as basin
from core.data_sources import forecast


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'basin-screening-tests'}})
class BasinScreeningTests(SimpleTestCase):
    now = datetime(2026, 12, 21, 14, tzinfo=UTC)

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def test_national_registry_without_provider_io_on_public_read(self):
        with patch('requests.get') as get:
            result = basin.kenya_basin_screening(now=self.now)
        get.assert_not_called()
        self.assertEqual(len(result['basins']), 6)
        self.assertEqual(len({p['id'] for p in basin.POINTS}), 12)
        self.assertTrue(all(row['status'] == 'unknown' for row in result['basins']))

    def test_one_batch_and_invalid_mismatched_point_not_called_current(self):
        dates = [str(self.now.date() + timedelta(days=i)) for i in range(3)]
        upstream = [{
            'latitude': point['latitude'], 'longitude': point['longitude'], 'utc_offset_seconds': 0,
            'daily_units': {'river_discharge': 'm³/s'},
            'daily': {'time': dates, 'river_discharge': [0, 1, 2]},
        } for point in basin.POINTS]
        upstream[0]['longitude'] += 1
        upstream[2]['daily']['river_discharge'][1] = None
        with patch.object(forecast.requests, 'get', return_value=Mock(json=lambda: upstream)) as get:
            result = basin.kenya_basin_screening(refresh=True, now=self.now)
            basin.kenya_basin_screening(refresh=True, now=self.now)
        get.assert_called_once()
        self.assertEqual(len(get.call_args.kwargs['params']['latitude'].split(',')), 12)
        self.assertEqual(result['basins'][0]['status'], 'partial')
        self.assertEqual(result['basins'][1]['status'], 'partial')
        self.assertEqual(result['basins'][0]['points'][1]['daily'][0]['discharge_m3_s'], 0)

    def test_failed_refresh_keeps_last_good_but_marks_stale(self):
        from django.core.cache import cache
        cache.clear()
        point = basin.POINTS[0]
        values = {self.now.date() + timedelta(days=i): 0 for i in range(3)}
        with patch.object(basin, 'batch_daily_discharge', return_value={
            point['id']: {'latitude':point['latitude'], 'longitude':point['longitude'], 'daily':values}
        }):
            self.assertEqual(basin.kenya_basin_screening(refresh=True, now=self.now)['basins'][0]['points'][0]['status'], 'fresh')
        cache.delete(basin.KEY + ':lease')
        with patch.object(basin, 'batch_daily_discharge', side_effect=forecast.ForecastUnavailable):
            stale = basin.kenya_basin_screening(refresh=True, now=self.now + timedelta(minutes=15))
        self.assertEqual(stale['basins'][0]['points'][0]['status'], 'stale')
