"""Read-only advisory checks for actual road geometry, not navigation guarantees."""

import math
from datetime import timedelta

from django.conf import settings
from django.contrib.gis.geos import LineString, Point, Polygon
from django.contrib.gis.geos.error import GEOSException
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

_MAX_POINTS = 25_000
_MAX_ZONES = 500
_ELEVATED = 0.70


def valid_lonlat(lon, lat):
    try:
        return all(
            not isinstance(raw, bool) and math.isfinite(float(raw)) and abs(float(raw)) <= limit
            for raw, limit in ((lon, 180), (lat, 90))
        )
    except (TypeError, ValueError, OverflowError):
        return False


def _fresh_at(metadata, now, max_age):
    value = (metadata or {}).get('route_risk_observed_at') if isinstance(metadata, dict) else None
    if not isinstance(value, str):
        return False
    try:
        timestamp = parse_datetime(value)
    except (ValueError, OverflowError):
        return False
    return bool(timestamp and timezone.is_aware(timestamp) and now - max_age <= timestamp <= now)


def _read_zones(geometry, now):
    from core.models import AlertZone, DynamicZone

    unexpired = Q(expires_at__isnull=True) | Q(expires_at__gt=now)
    static = list(
        AlertZone.objects.filter(unexpired, is_active=True, polygon__intersects=geometry)
        .order_by('-risk_score', 'pk')
        .values('name', 'polygon', 'risk_score', 'metadata')[: _MAX_ZONES + 1]
    )
    dynamic = list(
        DynamicZone.objects.filter(
            unexpired,
            state__in=('active', 'escalated', 'monitoring', 'stabilizing'),
            geometry__intersects=geometry,
            risk_score__gte=_ELEVATED,
        ).order_by('-risk_score', 'pk')
        .values('name', 'geometry', 'risk_score')[: _MAX_ZONES + 1]
    )
    rows = [
        {**row, 'geometry': row['polygon'], 'source': 'monitoring_zone'}
        for row in static[:_MAX_ZONES]
    ]
    rows.extend({**row, 'source': 'dynamic_zone'} for row in dynamic[:_MAX_ZONES])
    return rows, len(static) > _MAX_ZONES or len(dynamic) > _MAX_ZONES


def _unknown():
    return {
        'risk_status': 'unknown',
        'coverage_status': 'unknown',
        'hazards': [],
        'max_flood_risk': None,
        'eligible_for_comparison': False,
    }


def _evaluate(geometry, rows, *, now, max_age, truncated=False):
    """Use exact intersections, including between vertices; unknown is never zero."""
    result = _unknown()
    monitored = None
    fresh_scores = []
    for row in rows:
        polygon = row['geometry']
        try:
            score = float(row['risk_score'])
            if not polygon or not polygon.valid or not (0 <= score <= 1) or not polygon.intersects(geometry):
                continue
        except (TypeError, ValueError, GEOSException):
            continue
        fresh = row['source'] == 'monitoring_zone' and _fresh_at(row.get('metadata'), now, max_age)
        if score >= _ELEVATED:
            result['hazards'].append({'name': row['name'], 'source': row['source'], 'fresh': fresh, 'risk_score': score})
        if fresh:
            # Union only the relevant portions, avoiding unrelated polygon area.
            try:
                overlap = polygon.intersection(geometry)
                monitored = overlap if monitored is None else monitored.union(overlap)
            except GEOSException:
                truncated = True
            else:
                fresh_scores.append(score)
    complete = monitored is not None and not truncated and monitored.covers(geometry)
    result['coverage_status'] = 'complete' if complete else ('partial' if monitored is not None else 'unknown')
    if result['hazards']:
        result['risk_status'] = 'known_hazard'
    elif complete:
        result['risk_status'] = 'no_known_hazard'
    result['max_flood_risk'] = max(fresh_scores) if complete and fresh_scores else None
    result['eligible_for_comparison'] = result['risk_status'] == 'no_known_hazard'
    return result


def _assess(geometry):
    from django.db import DatabaseError

    now = timezone.now()
    max_age = timedelta(minutes=max(1, min(120, int(getattr(settings, 'ROUTE_DATA_MAX_AGE_MINUTES', 60)))))
    try:
        rows, cut = _read_zones(geometry, now)
        return _evaluate(geometry, rows, now=now, max_age=max_age, truncated=cut)
    except (DatabaseError, GEOSException):
        return _unknown()


def assess_route(coordinates):
    """Assess provider GeoJSON [longitude, latitude] without silently dropping vertices."""
    if not isinstance(coordinates, (tuple, list)) or not 2 <= len(coordinates) <= _MAX_POINTS:
        return _unknown()
    points = []
    for coord in coordinates:
        if not isinstance(coord, (tuple, list)) or len(coord) < 2 or not valid_lonlat(*coord[:2]):
            return _unknown()
        point = tuple(map(float, coord[:2]))
        if points and abs(points[-1][0] - point[0]) > 180:
            return _unknown()
        if not points or point != points[-1]:
            points.append(point)
    if len(points) < 2:
        return _unknown()
    return _assess(LineString(*points, srid=4326))


def inspect_point(lon, lat, accuracy_m=None):
    """Assess a point or conservatively enclose reported GPS uncertainty."""
    if not valid_lonlat(lon, lat):
        return _unknown()
    lon, lat = float(lon), float(lat)
    if accuracy_m is None:
        return _assess(Point(lon, lat, srid=4326))
    try:
        accuracy = float(accuracy_m)
    except (TypeError, ValueError, OverflowError):
        return _unknown()
    if not math.isfinite(accuracy) or not 0 < accuracy <= 50_000:
        return _unknown()
    dy = accuracy / 110_000
    worst_lat = abs(lat) + dy
    if worst_lat >= 90:
        return _unknown()
    dx = dy / math.cos(math.radians(worst_lat))
    if abs(lon) + dx > 180:
        return _unknown()
    extent = Polygon.from_bbox((lon - dx, lat - dy, lon + dx, lat + dy))
    extent.srid = 4326
    return _assess(extent)
