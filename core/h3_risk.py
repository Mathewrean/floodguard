"""
H3-based flood risk overlay for safe route planning.

This module converts AlertZone and FloodReading data into H3 cell risk scores
that can be used by the routing engine to avoid flooded roads.
"""

import logging
from django.conf import settings
from django.core.cache import cache
from django.contrib.gis.geos import Point
from core.models import AlertZone, FloodReading

try:
    from core.zoning.h3_intelligence import (
        get_or_create_h3_cell,
        get_neighboring_cells,
        get_cell_risk,
        update_cell_risk,
        normalize_risk_score,
        _get_h3_resolution as _h3_intel_resolution,
    )
    ZONING_ENGINE_AVAILABLE = True
except Exception:
    ZONING_ENGINE_AVAILABLE = False

logger = logging.getLogger(__name__)

H3_CACHE_TIMEOUT = 15 * 60
H3_RESOLUTION_URBAN = 7
H3_RESOLUTION_RURAL = 5


def _cell_centroid(h3_index):
    """Return an H3 cell centre as latitude/longitude."""
    try:
        import h3
        lat, lon = h3.cell_to_latlng(h3_index)
        return float(lat), float(lon)
    except Exception:
        return 0.0, 0.0


def _get_h3_resolution(lat, lon):
    if ZONING_ENGINE_AVAILABLE:
        try:
            return _h3_intel_resolution(float(lat), float(lon))
        except Exception:
            pass
    if hasattr(settings, 'H3_RESOLUTION') and settings.H3_RESOLUTION:
        return settings.H3_RESOLUTION
    urban_centers = [
        (-1.2921, 36.8219),
        (39.9042, 116.4074),
        (31.2304, 121.4737),
        (19.0760, 72.8777),
    ]
    for urban_lat, urban_lon in urban_centers:
        if abs(lat - urban_lat) < 0.5 and abs(lon - urban_lon) < 0.5:
            return H3_RESOLUTION_URBAN
    return H3_RESOLUTION_RURAL


def get_risk_for_h3_cell(h3_index):
    """
    Get flood risk score for an H3 cell.
    Checks cache first, then calculates from AlertZones or DynamicZones.
    """
    cache_key = f"h3:{h3_index}:risk_score"
    cached = cache.get(cache_key)
    if cached is not None:
        return normalize_risk_score(cached)

    if ZONING_ENGINE_AVAILABLE:
        try:
            risk = get_cell_risk(h3_index)
            if risk > 0:
                risk = normalize_risk_score(risk)
                cache.set(cache_key, risk, H3_CACHE_TIMEOUT)
                return risk
        except Exception:
            pass

    risk = _calculate_h3_risk(h3_index)
    cache.set(cache_key, risk, H3_CACHE_TIMEOUT)
    return risk


def _get_risk_level_label(risk_score):
    """Convert risk score to six-tier label."""
    if risk_score >= 0.85:
        return 'CRITICAL'
    elif risk_score >= 0.70:
        return 'HIGH'
    elif risk_score >= 0.40:
        return 'MODERATE'
    elif risk_score >= 0.20:
        return 'LOW'
    else:
        return 'SAFE'


def get_h3_cell_for_point(lat, lon, resolution=None):
    """
    Get the H3 cell index for a specific point.
    Returns cell index and risk data.
    """
    try:
        import h3
    except ImportError:
        return None

    if resolution is None:
        resolution = _get_h3_resolution(lat, lon)

    try:
        cell = h3.latlng_to_cell(float(lat), float(lon), resolution)
        risk, cell_data = _get_h3_cell_data(cell, resolution)
        centroid_lat, centroid_lon = _cell_centroid(cell)
        return {
            'h3_index': cell,
            'lat': centroid_lat,
            'lon': centroid_lon,
            'risk_score': round(risk, 3),
            'risk_level': _get_risk_level_label(risk),
            'resolution': resolution,
            **cell_data,
        }
    except Exception as e:
        logger.warning(f"Failed to get H3 cell for point {lat},{lon}: {e}")
        return None


