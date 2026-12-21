"""Open-Meteo forecasts for an experimental, non-operational risk outlook."""

from datetime import UTC, date, datetime, timedelta
import math

import requests

FLOOD_URL = "https://flood-api.open-meteo.com/v1/flood"
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"


class ForecastUnavailable(ValueError):
    """A source returned missing, invalid or incomplete data."""


def _fetch(url, *, batch=False, **params):
    try:
        response = requests.get(url, params=params, timeout=8)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list if batch else dict):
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


def _utc_hour(timestamp):
    hour = datetime.fromisoformat(timestamp)
    return hour.replace(tzinfo=UTC) if hour.tzinfo is None else hour.astimezone(UTC)


def _indexed_series(payload, section, variable, parse_time, maximum=None):
    try:
        series = payload[section]
        times, values = series['time'], series[variable]
        if not isinstance(times, list) or not isinstance(values, list) or not times or len(times) != len(values):
            raise ValueError("Mismatched forecast series")
        indexed = {}
        for timestamp, value in zip(times, values):
            key = parse_time(timestamp)
            if key in indexed:
                raise ValueError("Duplicate forecast timestamp")
            indexed[key] = None if value is None else _number(value, maximum)
        return indexed
    except (KeyError, ValueError, TypeError) as exc:
        raise ForecastUnavailable(f"Invalid forecast series: {variable}") from exc


def daily_discharge(lat, lon, *, days=7):
    payload = _fetch(FLOOD_URL, latitude=lat, longitude=lon, daily="river_discharge", forecast_days=days, timezone="GMT")
    return _indexed_series(payload, "daily", "river_discharge", date.fromisoformat)


def batch_daily_discharge(points, *, days=3):
    """Single bounded, positional request; missing rows remain unavailable."""
    if not 2 <= len(points) <= 24 or not 1 <= days <= 7:
        raise ForecastUnavailable("Unsupported discharge batch size")
    payload = _fetch(
        FLOOD_URL, batch=True,
        latitude=",".join(str(point["latitude"]) for point in points),
        longitude=",".join(str(point["longitude"]) for point in points),
        daily="river_discharge", forecast_days=days, timezone="GMT",
    )
    if len(payload) != len(points):
        raise ForecastUnavailable("Provider returned the wrong number of points")
    result = {}
    for point, row in zip(points, payload):
        try:
            if row.get("utc_offset_seconds") != 0 or row["daily_units"]["river_discharge"] != "m³/s":
                continue
            lat, lon = float(row["latitude"]), float(row["longitude"])
            if not (math.isfinite(lat) and math.isfinite(lon)):
                continue
            if abs(lat - point["latitude"]) > 0.15 or abs(lon - point["longitude"]) > 0.15:
                continue
            daily = _indexed_series(row, "daily", "river_discharge", date.fromisoformat)
            result[point["id"]] = {"latitude": lat, "longitude": lon, "daily": daily}
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return result


def hourly_weather(lat, lon, *, days=3, variables=("precipitation", "rain")):
    payload = _fetch(WEATHER_URL, latitude=lat, longitude=lon, hourly=",".join(variables), forecast_days=days, timezone="GMT")
    return {
        var: _indexed_series(payload, "hourly", var, _utc_hour, 1 if var.startswith("soil_moisture_") else None)
        for var in variables
    }


def next_forecast_hour(now):
    return now.astimezone(UTC).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)


def cell_inputs(lat, lon, *, now=None):
    first = next_forecast_hour(now or datetime.now(UTC))
    variables = ("precipitation", "rain", "soil_moisture_0_to_7cm")
    weather = hourly_weather(lat, lon, days=4, variables=variables)
    daily = daily_discharge(lat, lon, days=4)
    try:
        reference = _number(daily[first.date()])
        output = []
        for offset in range(48):
            hour = first + timedelta(hours=offset)
            precip, rain, soil = (weather[var][hour] for var in variables)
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
