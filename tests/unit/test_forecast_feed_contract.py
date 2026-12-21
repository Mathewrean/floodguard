import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import requests
from core.data_sources.forecast import (
    FLOOD_URL, WEATHER_URL, ForecastUnavailable, cell_inputs, daily_discharge,
)


def sample_feed(now, *, missing=False):
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    hours = [(start + timedelta(hours=i)).isoformat() for i in range(96)]
    daily = [(start.date() + timedelta(days=i)).isoformat() for i in range(4)]
    rain = [float(i) for i in range(96)]
    if missing:
        rain[36] = None
    return {
        WEATHER_URL: {"hourly": {
            "time": hours, "precipitation": rain, "rain": rain,
            "soil_moisture_0_to_7cm": [0.35] * 96,
        }},
        FLOOD_URL: {"daily": {"time": daily, "river_discharge": [1, 5, 10, 12]}},
    }


class ForecastFeedTests(unittest.TestCase):
    now = datetime(2026, 12, 21, 23, 25, tzinfo=UTC)

    def test_aligned_to_next_hour_and_correct_provider(self):
        feeds = sample_feed(self.now)
        with patch('core.data_sources.forecast._fetch', side_effect=lambda url, **_: feeds[url]) as fetch:
            rows = cell_inputs(-0.17, 35.0, now=self.now)
        self.assertEqual(len(rows), 48)
        self.assertEqual(rows[0]['time_utc'], '2026-12-22T00:00:00+00:00')
        self.assertEqual(rows[0]['precipitation_mm'], 24)
        self.assertEqual(rows[0]['river_discharge'], 5)
        self.assertEqual(rows[24]['river_discharge'], 10)
        self.assertEqual(fetch.call_args_list[0].args[0], WEATHER_URL)
        self.assertEqual(fetch.call_args_list[1].args[0], FLOOD_URL)
        self.assertNotIn('hourly', fetch.call_args_list[1].kwargs)

    def test_missing_hour_is_not_dry_weather(self):
        feeds = sample_feed(self.now, missing=True)
        with patch('core.data_sources.forecast._fetch', side_effect=lambda url, **_: feeds[url]):
            with self.assertRaises(ForecastUnavailable):
                cell_inputs(-0.17, 35.0, now=self.now)

    def test_timeout_does_not_generate_a_forecast(self):
        with patch('core.data_sources.forecast.requests.get', side_effect=requests.Timeout):
            with self.assertRaises(ForecastUnavailable):
                daily_discharge(-0.17, 35.0)

    def test_missing_discharge_is_not_zero(self):
        with patch('core.data_sources.forecast._fetch', return_value={
            'daily': {'time': ['2026-12-22', '2026-12-23'], 'river_discharge': [None, 0]},
        }):
            rates = daily_discharge(-0.17, 35.0)
        self.assertEqual(list(rates.values()), [None, 0.0])
