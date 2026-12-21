"""Read-only admin presentation for the existing Kenya weather and river feeds."""
from datetime import datetime, timedelta
from functools import lru_cache
import json
import math
from pathlib import Path
from unicodedata import normalize
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

from .basin_screening import kenya_basin_screening
from .county_screening import county_screening
from .models import FloodReading
from .official_advisories import official_snapshot

EAT = ZoneInfo("Africa/Nairobi")


def _eat(value):
    if not value:
        return None
    try:
        timestamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    except ValueError:
        return None
    if timestamp.tzinfo is None:
        return None
    return timestamp.astimezone(EAT).strftime("%d %b %Y %H:%M EAT")


def monitoring_snapshot():
    counties = []
    for row in county_screening()["counties"]:
        counties.append({
            **row, "received_eat": _eat(row["as_of"]),
            "start_eat": _eat(row["forecast_start"]), "end_eat": _eat(row["forecast_end"]),
        })
    basins = []
    for basin in kenya_basin_screening()["basins"]:
        points = [{**point, "received_eat": _eat(point["as_of"])} for point in basin["points"]]
        basins.append({**basin, "points": points})

    # Avoid relabelling synthetic, satellite or model readings as gauges.
    observed = FloodReading.objects.filter(
        verified=True, source__in=("river_gauge", "gauge"), metadata__country_code="KE",
        timestamp__gte=timezone.now() - timedelta(days=7),
    ).order_by("-timestamp").values("water_level_metres", "timestamp", "metadata")[:100]
    gauges = []
    for row in observed:
        metadata = row["metadata"]
        station = metadata.get("station_id")
        if not isinstance(station, str) or not station.strip() or not math.isfinite(row["water_level_metres"]):
            continue
        measured_at = metadata.get("observed_at")
        try:
            measured_eat = _eat(measured_at) if isinstance(measured_at, str) else None
        except ValueError:
            measured_eat = None
        gauges.append({
            "station": station,
            "value": row["water_level_metres"],
            "recorded_eat": _eat(row["timestamp"]),
            "observed_eat": measured_eat,
        })
        if len(gauges) >= 50:
            break
    return {
        "official": official_snapshot(),
        "counties": counties, "counties_fresh": sum(row["status"] == "fresh" for row in counties),
        "basins": basins, "reaches_fresh": sum(p["status"] == "fresh" for row in basins for p in row["points"]),
        "reach_count": sum(len(row["points"]) for row in basins), "gauges": gauges,
    }


@lru_cache(maxsize=1)
def _places():
    path = Path(settings.BASE_DIR) / "static" / "data" / "kenya-places-geonames.json"
    return json.loads(path.read_text(encoding="utf-8"))["places"]


def find_named_places(query):
    needle = normalize("NFKC", query).strip().casefold()
    if len(needle) < 2 or len(needle) > 64:
        return []
    matches = []
    for name, lat, lon in _places():
        label = normalize("NFKC", name).casefold()
        if needle in label:
            matches.append((label != needle, not label.startswith(needle), name, lat, lon))
    return [{"name": name, "lat": f"{lat:.5f}", "lon": f"{lon:.5f}"} for _, _, name, lat, lon in sorted(matches)[:12]]
