from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pytest
import requests
from django.core.cache import cache
from django.test import override_settings

from core import county_screening as screening


@pytest.fixture
def dataset():
    with override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'county-test'}}):
        yield _dataset()
        cache.clear()


def _dataset():
    now = datetime(2026, 12, 1, 15, 30, tzinfo=timezone.utc)
    hour = now.replace(minute=0)
    times = [(hour + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(26)]
    cache.clear()
    items = [{
        "latitude": p["latitude"], "longitude": p["longitude"], "utc_offset_seconds": 0,
        "hourly_units": {"precipitation": "mm"},
        "hourly": {"time": times, "precipitation": [0.0] * 26},
    } for p in screening.SOURCE["counties"]]
    return now, items


def test_county_registry_and_read_does_not_contact_provider(dataset):
    with patch.object(screening.requests, "get") as get:
        result = screening.county_screening()
    get.assert_not_called()
    assert len(result["counties"]) == len({p["id"] for p in result["counties"]}) == 47
    assert {"Nairobi City", "Siaya", "Mandera"} <= {p["name"] for p in result["counties"]}
    assert result["status"] == "unknown"
    assert all(p["rainfall_next_24h_mm"] is None for p in result["counties"])


def test_batched_weather_uses_only_following_full_hours(dataset):
    now, items = dataset
    items[0]["hourly"]["precipitation"] = [90, 100] + [0.5] * 24
    with patch.object(screening, "_now", return_value=now), patch.object(
        screening.requests, "get", return_value=Mock(status_code=200, json=lambda: items)
    ) as get:
        result = screening.county_screening(refresh=True)
        screening.county_screening(refresh=True)
    assert get.call_count == 1
    assert len(get.call_args.kwargs["params"]["latitude"].split(",")) == 47
    assert result["status"] == "fresh"
    assert result["counties"][0]["rainfall_next_24h_mm"] == 12
    assert result["counties"][1]["rainfall_next_24h_mm"] == 0


def test_partial_outage_retains_old_per_county_value_and_expires(dataset):
    now, items = dataset
    partial = deepcopy(items)
    partial[0]["hourly"]["precipitation"][3] = None
    partial[1]["latitude"] += 10
    later = now + timedelta(minutes=5)
    with patch.object(screening, "_now", side_effect=[now, later, later, now + timedelta(days=4)]), patch.object(
        screening.requests, "get", side_effect=[
            Mock(status_code=200, json=lambda: items), Mock(status_code=200, json=lambda: partial),
            requests.Timeout,
        ]
    ):
        screening.county_screening(refresh=True)
        cache.delete(screening.KEY + ":refresh-throttle")
        mixed = screening.county_screening(refresh=True)
        cache.delete(screening.KEY + ":refresh-throttle")
        offline = screening.county_screening(refresh=True)
        expired = screening.county_screening()
    assert mixed["status"] == "partial"
    assert [p["status"] for p in mixed["counties"][:3]] == ["stale", "stale", "fresh"]
    assert mixed["counties"][0]["as_of"] == now.isoformat()
    assert offline["status"] == "stale"
    assert expired["status"] == "unknown"
    assert expired["counties"][0]["rainfall_next_24h_mm"] is None
