from datetime import UTC, date, datetime, timedelta
from math import isfinite

import requests

from .base import BaseDataSource


FLOOD_URL = 'https://flood-api.open-meteo.com/v1/flood'
WEATHER_URL = 'https://api.open-meteo.com/v1/forecast'


def _series(section, variable, parse_time):
    timestamps = section['time']
    values = section[variable]
    if len(timestamps) != len(values):
        raise ValueError(f'Misaligned Open-Meteo {variable} timestamps and values')
    result = {}
    for timestamp, value in zip(timestamps, values):
        key = parse_time(timestamp)
        if key in result:
            raise ValueError(f'Duplicate Open-Meteo {variable} timestamp')
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value < 0:
            raise ValueError(f'Invalid Open-Meteo {variable} value')
        result[key] = value
    return result


def _utc_hour(timestamp):
    value = datetime.fromisoformat(timestamp)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _get(url, lat, lon, **params):
    response = requests.get(
        url,
        params={'latitude': lat, 'longitude': lon, 'timezone': 'GMT', **params},
        timeout=6,
    )
    response.raise_for_status()
    return response.json()


def fetch_daily_discharge(lat, lon, forecast_days=7):
    """Return provider daily discharge in m³/s, keyed by UTC calendar date."""
    data = _get(FLOOD_URL, lat, lon, daily='river_discharge', forecast_days=forecast_days)
    return _series(data['daily'], 'river_discharge', date.fromisoformat)


def fetch_hourly_weather(lat, lon, forecast_days=3, variables=('precipitation', 'rain')):
    """Return each hourly meteorology series keyed by timezone-aware UTC time."""
    data = _get(WEATHER_URL, lat, lon, hourly=','.join(variables), forecast_days=forecast_days)
    return {var: _series(data['hourly'], var, _utc_hour) for var in variables}


class OpenMeteoSource(BaseDataSource):
    name = 'open_meteo'
    required_env_vars = []

    def fetch(self, lat, lon):
        now = datetime.now(UTC)
        discharge = fetch_daily_discharge(lat, lon)
        weather = fetch_hourly_weather(lat, lon)
        dates = [now.date() + timedelta(days=i) for i in range(7)]
        # Hourly precipitation is the preceding hour's total; do not select
        # elapsed slots at midnight (or yesterday) based on array position.
        first_hour = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        hours = [first_hour + timedelta(hours=i) for i in range(24)]
        try:
            daily_values = [discharge[day] for day in dates]
            precip = [weather['precipitation'][hour] for hour in hours]
            rain = [weather['rain'][hour] for hour in hours]
        except KeyError as exc:
            raise ValueError(f'Incomplete Open-Meteo forecast at {exc.args[0]}') from exc

        return {
            'river_discharge_today': daily_values[0],
            'river_discharge_24h': daily_values[1],
            'river_discharge_48h': daily_values[2],
            'river_discharge_7d_max': max(daily_values),
            'precipitation_forecast_24h': precip,
            'rain_forecast_24h': rain,
            'weather_forecast_first_hour_utc': first_hour.isoformat(),
            'river_discharge_first_date_utc': dates[0].isoformat(),
            'forecast_fetched_at_utc': now.isoformat(),
        }