def _get_h3_cell_data(h3_index, resolution):
    """
    Get enriched H3 cell data including risk and metadata.
    Returns (risk_score, additional_data_dict).
    """
    try:
        import h3
        risk = get_risk_for_h3_cell(h3_index)
        
        # Get GeoJSON boundary
        geo = h3.cells_to_geo([h3_index])
        if not geo or 'coordinates' not in geo:
            return risk, {'boundary': None}
        
        # Find intersecting zones for additional data (without polygon for JSON)
        coords = geo['coordinates'][0]
        if len(coords) < 3:
            return risk, {'boundary': None}
        
        coords_closed = list(coords) + [coords[0]]
        from django.contrib.gis.geos import Polygon
        cell_polygon = Polygon(coords_closed, srid=4326)
        
        # Only get serializable fields
        zones = AlertZone.objects.filter(polygon__intersects=cell_polygon).values(
            'name', 'risk_score'
        )[:5]
        
        return risk, {
            'boundary': geo,
            'intersecting_zones': list(zones),
        }
    except Exception as e:
        logger.warning(f"Failed to get H3 cell data for {h3_index}: {e}")
        return 0.0, {}


def get_h3_cells_for_bbox(min_lat, min_lon, max_lat, max_lon, resolution=None, forecast=False, forecast_hours=24):
    """Return bounded map cells; unobserved areas never get a low-risk cell."""
    import math
    import h3
    from core.cache_keys import cache_key

    bounds = getattr(settings, 'DEFAULT_GEO_BOUNDS', None)
    if bounds and len(bounds) == 4:
        b_min_lon, b_min_lat, b_max_lon, b_max_lat = bounds
        min_lat, max_lat = max(min_lat, b_min_lat), min(max_lat, b_max_lat)
        min_lon, max_lon = max(min_lon, b_min_lon), min(max_lon, b_max_lon)
        if min_lat >= max_lat or min_lon >= max_lon:
            return []

    if resolution is None:
        span = max(max_lat - min_lat, max_lon - min_lon)
        resolution = 4 if span > 10 else 5 if span > 5 else 6 if span > 1 else 7
    # Reject before asking H3 to allocate a large polyfill. Coarse zoom retains zone polygons on the map.
    area_km2 = 6371.0 ** 2 * math.radians(max_lon - min_lon) * (
        math.sin(math.radians(max_lat)) - math.sin(math.radians(min_lat))
    )
    if area_km2 / h3.average_hexagon_area(resolution, unit='km^2') > 240:
        return []
    shape = h3.LatLngPoly([
        (min_lat, min_lon), (min_lat, max_lon),
        (max_lat, max_lon), (max_lat, min_lon),
    ])
    cells = h3.h3shape_to_cells(shape, resolution)
    if len(cells) > 200:
        return []

    result = []
    for index in cells:
        if forecast and forecast_hours > 0:
            payload = cache.get(cache_key('timeline-v2', index))
            if not payload or payload.get('forecast_status') != 'experimental':
                continue
            timeline = payload.get('timeline', [])
            if len(timeline) < forecast_hours:
                continue
            score = normalize_risk_score(timeline[forecast_hours - 1]['predicted_score'])
        else:
            score = get_risk_for_h3_cell(index)
            if not score:
                continue
        lat, lon = _cell_centroid(index)
        row = {
            'h3_index': index,
            'risk_score': round(score, 3),
            'risk_level': _get_risk_level_label(score),
            'centroid_lat': lat,
            'centroid_lon': lon,
        }
        if forecast and forecast_hours > 0:
            row['forecast_horizon_hours'] = forecast_hours
        result.append(row)
    return result


def _calculate_h3_risk(h3_index):
    """
    Calculate flood risk for an H3 cell by checking intersection with AlertZones.
    """
    try:
        import h3
        # Get the boundary polygon of the H3 cell using cells_to_geo
        geo = h3.cells_to_geo([h3_index])
        if not geo or 'coordinates' not in geo:
            return 0.0
        
        # Extract coordinates from the GeoJSON
        # cells_to_geo returns {'type': 'Polygon', 'coordinates': ((...),)}
        coords = geo['coordinates'][0]
        if len(coords) < 3:
            return 0.0
        
        # Close the ring for Django Polygon
        coords = list(coords) + [coords[0]]
        
        from django.contrib.gis.geos import Polygon
        cell_polygon = Polygon(coords, srid=4326)
        
        # Find all zones that intersect this cell
        intersecting_zones = AlertZone.objects.filter(polygon__intersects=cell_polygon)
        
        if not intersecting_zones.exists():
            return 0.0
        
        # Average the risk scores of intersecting zones
        total_risk = 0.0
        count = 0
        for zone in intersecting_zones:
            total_risk += normalize_risk_score(zone.risk_score)
            count += 1
        
        return normalize_risk_score(total_risk / count) if count > 0 else 0.0
    except Exception as e:
        logger.warning(f"Failed to calculate H3 risk for cell {h3_index}: {e}")
        return 0.0


