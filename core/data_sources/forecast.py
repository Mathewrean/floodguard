"""Open-Meteo forecasts for an experimental, non-operational risk outlook."""

from datetime import UTC, date, datetime, timedelta
import math

import requests

FLOOD_URL = "https://flood-api.open-meteo.com/v1/flood"
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"


class ForecastUnavailable(ValueError):
    """A source returned missing, invalid or incomplete data."""


def _fetch(url, **params):
    try:
        response = requests.get(url, params=params, timeout=8)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("Invalid forecast response")
        return payload
    except (requests.RequestException, ValueError) as exc:
        raise ForecastUnavailable("Forecast provider unavailable") from exc


def _number(value, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ForecastUnavailable("Missing or invalid forecast value")
    if not math.isfinite(value) or value < 0 or (maximum is not None and value > maximum):
        raise ForecastUnavailable("Forecast value outside valid range")
    return float(value)


def daily_discharge(lat, lon, *, days=7):
    payload = _fetch(FLOOD_URL, latitude=lat, longitude=lon, daily="river_discharge", forecast_days=days)
    try:
        series = payload["daily"]
        dates, rates = series["time"], series["river_discharge"]
        if not isinstance(dates, list) or not isinstance(rates, list) or not dates or len(dates) != len(rates):
            raise ValueError("Mismatched forecast series")
        indexed = {}
        for timestamp, rate in zip(dates, rates):
            day = date.fromisoformat(timestamp)
            if day in indexed:
                raise ValueError("Duplicate forecast date")
            indexed[day] = None if rate is None else _number(rate)
        return indexed
    except (KeyError, ValueError, TypeError) as exc:
        raise ForecastUnavailable("Invalid daily river forecast") from exc


def cell_inputs(lat, lon, *, now=None):
    now = now or datetime.now(UTC)
    now = now.astimezone(UTC)
    first = now.replace(minute=0, second=0, microsecond=0)
    if first < now:
        first += timedelta(hours=1)
    weather = _fetch(
        WEATHER_URL, latitude=lat, longitude=lon,
        hourly="precipitation,rain,soil_moisture_0_to_7cm",
        timezone="GMT", forecast_days=4,
    )
    daily = daily_discharge(lat, lon, days=4)
    try:
        series = weather["hourly"]
        keys = ("time", "precipitation", "rain", "soil_moisture_0_to_7cm")
        vectors = [series[k] for k in keys]
        if not all(isinstance(v, list) and len(v) == len(vectors[0]) for v in vectors):
            raise ValueError("Mismatched forecast series")
        indexed = {}
        for timestamp, precip, rain, soil in zip(*vectors):
            hour = datetime.fromisoformat(timestamp)
            hour = hour.replace(tzinfo=UTC) if hour.tzinfo is None else hour.astimezone(UTC)
            if hour in indexed:
                raise ValueError("Duplicate forecast timestamp")
            indexed[hour] = (precip, rain, soil)
        reference = _number(daily[first.date()])
        output = []
        for offset in range(48):
            hour = first + timedelta(hours=offset)
            precip, rain, soil = indexed[hour]
            output.append({
                "time_utc": hour.isoformat(),
                "precipitation_mm": _number(precip),
                "rain_mm": _number(rain),
                "soil_moisture": _number(soil, maximum=1),
                # The upstream discharge is a daily mean, not an hourly forecast.
                "river_discharge": _number(daily[hour.date()]),
                "current_discharge": reference,
            })
        return output
    except (KeyError, ValueError, TypeError) as exc:
        raise ForecastUnavailable("Incomplete 48-hour outlook") from exc


def cell_timeline(lat, lon, base_score, *, now=None):
    from core.risk_engine import predict_risk_timeline

    rows = cell_inputs(lat, lon, now=now)
    timeline = predict_risk_timeline(rows, base_score)
    return [
        {**prediction, "time_utc": row["time_utc"]}
        for prediction, row in zip(timeline, rows)
    ]
