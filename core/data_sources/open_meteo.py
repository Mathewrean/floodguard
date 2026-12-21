from datetime import UTC, datetime, timedelta

from .base import BaseDataSource
from .forecast import daily_discharge, hourly_weather, next_forecast_hour


class OpenMeteoSource(BaseDataSource):
    name = 'open_meteo'
    required_env_vars = []

    def fetch(self, lat, lon):
        now = datetime.now(UTC)
        discharge = daily_discharge(lat, lon)
        weather = hourly_weather(lat, lon)
        dates = [now.date() + timedelta(days=i) for i in range(7)]
        # Hourly precipitation is the preceding hour's total; do not select
        # elapsed slots at midnight (or yesterday) based on array position.
        first_hour = next_forecast_hour(now)
        hours = [first_hour + timedelta(hours=i) for i in range(24)]
        try:
            daily_values = [discharge[day] for day in dates]
            precip = [weather['precipitation'][hour] for hour in hours]
            rain = [weather['rain'][hour] for hour in hours]
            if any(value is None for value in daily_values + precip + rain):
                raise ValueError('Incomplete Open-Meteo forecast: missing value')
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