def get_risk_for_route(route_geometry, resolution=None):
    """
    Calculate average flood risk for a route.
    
    Args:
        route_geometry: List of [lon, lat] coordinates or dicts
        resolution: H3 resolution (auto-detected if None)
    
    Returns:
        dict with risk metrics
    """
    if not route_geometry or len(route_geometry) < 2:
        return {'avg_risk': 0.0, 'max_risk': 0.0, 'cell_count': 0}
    
    try:
        import h3
    except ImportError:
        return {'avg_risk': 0.0, 'max_risk': 0.0, 'cell_count': 0, 'error': 'h3 not installed'}

    # Sample points along the route and get H3 cells
    h3_cells = set()
    for point in route_geometry:
        if isinstance(point, (list, tuple)) and len(point) >= 2:
            lon, lat = point[0], point[1]
        elif isinstance(point, dict):
            lat = point.get('lat', point.get('latitude'))
            lon = point.get('lng', point.get('lon', point.get('longitude')))
        else:
            continue
        
        if lat is None or lon is None:
            continue
        
        try:
            lat_f = float(lat)
            lon_f = float(lon)
            if resolution is None:
                resolution = _get_h3_resolution(lat_f, lon_f)
            h3_cell = h3.latlng_to_cell(lat_f, lon_f, resolution)
            h3_cells.add(h3_cell)
        except (ValueError, TypeError):
            continue
    
    if not h3_cells:
        return {'avg_risk': 0.0, 'max_risk': 0.0, 'cell_count': 0}
    
    # Get risk for each cell
    risks = [get_risk_for_h3_cell(cell) for cell in h3_cells]
    
    return {
        'avg_risk': round(sum(risks) / len(risks), 3) if risks else 0.0,
        'max_risk': round(max(risks), 3) if risks else 0.0,
        'cell_count': len(h3_cells),
        'resolution': resolution,
    }


def get_risk_label(risk_score):
    """Convert risk score to six-tier human-readable label."""
    if risk_score >= 0.95:
        return 'EXTREME'
    elif risk_score >= 0.85:
        return 'CRITICAL'
    elif risk_score >= 0.70:
        return 'HIGH'
    elif risk_score >= 0.40:
        return 'MODERATE'
    elif risk_score >= 0.20:
        return 'LOW'
    else:
        return 'SAFE'


def h3_index_to_geojson(h3_index):
    """Convert H3 index to GeoJSON polygon for map display."""
    try:
        import h3
        geo = h3.cells_to_geo([h3_index])
        if geo and 'coordinates' in geo:
            return geo
    except Exception:
        pass
    return None


def get_neighboring_cells(h3_index, k=1):
    """
    Get neighboring H3 cells for flood propagation analysis.
    Returns cells within k-ring of the given cell.
    """
    try:
        import h3
        neighbors = h3.grid_disk(h3_index, k)
        return [n for n in neighbors if n != h3_index]
    except Exception as e:
        logger.warning(f"Failed to get neighboring cells for {h3_index}: {e}")
        return []


def get_flood_propagation_cells(h3_index, max_distance_km=5):
    """
    Get cells that could be affected by flood from a source cell.
    Uses H3 grid distance for propagation modeling.
    """
    try:
        import h3
        # Use k-ring approximation (each cell is ~1-12km depending on resolution)
        k = max(1, int(max_distance_km / 1.5))  # Rough approximation
        return get_neighboring_cells(h3_index, k)
    except Exception as e:
        logger.warning(f"Failed flood propagation for {h3_index}: {e}")
        return []


def get_h3_cell_stats(h3_index, resolution=None):
    """
    Get comprehensive statistics for an H3 cell.
    Includes risk, neighboring cells, and flood propagation data.
    """
    try:
        import h3
    except ImportError:
        return None
    
    if resolution is None:
        # Infer resolution from cell
        resolution = h3.get_resolution(h3_index)
    
    # Get base cell data
    cell_data = {
        'h3_index': h3_index,
        'resolution': resolution,
        'neighbors': get_neighboring_cells(h3_index, k=2),
        'risk_score': get_risk_for_h3_cell(h3_index),
        'risk_level': _get_risk_level_label(get_risk_for_h3_cell(h3_index)),
    }
    
    # Get boundary
    geo = h3.cells_to_geo([h3_index])
    if geo and 'coordinates' in geo:
        cell_data['boundary'] = geo
    
    return cell_data
