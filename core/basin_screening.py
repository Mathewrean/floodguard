"""Kenya basin reference forecasts. No gauge readings, warnings or per-basin risk scores."""
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from django.core.cache import cache

from .data_sources.forecast import ForecastUnavailable, batch_daily_discharge

logger = logging.getLogger(__name__)
REGISTRY = json.loads(Path(__file__).with_name("data_sources").joinpath("kenya_basin_points.json").read_text())
POINTS = [point for basin in REGISTRY["basins"] for point in basin["points"]]
KEY = "kenya-basin-discharge-v1"
TTL = 48 * 3600
FRESH_FOR = timedelta(hours=4)


def _load(now):
    expected = [(now.date() + timedelta(days=offset)) for offset in range(3)]
    responses = batch_daily_discharge(POINTS)
    rows = {}
    for point_id, result in responses.items():
        values = [result["daily"].get(day) for day in expected]
        if any(value is None for value in values):
            continue
        rows[point_id] = {
            "as_of": now.isoformat(),
            "grid": {"latitude": result["latitude"], "longitude": result["longitude"]},
            "daily": [{"date_utc": day.isoformat(), "discharge_m3_s": value} for day, value in zip(expected, values)],
        }
    return rows


def kenya_basin_screening(*, refresh=False, now=None):
    now = now or datetime.now(UTC)
    try:
        snapshot = cache.get(KEY, {})
        if refresh and cache.add(KEY + ":lease", 1, timeout=900):
            try:
                fresh = _load(now)
            except ForecastUnavailable:
                logger.warning("Kenya basin forecast refresh unavailable")
                fresh = {}
            snapshot = {"latest": list(fresh), "points": {**snapshot.get("points", {}), **fresh}}
            cache.set(KEY, snapshot, TTL)
    except Exception:
        logger.warning("Kenya basin forecast cache unavailable")
        snapshot = {}
    basins = []
    for basin in REGISTRY["basins"]:
        points = []
        for point in basin["points"]:
            item = snapshot.get("points", {}).get(point["id"])
            status = "unknown"
            if item:
                age = now - datetime.fromisoformat(item["as_of"])
                if timedelta(0) <= age < timedelta(seconds=TTL):
                    status = "fresh" if point["id"] in snapshot.get("latest", ()) and age <= FRESH_FOR else "stale"
                else:
                    item = None
            points.append({**point, "status": status, **(item or {"as_of": None, "daily": []})})
        states = {point["status"] for point in points}
        basins.append({**basin, "status": next(iter(states)) if len(states) == 1 else "partial", "points": points})
    return {
        "basins": basins,
        "source": "Open-Meteo modelled daily river discharge",
        "coordinate_note": REGISTRY["coordinate_note"],
        "basin_source": REGISTRY["basin_source"],
        "notice": "Locality reference points only. Not basin-wide coverage, gauge observations or a flood warning.",
    }
