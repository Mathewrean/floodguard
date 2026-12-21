from datetime import datetime, timedelta, timezone

import pytest
from django.contrib.gis.geos import LineString, Polygon

from core import route_assessment as routing


NOW = datetime(2026, 12, 21, 13, tzinfo=timezone.utc)
AGE = timedelta(hours=1)
ROAD = LineString((0, 0), (3, 0), srid=4326)


def zone(name, bbox, score, *, age_minutes=10, source='monitoring_zone'):
    polygon = Polygon.from_bbox(bbox)
    polygon.srid = 4326
    return {
        'name': name, 'geometry': polygon, 'risk_score': score, 'source': source,
        'metadata': {'route_risk_observed_at': (NOW - timedelta(minutes=age_minutes)).isoformat()},
    }


def evaluate(*zones, **kwargs):
    return routing._evaluate(ROAD, zones, now=NOW, max_age=AGE, **kwargs)


def test_crossing_detected_between_provider_vertices_and_not_averaged_away():
    result = evaluate(zone('floodplain', (1, -1, 2, 1), .85), zone('coverage', (-1, -1, 4, 1), .10))
    assert result['risk_status'] == 'known_hazard'
    assert result['coverage_status'] == 'complete'
    assert result['max_flood_risk'] == .85
    assert result['eligible_for_comparison'] is False


def test_gap_between_zones_is_unknown_even_with_both_endpoints_monitored():
    result = evaluate(zone('start', (-1, -1, .9, 1), .05), zone('end', (1, -1, 4, 1), .10))
    assert result['coverage_status'] == 'partial'
    assert result['risk_status'] == 'unknown'
    assert result['max_flood_risk'] is None


def test_fresh_zones_can_jointly_cover_a_route():
    result = evaluate(zone('start', (-1, -1, 1, 1), 0), zone('end', (1, -1, 4, 1), .10))
    assert result['coverage_status'] == 'complete'
    assert result['risk_status'] == 'no_known_hazard'
    assert result['eligible_for_comparison'] is True


@pytest.mark.parametrize('age_minutes', [61, -1])
def test_old_or_future_readings_never_claim_coverage(age_minutes):
    result = evaluate(zone('stale', (-1, -1, 4, 1), .05, age_minutes=age_minutes))
    assert result == routing._unknown()


def test_stale_elevated_polygon_still_warns_but_never_claims_coverage():
    result = evaluate(zone('prior hazard', (1, -1, 2, 1), .9, age_minutes=500))
    assert result['risk_status'] == 'known_hazard'
    assert result['coverage_status'] == 'unknown'
    assert result['hazards'][0]['fresh'] is False


def test_active_dynamic_hazard_can_warn_but_is_not_coverage():
    result = evaluate(zone('dynamic', (1, -1, 2, 1), .9, source='dynamic_zone'))
    assert result['risk_status'] == 'known_hazard'
    assert result['coverage_status'] == 'unknown'


def test_missing_metadata_or_truncation_is_not_proof_of_coverage():
    unknown = zone('missing', (-1, -1, 4, 1), 0)
    unknown['metadata'] = {}
    assert evaluate(unknown) == routing._unknown()
    result = evaluate(zone('cover', (-1, -1, 4, 1), 0), truncated=True)
    assert result['risk_status'] == 'unknown'
    assert not result['eligible_for_comparison']


@pytest.mark.parametrize('coordinates', [
    [], [(0, 0), (0, 0)], [(0, 0), (2, 91)],
    [(0, 0), (float('nan'), 0), (3, 0)], [(179, 0), (-179, 0)],
])
def test_invalid_provider_geometry_is_unknown(coordinates):
    assert routing.assess_route(coordinates) == routing._unknown()


def test_location_accuracy_straddles_monitoring_boundary(monkeypatch):
    rows = [zone('west', (-1, -1, 0, 1), .10)]
    monkeypatch.setattr(routing, '_assess', lambda geo: routing._evaluate(geo, rows, now=NOW, max_age=AGE))
    assert routing.inspect_point(-0.0001, 0)['coverage_status'] == 'complete'
    assert routing.inspect_point(-0.0001, 0, accuracy_m=25)['coverage_status'] == 'partial'
    assert routing.inspect_point(0.001, 0, accuracy_m=25)['coverage_status'] == 'unknown'
    assert routing.inspect_point(-0.1, 0, accuracy_m=float('inf')) == routing._unknown()
