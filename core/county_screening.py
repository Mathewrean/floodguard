"""Point-based rain screening; this module never produces or sends flood alerts."""
import json
import logging
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from django.core.cache import cache

from .data_sources.forecast import WEATHER_URL, next_forecast_hour

logger = logging.getLogger(__name__)
SOURCE = json.loads(Path(__file__).with_name("data_sources").joinpath("kenya_county_points.json").read_text())
KEY = "kenya-county-weather-v1"
FRESH = timedelta(hours=2)
RETENTION = timedelta(days=3)


def _now():
    return datetime.now(timezone.utc)


def _parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _sample(item, point, now):
    """Validate units, grid position and a complete contiguous rain series."""
    if item.get("utc_offset_seconds") != 0 or item["hourly_units"]["precipitation"] != "mm":
        return None
    for key in ("latitude", "longitude"):
        snapped = float(item[key])
        if not math.isfinite(snapped) or abs(snapped - point[key]) > 0.25:
            return None
    hours, rain = item["hourly"]["time"], item["hourly"]["precipitation"]
    if len(hours) != len(rain):
        return None
    start = next_forecast_hour(now)
    # Precipitation is the sum for the hour ending at each timestamp. GMT is
    # explicitly requested; Open-Meteo returns timestamps without a suffix.
    expected = [(start + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(1, 25)]
    try:
        index = hours.index(expected[0])
    except ValueError:
        return None
    values = rain[index:index + 24]
    if hours[index:index + 24] != expected or len(values) != 24 or not all(
        type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1000 for v in values
    ):
        return None
    return {"rainfall_next_24h_mm": round(sum(values), 2), "as_of": now.isoformat(),
            "forecast_start": start.isoformat(),
            "forecast_end": (start + timedelta(hours=24)).isoformat()}


def _fetch(now):
    points = SOURCE["counties"]
    response = requests.get(WEATHER_URL, params={
        "latitude": ",".join(str(p["latitude"]) for p in points),
        "longitude": ",".join(str(p["longitude"]) for p in points),
        "hourly": "precipitation",
        "timezone": "GMT",
        "forecast_hours": 26,
    }, timeout=(3, 6), allow_redirects=False)
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError("Unexpected county forecast response")
    items = response.json()
    if not isinstance(items, list) or len(items) != len(points):
        raise ValueError("Incomplete county forecast response")
    observations = {}
    for point, item in zip(points, items):
        try:
            sample = _sample(item, point, now)
        except (AttributeError, KeyError, ValueError, TypeError, OverflowError):
            continue
        if sample is not None:
            observations[point["id"]] = sample
    return observations


def county_screening(*, refresh=False):
    """Return a national point sample. Reads never use the weather provider.

    Call refresh only from a scheduled administrative job; Redis protects
    against concurrent/repeated requests. A failed refresh leaves last-good
    per-county data available, clearly marked stale. No cache means unknown.
    """
    now = _now()
    try:
        snapshot = cache.get(KEY, {})
        if refresh and cache.add(KEY + ":refresh-throttle", True, timeout=300):
            try:
                updates = _fetch(now)
            except (requests.RequestException, ValueError):
                updates = {}
                logger.warning("Kenya county weather screening refresh unavailable")
            snapshot = {**snapshot, "latest": list(updates),
                        "observations": {**snapshot.get("observations", {}), **updates}}
            cache.set(KEY, snapshot, timeout=int(RETENTION.total_seconds()))
    except Exception:
        logger.warning("Kenya county weather screening cache unavailable")
        snapshot = {}
    rows = []
    for point in SOURCE["counties"]:
        latest = point["id"] in snapshot.get("latest", ())
        sample = snapshot.get("observations", {}).get(point["id"])
        status = "unknown"
        if sample:
            age = now - _parse_time(sample["as_of"])
            if timedelta(0) <= age < RETENTION:
                status = "fresh" if latest and age <= FRESH else "stale"
            else:
                sample = None
        rows.append({**point, **(sample or {"rainfall_next_24h_mm": None, "as_of": None,
                                          "forecast_start": None, "forecast_end": None}),
                     "status": status})
    states = {row["status"] for row in rows}
    return {
        "status": next(iter(states)) if len(states) == 1 else "partial",
        "as_of": max((row["as_of"] for row in rows if row["as_of"]), default=None),
        "counties": rows,
        "source": "Open-Meteo forecast API",
        "points_source": SOURCE["source"],
        "points_source_url": SOURCE["url"],
        "disclaimer": "One representative weather point per county, not countywide coverage, a flood prediction, or a route safety advisory.",
    }
