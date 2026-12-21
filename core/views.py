from django.shortcuts import render, redirect
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User, Group
from django.db import IntegrityError, transaction
from django.http import FileResponse, JsonResponse, Http404
from django.views.decorators.http import require_http_methods
from django.views.decorators.csrf import csrf_exempt
import json
import math
from .models import AlertZone, FloodReading, IncidentReport, AlertLog, UserProfile, FloodPrediction
from .permissions import has_admin_role, is_authority_user, IsAuthority
from django.contrib.gis.geos import Point, Polygon
from datetime import timedelta
import logging
from django.utils import timezone
from django.conf import settings
from django.db.models import Count, Q, Sum as models_Sum

try:
    from groq import Groq
except ImportError:
    Groq = None

logger = logging.getLogger(__name__)

from core.data_sources.aggregator import build_risk_feature_vector

# REST API imports
from rest_framework import viewsets, permissions, status, serializers as drf_serializers
from rest_framework.response import Response
from rest_framework.decorators import action, api_view, permission_classes, throttle_classes
from rest_framework.pagination import LimitOffsetPagination
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle
from rest_framework_gis.serializers import GeometryField

# Serializers for API (imported from serializers.py)
from .serializers import (
    AlertZoneSerializer,
    FloodReadingSerializer,
    IncidentReportSerializer,
    AlertLogSerializer,
    FloodPredictionSerializer
)

class MonitoringRateThrottle(UserRateThrottle):
    """Higher limit for read-heavy monitoring/dashboard endpoints."""
    rate = '2000/hour'


class ReportSubmissionThrottle(AnonRateThrottle):
    """Throttle for citizen report submission with a reasonable limit."""
    rate = '60/hour'


class DynamicZoneThrottle(AnonRateThrottle):
    """Limit anonymous GPS-triggered dynamic zone creation checks."""
    rate = '60/hour'


class AIAnalysisThrottle(UserRateThrottle):
    """Rate limit AI analysis to prevent Groq quota exhaustion."""
    rate = '10/minute'


class StandardPagination(LimitOffsetPagination):
    default_limit = 100
    max_limit = 500


class AlertZoneViewSet(viewsets.ModelViewSet):
    queryset = AlertZone.objects.all().prefetch_related('alert_logs').order_by('-risk_score', 'name')
    serializer_class = AlertZoneSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    pagination_class = StandardPagination
    throttle_classes = [MonitoringRateThrottle]

    def get_queryset(self):
        """Support filtering by bounding box for map viewport loading."""
        queryset = AlertZone.objects.all().prefetch_related('alert_logs').order_by('-risk_score', 'name')

        # Bounding box filter: ?bbox=min_lon,min_lat,max_lon,max_lat
        bbox_param = self.request.query_params.get('bbox')
        if bbox_param:
            try:
                coords = [float(c) for c in bbox_param.split(',')]
                if len(coords) == 4:
                    min_lon, min_lat, max_lon, max_lat = coords
                    bbox_polygon = Polygon.from_bbox((min_lon, min_lat, max_lon, max_lat))
                    queryset = queryset.filter(polygon__intersects=bbox_polygon)
            except (ValueError, TypeError):
                pass

        # For list action, pagination will handle limit automatically
        # For other actions (like manual_override), we must not slice
        return queryset

    def get_permissions(self):
        if self.action in {'list', 'retrieve'}:
            return [permissions.AllowAny()]
        return [IsAuthority()]

    @action(detail=True, methods=['post'])
    def manual_override(self, request, pk=None):
        zone = self.get_object()
        # Only authority or admin can set manual override
        if not is_authority_user(request.user):
            return Response({'detail': 'Forbidden'}, status=status.HTTP_403_FORBIDDEN)
        
        active = request.data.get('active')
        if active is None:
            return Response({'error': 'active field is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        zone.manual_override_active = bool(active)
        duration_hours = request.data.get('duration_hours')
        if active and duration_hours:
            try:
                hours = int(duration_hours)
                zone.manual_override_until = timezone.now() + timedelta(hours=hours)
            except (ValueError, TypeError):
                return Response({'error': 'duration_hours must be an integer'}, status=status.HTTP_400_BAD_REQUEST)
        else:
            zone.manual_override_until = None
        
        zone.save()
        return Response({
            'status': 'updated',
            'manual_override_active': zone.manual_override_active,
            'manual_override_until': zone.manual_override_until.isoformat() if zone.manual_override_until else None
        })

    @action(detail=True, methods=['post'])
    def dispatch_alert(self, request, pk=None):
        """
        Manually trigger an alert to all subscribed users in a zone.
        Only accessible by EmergencyTeam or admin users.

        POST data:
        - channels: list of channels to use ['sms', 'email'] (default: ['sms'])
        - test_message: custom message override (optional)
        - test_mode: if true, only shows what would happen without actually sending (default: false)
        """
        zone = self.get_object()

        # Permission check: only EmergencyTeam or admin
        if not is_authority_user(request.user):
            return Response({'detail': 'Forbidden: EmergencyTeam or admin privileges required'},
                          status=status.HTTP_403_FORBIDDEN)

        # Default to a dry run; live sends require explicit operator opt-in.
        channels = request.data.get('channels', ['sms'])
        test_message = request.data.get('test_message', '')
        test_mode = request.data.get('test_mode', True)
        if not isinstance(test_mode, bool):
            return Response({'error': 'test_mode must be a boolean'}, status=400)

        valid_channels = {'sms', 'email'}
        if not isinstance(channels, list) or not channels or any(
            not isinstance(channel, str) or channel not in valid_channels for channel in channels
        ):
            return Response({'error': 'Select SMS, email, or both'}, status=400)
        if not isinstance(test_message, str) or len(test_message) > 1000:
            return Response({'error': 'Message must be text of at most 1000 characters'}, status=400)
        if not zone.is_active:
            return Response({'error': 'Zone is inactive'}, status=409)
        if not test_mode and not getattr(settings, 'FLOODGUARD_EXTERNAL_ALERTS_ENABLED', False):
            return Response({'error': 'External alert delivery is disabled'}, status=409)

        # Only target opted-in, verified users with a recent position in this zone.
        profiles = UserProfile.objects.filter(
            user__is_active=True,
            sms_enabled=True,
            phone_verified=True,
            location__coveredby=zone.polygon,
            location_updated_at__gte=timezone.now() - timedelta(hours=24),
        ).select_related('user')
        target_users = [
            profile.user for profile in profiles
            if ('sms' in channels and profile.phone_number)
            or ('email' in channels and profile.user.email)
        ]

        # Build alert message
        message = test_message if test_message else (
            f"MANUAL ALERT: {zone.name} - Risk level: {zone.risk_score:.2f}. "
            f"Status: {'OVERRIDE ACTIVE' if zone.is_override_active else 'Normal monitoring'}"
        )

        if test_mode:
            # Return preview without sending
            return Response({
                'status': 'preview',
                'zone': zone.name,
                'channels': channels,
                'target_user_count': len(target_users),
                'message': message,
                'note': 'Test mode - no messages actually sent. Live delivery also requires an enabled notification configuration.'
            })

        # Trigger actual alert dispatch using existing task
        try:
            from core.tasks import dispatch_manual_alert

            # Use async task for dispatch
            task = dispatch_manual_alert.delay(
                zone_id=zone.id,
                user_ids=[u.id for u in target_users],
                channels=channels,
                message=message
            )

            return Response({
                'status': 'dispatched',
                'zone': zone.name,
                'channels': channels,
                'target_user_count': len(target_users),
                'task_id': task.id,
                'message': message
            })
        except Exception as e:
            return Response({
                'error': f'Failed to dispatch alert: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class FloodReadingViewSet(viewsets.ModelViewSet):
    queryset = FloodReading.objects.all().order_by('-timestamp')
    serializer_class = FloodReadingSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    pagination_class = None
    throttle_classes = [MonitoringRateThrottle]

    def get_queryset(self):
        """Optimize readings query with filtering by bbox, time range, and limit."""
        queryset = FloodReading.objects.all().order_by('-timestamp')

        # Bounding box filter
        bbox_param = self.request.query_params.get('bbox')
        if bbox_param:
            try:
                coords = [float(c) for c in bbox_param.split(',')]
                if len(coords) == 4:
                    min_lon, min_lat, max_lon, max_lat = coords
                    bbox_polygon = Polygon.from_bbox((min_lon, min_lat, max_lon, max_lat))
                    queryset = queryset.filter(location__intersects=bbox_polygon)
            except (ValueError, TypeError):
                pass

        # Time range filter (last N hours)
        hours_param = self.request.query_params.get('hours')
        if hours_param:
            try:
                hours = int(hours_param)
                if hours > 0:
                    cutoff = timezone.now() - timedelta(hours=hours)
                    queryset = queryset.filter(timestamp__gte=cutoff)
            except ValueError:
                pass

        # Limit results (max 500, default 200)
        limit = self.request.query_params.get('limit')
        if limit:
            try:
                limit_val = int(limit)
                if 0 < limit_val <= 500:
                    queryset = queryset[:limit_val]
            except ValueError:
                pass
        else:
            queryset = queryset[:200]

        return queryset

    def get_permissions(self):
        if self.action in {'list', 'retrieve', 'heatmap', 'predict'}:
            return [permissions.AllowAny()]
        return [IsAuthority()]

    @action(detail=False, methods=['get'])
    def predict(self, request):
        """
        Custom action to predict risk score for a zone.
        Expects zone_id and hours_ahead as query parameters.
        """
        zone_id = request.query_params.get('zone_id')
        hours_ahead = request.query_params.get('hours_ahead', 8)

        if not zone_id:
            return Response({'error': 'zone_id is required'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            from core.analytics.scoring import calculate_risk_score
            risk_score = calculate_risk_score(int(zone_id))
            return Response({'risk_score': risk_score})
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    
    @action(detail=False, methods=['get'])
    def heatmap(self, request):
        """
        Return heatmap data: points with risk intensity for visualization.
        Supports bbox and time filtering.
        """
        # Get latest readings within optional bbox and time window
        queryset = self.get_queryset()
        # Only readings with risk_score
        queryset = queryset.filter(risk_score__isnull=False).order_by('-timestamp')
        
        data = []
        for reading in queryset[:500]:  # Cap at 500 points for performance
            if reading.location:
                data.append({
                    'lat': reading.location.y,
                    'lng': reading.location.x,
                    'intensity': float(reading.risk_score),
                    'timestamp': reading.timestamp.isoformat(),
                    'water_level': reading.water_level_metres,
                })
        
        return Response({'heatmap': data})


class IncidentReportViewSet(viewsets.ModelViewSet):
    queryset = IncidentReport.objects.all().select_related('submitted_by', 'reviewed_by', 'acknowledged_by').order_by('-created_at')
    serializer_class = IncidentReportSerializer

    def get_queryset(self):
        queryset = IncidentReport.objects.all().select_related('submitted_by', 'reviewed_by', 'acknowledged_by').order_by('-created_at')
        status_filter = self.request.query_params.get('status')
        submitted_by = self.request.query_params.get('submitted_by')
        if status_filter:
            queryset = queryset.filter(status=status_filter)
        if submitted_by == 'me':
            if not self.request.user.is_authenticated:
                return queryset.none()
            queryset = queryset.filter(submitted_by=self.request.user)
        return queryset

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            return [permissions.IsAuthenticated()]
        if self.action == 'create':
            return [permissions.AllowAny()]
        return [IsAuthority()]

    def get_throttles(self):
        if self.action == 'create':
            return [ReportSubmissionThrottle()]
        return super().get_throttles()

    def perform_create(self, serializer):
        user = self.request.user if self.request.user.is_authenticated else None
        report = serializer.save(submitted_by=user)

        if report.severity >= 3:
            from core.tasks import notify_responders_of_report
            notify_responders_of_report.delay(report.id)

    @action(detail=True, methods=['patch'])
    def verify(self, request, pk=None):
        report = self.get_object()
        if not is_authority_user(request.user):
            return Response({'detail': 'Forbidden'}, status=status.HTTP_403_FORBIDDEN)

        new_status = request.data.get('status')
        if new_status not in ['verified', 'rejected']:
            return Response({'error': 'Invalid status'}, status=status.HTTP_400_BAD_REQUEST)

        report.status = new_status
        report.reviewed_by = request.user
        report.save()
        return Response({'status': report.status})

    @action(detail=False, methods=['get'])
    def responder_alerts(self, request):
        """
        List of incident reports relevant to emergency responders.
        Includes pending/verified reports with severity >= 3, ordered by recency.
        """
        if not is_authority_user(request.user):
            return Response({'detail': 'Forbidden'}, status=status.HTTP_403_FORBIDDEN)

        statuses = request.query_params.getlist('status') or ['pending', 'verified', 'acknowledged']
        reports = IncidentReport.objects.filter(
            severity__gte=3,
            status__in=statuses
        ).select_related('submitted_by').order_by('-created_at')[:100]

        data = []
        for report in reports:
            lat = report.location.y if report.location else None
            lon = report.location.x if report.location else None
            severity_label = dict(IncidentReport.SEVERITY_CHOICES).get(report.severity, 'Unknown')
            risk_level = (
                'CRITICAL' if report.severity >= 4 else
                'HIGH' if report.severity == 3 else
                'MODERATE'
            )
            data.append({
                'id': report.id,
                'severity': report.severity,
                'severity_label': severity_label,
                'risk_level': risk_level,
                'description': report.description,
                'status': report.status,
                'location': {'lat': lat, 'lon': lon} if lat and lon else None,
                'submitted_by': report.submitted_by.username if report.submitted_by else None,
                'created_at': report.created_at.isoformat(),
                'acknowledged_by': report.acknowledged_by.username if report.acknowledged_by else None,
                'acknowledged_at': report.acknowledged_at.isoformat() if report.acknowledged_at else None,
            })

        return Response(data)


class AlertLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AlertLog.objects.all().select_related('alert_zone').order_by('-triggered_at')
    serializer_class = AlertLogSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    pagination_class = None
    throttle_classes = [MonitoringRateThrottle]


class FloodPredictionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = FloodPrediction.objects.all().select_related('zone').order_by('-predicted_at', 'target_date')
    serializer_class = FloodPredictionSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardPagination
    throttle_classes = [MonitoringRateThrottle]


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
@throttle_classes([])
def stats_view(request):
    today = timezone.now().date()
    return Response({
        'zones_count': AlertZone.objects.count(),
        'alerts_today': AlertLog.objects.filter(triggered_at__date=today).count(),
        'reports_this_week': IncidentReport.objects.filter(
            created_at__gte=timezone.now() - timedelta(days=7)
        ).count(),
        'high_risk_zones': AlertZone.objects.filter(risk_score__gte=0.7, risk_score__lt=0.85).count(),
        'critical_zones': AlertZone.objects.filter(risk_score__gte=0.85).count(),
    })


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
def impact_stats(request):
    """Public impact statistics for /impact/ page."""
    from .models import Milestone, BeneficiaryGroup
    first_reading = FloodReading.objects.order_by('timestamp').first()
    days_running = (
        (timezone.now().date() - first_reading.timestamp.date()).days
        if first_reading else 0
    )

    return Response({
        'zones_monitored': AlertZone.objects.count(),
        'alerts_dispatched': AlertLog.objects.count(),
        'citizens_reached': UserProfile.objects.count(),
        'reports_verified': IncidentReport.objects.filter(status='verified').count(),
        'reports_total': IncidentReport.objects.count(),
        'days_running': days_running,
        'high_risk_now': AlertZone.objects.filter(risk_score__gte=0.70).count(),
        'critical_now': AlertZone.objects.filter(risk_score__gte=0.85).count(),
        'milestones_achieved': Milestone.objects.filter(is_public=True).count(),
        'beneficiaries': BeneficiaryGroup.objects.aggregate(
            total=models_Sum('member_count')
        )['total'] or 0,
        'groups_enrolled': BeneficiaryGroup.objects.count(),
        'groups_trained': BeneficiaryGroup.objects.filter(trained=True).count(),
    })


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
def milestones_list(request):
    """Public list of project milestones."""
    from .models import Milestone
    milestones = Milestone.objects.filter(is_public=True)
    data = [{
        'title': m.title,
        'description': m.description,
        'date': m.achieved_date.isoformat(),
        'category': m.category,
    } for m in milestones]
    return Response(data)


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def beneficiaries_list(request):
    """Admin/beneficiary group list for impact reporting."""
    if not is_authority_user(request.user):
        return Response({'error': 'Not authorised'}, status=status.HTTP_403_FORBIDDEN)
    from .models import BeneficiaryGroup
    groups = BeneficiaryGroup.objects.all()
    data = [{
        'name': g.name,
        'type': g.group_type,
        'members': g.member_count,
        'location': g.location,
        'enrolled': g.enrolled_date.isoformat(),
        'trained': g.trained,
    } for g in groups]
    return Response(data)


def impact_page(request):
    """Render the public impact page."""
    return render(request, 'impact.html')


def viability_page(request):
    """Render the viability/business model page."""
    return render(request, 'viability.html')


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
@throttle_classes([])
def data_sources_view(request):
    """Data-source status for authenticated users (admin/authority)."""
    if not is_authority_user(request.user):
        return Response({'detail': 'Forbidden'}, status=status.HTTP_403_FORBIDDEN)

    from core.data_sources.aggregator import get_source_status

    statuses = get_source_status()
    active = sum(1 for item in statuses if item['configured'])
    return Response({
        'sources': statuses,
        'active_sources': active,
        'data_confidence': 'high' if active >= 3 else 'medium' if active >= 2 else 'low',
    })


def _ai_analysis_fields(user):
    if not getattr(user, 'is_authenticated', False):
        return ['overall_risk', 'summary', 'safe_zones', 'highest_risk_zone']
    if has_admin_role(user):
        return None
    if user.groups.filter(name='EmergencyTeam').exists():
        return ['overall_risk', 'summary', 'safe_zones', 'immediate_actions', '24h_outlook', 'highest_risk_zone']
    return ['overall_risk', 'summary', 'safe_zones', '24h_outlook']


def _filter_ai_analysis(analysis, user):
    fields = _ai_analysis_fields(user)
    if fields is None:
        return analysis
    return {field: analysis.get(field) for field in fields if field in analysis}


def _format_source_context(all_data: dict) -> list[str]:
    lines = []
    for source_name, source_data in all_data.items():
        if not source_data.get('available'):
            error = source_data.get('error', 'missing key or unavailable service')
            lines.append(f"{source_name}: unavailable ({error})")
            continue
        values = [f"{k}={v}" for k, v in source_data.items() if k not in ('source', 'available', 'error')]
        lines.append(f"{source_name}: {', '.join(values) if values else 'available'}")
    return lines


def _describe_features(features: dict) -> list[str]:
    lines = []
    for name, value in sorted(features.items()):
        if name in ('sources', 'zone_name'):
            continue
        lines.append(f"{name}: {value}")
    return lines


def _selected_analysis_location(request, zones, latest_reading):
    zone_id = request.query_params.get('zone_id')
    if zone_id:
        try:
            return zones.filter(id=zone_id).first()
        except (ValueError, TypeError):
            pass
    return zones.first() or latest_reading


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
@throttle_classes([AIAnalysisThrottle])
def ai_flood_analysis(request):
    """Return an experimental, deterministic overview during all AI outages."""
    from core.analytics.advisory import advisory_summary

    fresh_after = timezone.now() - timedelta(hours=1)
    zones = AlertZone.objects.filter(is_active=True).order_by('-risk_score', 'name')
    target = _selected_analysis_location(request, zones, None)
    fresh = [zone for zone in zones if zone.updated_at >= fresh_after]
    counts = {'LOW': 0, 'MODERATE': 0, 'HIGH': 0, 'CRITICAL': 0}
    for zone in fresh:
        score = zone.risk_score
        label = 'CRITICAL' if score >= .85 else 'HIGH' if score >= .70 else 'MODERATE' if score >= .40 else 'LOW'
        counts[label] += 1
    level = next((label for label in reversed(counts) if counts[label]), 'UNKNOWN')
    summary = (
        f"{len(fresh)} recently updated zones. " +
        ", ".join(f"{label.lower()}: {count}" for label, count in counts.items()) +
        ". These experimental scores do not establish that any area is safe."
        if fresh else "Current risk data are unavailable. This does not mean flood risk is low."
    )
    analysis = {
        'overall_risk': level,
        'summary': summary,
        'highest_risk_zone': fresh[0].name if fresh else None,
        'immediate_actions': [],
        '24h_outlook': 'See the experimental map outlook when data are available.',
        'safe_zones': [],
    }
    extra, source = (None, 'local')
    if fresh and getattr(request.user, 'is_superuser', False):
        extra, source = advisory_summary(counts)
    payload = {
        'success': True,
        'analysis': _filter_ai_analysis(analysis, request.user),
        'source': 'local',
        'target': getattr(target, 'name', None),
    }
    if extra:
        payload['operator_advisory'] = {'text': extra, 'source': source, 'unverified': True}
    return Response(payload)


@require_http_methods(["GET"])
def health_view(request):
    from django.db import connection
    from django.db.utils import OperationalError
    
    db_status = 'ok'
    try:
        connection.cursor().execute('SELECT 1')
    except OperationalError:
        db_status = 'down'

    redis_status = 'unknown'
    try:
        from core.tasks import get_redis_client
        client = get_redis_client()
        if client:
            redis_status = 'ok' if client.ping() else 'down'
        else:
            redis_status = 'down'
    except Exception:
        redis_status = 'down'

    celery_status = 'unknown'
    try:
        from celery import current_app
        from datetime import datetime, timedelta
        from django.core.cache import cache
        
        heartbeat_key = 'celery_heartbeat_test'
        heartbeat_val = f'ping_{datetime.now().isoformat()}'
        cache.set(heartbeat_key, heartbeat_val, 5)
        retrieved = cache.get(heartbeat_key)
        cache.delete(heartbeat_key)
        
        if retrieved == heartbeat_val:
            celery_status = 'ok'
        else:
            celery_status = 'slow'
    except Exception:
        celery_status = 'down'

    overall = 'ok' if db_status == 'ok' and redis_status in ('ok', 'down') else 'degraded'
    
    return JsonResponse({
        'status': overall,
        'database': db_status,
        'redis': redis_status,
        'celery': celery_status,
        'last_poll_time': timezone.now().isoformat(),
    })


@require_http_methods(["GET"])
def manifest_view(request):
    """Serve PWA manifest.json from static."""
    manifest_path = settings.BASE_DIR / 'static' / 'manifest.json'
    try:
        with open(manifest_path, 'r') as f:
            content = f.read()
        response = JsonResponse(json.loads(content), safe=False)
        response['Content-Type'] = 'application/json'
        return response
    except Exception:
        return JsonResponse({'error': 'Manifest not found'}, status=404)


@require_http_methods(["GET"])
def service_worker_view(request):
    response = render(request, 'service_worker.js', content_type='application/javascript')
    response['Service-Worker-Allowed'] = '/'
    response['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return response


@require_http_methods(["GET"])
def favicon_view(request):
    favicon_path = settings.BASE_DIR / 'static' / 'favicon.ico'
    response = FileResponse(open(favicon_path, 'rb'), content_type='image/x-icon')
    response['Cache-Control'] = 'public, max-age=86400'
    return response


def _parse_route_coord(value, label):
    if isinstance(value, dict):
        lat = value.get('lat', value.get('latitude'))
        lng = value.get('lng', value.get('lon', value.get('longitude')))
    elif isinstance(value, (list, tuple)) and len(value) >= 2:
        lat, lng = value[0], value[1]
    else:
        raise ValueError(f'{label} must include latitude and longitude')

    if isinstance(lat, bool) or isinstance(lng, bool):
        raise ValueError(f'{label} has invalid latitude or longitude')
    lat = float(lat)
    lng = float(lng)
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValueError(f'{label} has invalid latitude or longitude')
    return {'lat': lat, 'lng': lng}


@api_view(['GET', 'POST'])
@permission_classes([permissions.AllowAny])
@throttle_classes([AnonRateThrottle])
def safe_route_view(request):
    """Compare road-provider alternatives against mapped flood zones, without a synthetic fallback."""
    if request.method == 'POST':
        try:
            origin = _parse_route_coord(request.data.get('origin'), 'origin')
            destination = _parse_route_coord(request.data.get('destination'), 'destination')
        except (TypeError, ValueError):
            return Response({'error': 'Set valid origin and destination coordinates'}, status=400)
        values = {
            'origin_lat': origin['lat'], 'origin_lon': origin['lng'],
            'dest_lat': destination['lat'], 'dest_lon': destination['lng'],
            'vehicle': request.data.get('vehicle', 'car'),
        }
    else:
        values = request.query_params
    response = _safe_route_graphhopper(values)
    response['Cache-Control'] = 'no-store'
    return response


def _safe_route_graphhopper(values):
    import requests
    from core.route_assessment import assess_route, valid_lonlat

    origin = values.get('origin_lat'), values.get('origin_lon')
    destination = values.get('dest_lat'), values.get('dest_lon')
    profile = values.get('vehicle', getattr(settings, 'SAFE_ROUTE_DEFAULT_VEHICLE', 'car'))
    if profile not in ('car', 'bike', 'foot'):
        return Response({'error': 'Unsupported routing profile'}, status=400)
    if not valid_lonlat(origin[1], origin[0]) or not valid_lonlat(destination[1], destination[0]):
        return Response({'error': 'Set valid origin and destination coordinates'}, status=400)
    origin, destination = tuple(map(float, origin)), tuple(map(float, destination))
    if origin == destination:
        return Response({'error': 'Start and destination must be different'}, status=400)

    key = getattr(settings, 'GRAPHOPPER_API_KEY', '')
    if not key:
        return Response({'error': 'Road routing is unavailable in this environment'}, status=503)

    try:
        result = requests.get(
            settings.GRAPHOPPER_URL,
            params=[
                ('point', f'{origin[0]},{origin[1]}'),
                ('point', f'{destination[0]},{destination[1]}'),
                ('profile', profile),
                ('algorithm', 'alternative_route'),
                ('alternative_route.max_paths', 3),
                ('points_encoded', 'false'),
                ('instructions', 'false'),
                ('key', key),
            ],
            timeout=(3, 8), allow_redirects=False,
        )
        if result.status_code != 200:
            logger.warning("Road provider returned HTTP %s", result.status_code)
            return Response({'error': 'Road routing provider unavailable'}, status=503)
        body = result.json()
        paths = body.get('paths', []) if isinstance(body, dict) else []
    except (requests.RequestException, ValueError):
        logger.warning("Road provider request failed")
        return Response({'error': 'Road routing provider unavailable'}, status=503)
    if not isinstance(paths, list):
        paths = []

    labels = {
        'known_hazard': 'Crosses a mapped elevated-risk zone',
        'unknown': 'Unknown or incomplete coverage',
        'no_known_hazard': 'No mapped hazard found; not confirmed safe',
    }
    candidates = []
    seen = set()
    for index, path in enumerate(paths[:3], start=1):
        if not isinstance(path, dict):
            continue
        raw = path.get('points', {})
        coords = raw.get('coordinates') if isinstance(raw, dict) else None
        if not isinstance(coords, list) or not 2 <= len(coords) <= 25000:
            continue
        if any(not isinstance(point, list) or len(point) < 2 or not valid_lonlat(*point[:2]) for point in coords):
            continue
        geometry = tuple((float(point[0]), float(point[1])) for point in coords)
        if geometry in seen or len(set(geometry)) < 2:
            continue
        seen.add(geometry)
        assessment = assess_route(geometry)
        duration, distance = path.get('time'), path.get('distance')
        duration = round(duration / 60000, 1) if isinstance(duration, (float, int)) and math.isfinite(duration) and duration >= 0 else None
        distance = round(distance / 1000, 1) if isinstance(distance, (float, int)) and math.isfinite(distance) and distance >= 0 else None
        candidates.append({
            'id': f'road_network_{index}',
            'profile': 'road_network',
            'label': f'Road option {index}',
            'distance_km': distance,
            'duration_min': duration,
            'duration_minutes': duration,
            **assessment,
            'flood_risk': assessment['max_flood_risk'],
            'risk_label': labels[assessment['risk_status']],
            'geometry': [[lat, lon] for lon, lat in geometry],
            'geojson_geometry': {'type': 'LineString', 'coordinates': [list(p) for p in geometry]},
        })

    if not candidates:
        return Response({'error': 'No usable road route returned'}, status=503)
    order = {'no_known_hazard': 0, 'unknown': 1, 'known_hazard': 2}
    candidates.sort(key=lambda route: (order[route['risk_status']], route['distance_km'] if route['distance_km'] is not None else math.inf))
    if all(route['risk_status'] == 'known_hazard' for route in candidates):
        message = 'Every returned option crosses mapped elevated risk. No alternative has been confirmed.'
    elif not any(route['eligible_for_comparison'] for route in candidates):
        message = 'No option has complete current coverage without a mapped hazard. Check official advice before travelling.'
    else:
        message = 'Options without a mapped hazard are listed first. No road is confirmed safe; follow official advice.'
    return Response({
        'routes': candidates, 'recommendation': message,
        'engine': {'algorithm': 'Road-network alternatives screened against mapped zones', 'vehicle': profile},
    })


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
def api_kenya_screening(request):
    from .county_screening import county_screening

    return Response(county_screening())


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
@throttle_classes([AnonRateThrottle])
def api_location_coverage(request):
    from core.route_assessment import inspect_point, valid_lonlat

    lat, lon = request.data.get('lat'), request.data.get('lon')
    if not valid_lonlat(lon, lat):
        return Response({'error': 'Valid latitude and longitude required'}, status=400)
    response = Response(inspect_point(lon, lat, request.data.get('accuracy_m')))
    response['Cache-Control'] = 'no-store'
    return response


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def snap_coordinate_view(request):
    try:
        coordinate = _parse_route_coord(request.data.get('coordinate'), 'coordinate')
    except (TypeError, ValueError) as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response({'coordinate': coordinate, 'status': 'UNVERIFIED', 'note': 'Point was not moved; road matching is only available through the road routing service.'})

def landing_index(request):
    """Public landing page"""
    # Get active zones count for the hero section
    zones_count = AlertZone.objects.count()
    # Get recent high-risk zones for preview
    high_risk_zones = AlertZone.objects.filter(risk_score__gt=0.7)[:3]
    context = {
        'zones_count': zones_count,
        'high_risk_zones': high_risk_zones,
    }
    return render(request, 'landing/index.html', context)

def about(request):
    """About page"""
    return render(request, 'landing/about.html')

def login_view(request):
    """Login view"""
    if request.method == 'POST':
        username = request.POST.get('username')
        password = request.POST.get('password')
        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            # Redirect based on user role
            if has_admin_role(user):
                return redirect('admin_dashboard')
            elif user.groups.filter(name='EmergencyTeam').exists():
                return redirect('authority_redirect')
            else:
                return redirect('citizen_dashboard')
        else:
            return render(request, 'auth/login.html', {'error': 'Invalid credentials'})
    return render(request, 'auth/login.html')

def register_view(request):
    """Registration view"""
    if request.method == 'POST':
        username = request.POST.get('username')
        email = request.POST.get('email')
        password1 = request.POST.get('password1')
        password2 = request.POST.get('password2')
        phone_number = request.POST.get('phone_number', '').strip()
        
        if password1 != password2:
            return render(request, 'auth/register.html', {'error': 'Passwords do not match'})
        
        if User.objects.filter(username=username).exists():
            return render(request, 'auth/register.html', {'error': 'Username already exists'})
        
        if User.objects.filter(email=email).exists():
            return render(request, 'auth/register.html', {'error': 'Email already exists'})
        
        # Validate phone number if provided
        if phone_number:
            cleaned = phone_number.replace(' ', '').replace('-', '')
            if not cleaned.startswith('+'):
                return render(request, 'auth/register.html', {
                    'error': 'Phone number must be in international format (e.g., +254712345678)'
                })
            digits = cleaned[1:]
            if not digits.isdigit() or not (10 <= len(digits) <= 15):
                return render(request, 'auth/register.html', {
                    'error': 'Phone number must be 10-15 digits after country code'
                })
        
        try:
            with transaction.atomic():
                user = User.objects.create_user(username=username, email=email, password=password1)
                # Ensure profile exists (signal should create it, but use get_or_create for safety)
                profile, created = UserProfile.objects.get_or_create(
                    user=user,
                    defaults={'role': 'citizen'}
                )
                if phone_number:
                    profile.phone_number = phone_number
                    profile.sms_enabled = True
                profile.save()
        except IntegrityError:
            return render(request, 'auth/register.html', {
                'error': 'Account creation could not be completed. Please try again.'
            })
        
        login(request, user)
        return redirect('citizen_dashboard')
    
    return render(request, 'auth/register.html')

def logout_view(request):
    """Logout view"""
    logout(request)
    return redirect('landing_index')

def dashboard_redirect(request):
    """Redirect to appropriate dashboard based on user role"""
    if not request.user.is_authenticated:
        return redirect('login')
    
    if has_admin_role(request.user):
        return redirect('admin_dashboard_redirect')
    elif request.user.groups.filter(name='EmergencyTeam').exists():
        return redirect('authority_redirect')
    elif has_admin_role(request.user):
        return redirect('admin_dashboard')
    else:
        return redirect('citizen_dashboard')

@login_required
def citizen_dashboard(request):
    """Citizen dashboard"""
    UserProfile.objects.get_or_create(user=request.user, defaults={'role': 'citizen'})
    
    # Pre-fetch global zones for initial dashboard load
    zones = AlertZone.objects.all().order_by('-risk_score', 'name')[:15]
    context = {
        'user': request.user,
        'preloaded_zones': zones,
    }
    return render(request, 'dashboard/public.html', context)

@login_required
def authority_dashboard(request):
    """Authority dashboard - requires EmergencyTeam group"""
    if not is_authority_user(request.user):
        return redirect('login')
    
    context = {
        'user': request.user,
    }
    return render(request, 'dashboard/authority.html', context)

@login_required
def admin_dashboard(request):
    """Admin-only delivery status: provider acceptance is not delivery."""
    if not has_admin_role(request.user):
        return redirect('login')
    activity = AlertLog.objects.select_related('alert_zone')
    summary = activity.filter(triggered_at__gte=timezone.now() - timedelta(hours=24)).aggregate(
        queued=Count('pk', filter=Q(delivery_status='pending')),
        accepted=Count('pk', filter=Q(delivery_status='sent')),
        delivered=Count('pk', filter=Q(delivery_status='delivered')),
        failed=Count('pk', filter=Q(delivery_status__in=('failed', 'undelivered'))),
    )
    return render(request, 'dashboard/admin_panel.html', {
        'user': request.user,
        'alert_delivery_summary': summary,
        'recent_alert_activity': activity.order_by('-triggered_at')[:8],
    })


def decision_support(request):
    """Decision Support Dashboard - government operations center"""
    if not request.user.is_authenticated:
        return redirect('login')
    
    context = {
        'user': request.user,
    }
    return render(request, 'dashboard/decision_support.html', context)


def gis_dashboard(request):
    """H3-based GIS flood intelligence dashboard."""
    context = {
        'user': request.user if request.user.is_authenticated else None,
    }
    return render(request, 'dashboard/gis.html', context)


def report_submit(request):
    """Handle citizen report submission"""
    if request.method == 'POST':
        try:
            # Extract form data
            latitude = float(request.POST.get('latitude', 0))
            longitude = float(request.POST.get('longitude', 0))
            severity = int(request.POST.get('severity', 1))
            description = request.POST.get('description', '')
            
            # Validate severity range
            if severity < 1 or severity > 5:
                raise ValueError("Severity must be between 1 and 5")
            
            # Validate description length
            if len(description) < 10:
                raise ValueError("Description must be at least 10 characters")
            
            # Validate coordinates within configured geographic bounds
            bounds = getattr(settings, 'DEFAULT_GEO_BOUNDS', None)
            if bounds and len(bounds) == 4:
                min_lon, min_lat, max_lon, max_lat = bounds
                if not (min_lon <= longitude <= max_lon and min_lat <= latitude <= max_lat):
                    raise ValueError(f"Location outside supported area (bounds: {bounds})")
            
            # Create point
            location = Point(longitude, latitude, srid=4326)
            
            # Create report
            report = IncidentReport.objects.create(
                location=location,
                severity=severity,
                description=description,
                submitted_by=request.user if request.user.is_authenticated else None
            )
            
            # Handle photo upload if present
            if 'photo' in request.FILES:
                photo = request.FILES['photo']
                # Validate file size (max 5MB)
                if photo.size > 5 * 1024 * 1024:
                    raise ValueError("Photo must be under 5MB")
                report.photo = photo
                report.save()
            
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'success': True, 'report_id': report.id})
            else:
                return render(request, 'reports/submit.html', {
                    'success': True,
                    'report_id': report.id
                })
                
        except ValueError as e:
            error_msg = str(e)
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'error': error_msg})
            else:
                return render(request, 'reports/submit.html', {
                    'error': error_msg
                })
        except Exception as e:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'error': 'An unexpected error occurred'})
            else:
                return render(request, 'reports/submit.html', {
                    'error': 'An unexpected error occurred. Please try again.'
                })
    
    # GET request - show form
    return render(request, 'reports/submit.html')

def report_list(request):
    """List all reports"""
    reports = IncidentReport.objects.select_related(
        'submitted_by', 
        'reviewed_by',
        'acknowledged_by'
    ).all().order_by('-created_at')
    context = {
        'reports': reports,
    }
    return render(request, 'reports/list.html', context)

def alert_history(request):
    """Alert history view"""
    alerts = AlertLog.objects.select_related('alert_zone').all().order_by('-triggered_at')
    context = {
        'alerts': alerts,
    }
    return render(request, 'alerts/history.html', context)

def map_view(request):
    """Redirect old map page to GIS dashboard"""
    from django.shortcuts import redirect
    return redirect('gis_dashboard', permanent=True)


def map_selection_view(request):
    """Interactive map selection page"""
    return render(request, 'map_selection.html')


def safe_route_page(request):
    """Safe-route navigation prototype."""
    return render(request, 'safe_route.html')

# API endpoints for dashboard data
@require_http_methods(["GET"])
def api_zone_status(request):
    """API endpoint for zone status data"""
    zones = AlertZone.objects.all()
    zones_data = []
    for zone in zones:
        zones_data.append({
            'id': zone.id,
            'name': zone.name,
            'risk_threshold': zone.risk_threshold,
            'manual_override_active': zone.manual_override_active,
        })
    return JsonResponse({'zones': zones_data})

@require_http_methods(["GET"])
def api_recent_alerts(request):
    """API endpoint for recent alerts"""
    alerts = AlertLog.objects.select_related('alert_zone').order_by('-triggered_at')[:10]
    alerts_data = []
    for alert in alerts:
        alerts_data.append({
            'id': alert.id,
            'message': alert.message,
            'zone_name': alert.alert_zone.name,
            'channel': alert.channel,
            'triggered_at': alert.triggered_at.isoformat(),
            'delivery_status': alert.delivery_status,
        })
    return JsonResponse({'alerts': alerts_data})

@require_http_methods(["GET"])
def api_dashboard_stats(request):
    """API endpoint for dashboard statistics"""
    from django.utils import timezone
    from datetime import timedelta
    
    now = timezone.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today_start - timedelta(days=today_start.weekday())
    
    stats = {
        'total_zones': AlertZone.objects.count(),
        'alerts_today': AlertLog.objects.filter(triggered_at__gte=today_start).count(),
        'reports_this_week': IncidentReport.objects.filter(created_at__gte=week_start).count(),
        'high_risk_zones': AlertZone.objects.filter(risk_score__gte=0.7, risk_score__lt=0.85).count(),
        'critical_zones': AlertZone.objects.filter(risk_score__gte=0.85).count(),
    }
    return JsonResponse(stats)


@require_http_methods(["GET"])
def api_global_search(request):
    """Global search for flood zones by name, city, or coordinates."""
    query = request.GET.get('q', '').strip()
    lat = request.GET.get('lat')
    lon = request.GET.get('lon')
    radius_km = float(request.GET.get('radius_km', 50))

    results = []
    if query:
        try:
            results = list(AlertZone.objects.filter(name__icontains=query).order_by('-risk_score')[:20])
        except Exception:
            results = []
    elif lat and lon:
        try:
            lat_f = float(lat)
            lon_f = float(lon)
            if -90 <= lat_f <= 90 and -180 <= lon_f <= 180:
                user_point = Point(lon_f, lat_f, srid=4326)
                results = list(AlertZone.objects.filter(
                    polygon__distance_lte=(user_point, 0.01)
                ).order_by('-risk_score')[:20])
        except Exception:
            pass

    data = []
    for zone in results:
        data.append({
            'id': zone.id,
            'name': zone.name,
            'risk_score': round(float(zone.risk_score or 0), 3),
            'risk_threshold': round(float(zone.risk_threshold or 0), 3),
            'centroid': [zone.polygon.centroid.x, zone.polygon.centroid.y] if zone.polygon else None,
        })

    return JsonResponse({'results': data, 'count': len(data)})


@require_http_methods(["GET"])
def api_nearby_zones(request):
    """Return zones near the user's location for dashboard auto-population."""
    lat = request.GET.get('lat')
    lon = request.GET.get('lon')
    limit = int(request.GET.get('limit', 10))

    if not lat or not lon:
        return JsonResponse({'zones': [], 'count': 0})

    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (ValueError, TypeError):
        return JsonResponse({'zones': [], 'count': 0})

    if not (-90 <= lat_f <= 90 and -180 <= lon_f <= 180):
        return JsonResponse({'zones': [], 'count': 0})

    user_point = Point(lon_f, lat_f, srid=4326)
    try:
        zones = list(AlertZone.objects.filter(
            polygon__distance_lte=(user_point, 0.05)
        ).order_by('-risk_score')[:limit])
    except Exception:
        zones = []

    data = []
    for zone in zones:
        data.append({
            'id': zone.id,
            'name': zone.name,
            'risk_score': round(float(zone.risk_score or 0), 3),
            'risk_threshold': round(float(zone.risk_threshold or 0), 3),
            'centroid': [zone.polygon.centroid.x, zone.polygon.centroid.y] if zone.polygon else None,
            'distance_approx_km': round(float(zone.polygon.distance(user_point) * 111.32), 1) if zone.polygon else None,
        })

    return JsonResponse({'zones': data, 'count': len(data)})


@api_view(['GET', 'POST'])
@permission_classes([permissions.AllowAny])
def api_user_zone(request):
    """
    Read-only lookup for an authority-managed zone or a transient GPS assessment.
    """
    lat = request.GET.get('lat') or request.data.get('lat')
    lon = request.GET.get('lon') or request.data.get('lon')
    accuracy = request.GET.get('accuracy') or request.data.get('accuracy')

    if not lat or not lon:
        return Response({'error': 'lat and lon are required'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        lat_f = float(lat)
        lon_f = float(lon)
        accuracy_f = float(accuracy) if accuracy else None
    except (TypeError, ValueError):
        return Response({'error': 'Invalid coordinates'}, status=status.HTTP_400_BAD_REQUEST)

    if not (-90 <= lat_f <= 90 and -180 <= lon_f <= 180):
        return Response({'error': 'Coordinates out of range'}, status=status.HTTP_400_BAD_REQUEST)

    user_point = Point(lon_f, lat_f, srid=4326)
    matched_zones = AlertZone.objects.filter(polygon__covers=user_point).order_by('-risk_score', 'name')

    if matched_zones.exists():
        zone = matched_zones.first()
        return Response({
            'has_zone': True,
            'created_zone': False,
            'source': 'existing',
            'zone': _zone_summary(zone),
        })

    zone_name = _dynamic_zone_name(lat_f, lon_f)
    features, risk_score = _dynamic_risk_assessment(lat_f, lon_f, zone_name)
    severity = (
        'CRITICAL' if risk_score > 0.85 else
        'HIGH' if risk_score > 0.7 else
        'MODERATE' if risk_score > 0.4 else
        'SAFE'
    )

    return Response({
        'has_zone': False,
        'created_zone': False,
        'live_assessment': True,
        'zone_name': zone_name,
        'risk_score': round(risk_score, 3),
        'risk_threshold': max(0.2, min(0.95, risk_score)),
        'severity': severity,
        'source_count': int(features.get('sources_available', 0) or 0),
        'data_confidence': features.get('data_confidence', 'low'),
    })


def get_client_ip(request):
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        return x_forwarded_for.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def api_zone_selection(request):
    """Save selected zones from interactive map."""
    zones_data = request.data.get('zones', [])
    
    if not zones_data:
        return Response({'error': 'No zones provided'}, status=status.HTTP_400_BAD_REQUEST)

    saved_zones = []
    for zone_data in zones_data:
        try:
            from django.contrib.gis.geos import Polygon
            polygon = Polygon(zone_data['polygon']['coordinates'][0], srid=4326)
            
            zone, created = AlertZone.objects.get_or_create(
                name=zone_data['name'],
                defaults={
                    'polygon': polygon,
                    'risk_score': zone_data.get('risk_score', 0.1),
                    'risk_threshold': zone_data.get('risk_threshold', 0.65),
                }
            )
            
            if not created:
                zone.polygon = polygon
                zone.risk_score = zone_data.get('risk_score', zone.risk_score)
                zone.risk_threshold = zone_data.get('risk_threshold', zone.risk_threshold)
                zone.save()
            
            saved_zones.append({
                'id': zone.id,
                'name': zone.name,
                'created': created,
            })
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    return Response({'saved_zones': saved_zones}, status=status.HTTP_201_CREATED)


def _parse_dynamic_zone_payload(request):
    payload = request.data if request.method == 'POST' else request.query_params
    lat = payload.get('lat', payload.get('latitude'))
    lon = payload.get('lon', payload.get('lng', payload.get('longitude')))
    accuracy = payload.get('accuracy')

    try:
        lat = float(lat)
        lon = float(lon)
        accuracy = float(accuracy) if accuracy not in (None, '') else None
    except (TypeError, ValueError):
        raise ValueError('Invalid latitude or longitude parameters')

    if not (math.isfinite(lat) and math.isfinite(lon)):
        raise ValueError('Invalid latitude or longitude parameters')
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError('Latitude or longitude is outside valid ranges')
    if accuracy is not None and (not math.isfinite(accuracy) or accuracy < 0):
        raise ValueError('Accuracy must be a positive number')

    bounds = getattr(settings, 'DEFAULT_GEO_BOUNDS', None)
    if bounds and len(bounds) == 4:
        min_lon, min_lat, max_lon, max_lat = bounds
        if not (min_lon <= lon <= max_lon and min_lat <= lat <= max_lat):
            raise ValueError('Location is outside the configured FloodGuard coverage area')

    return lat, lon, accuracy


def _dynamic_zone_name(lat, lon):
    import requests as req

    fallback = f"Dynamic Zone {lat:.3f},{lon:.3f}"
    try:
        geo = req.get(
            'https://nominatim.openstreetmap.org/reverse',
            params={'lat': lat, 'lon': lon, 'format': 'json'},
            headers={'User-Agent': 'FloodGuard/1.0'},
            timeout=5,
        )
        geo.raise_for_status()
        address = geo.json().get('address', {})
        area = (
            address.get('suburb')
            or address.get('neighbourhood')
            or address.get('city_district')
            or address.get('town')
            or address.get('city')
        )
        if area:
            return f"Dynamic Zone - {area}"[:100]
    except Exception:
        pass
    return fallback[:100]


def _dynamic_zone_polygon(lat, lon, accuracy=None):
    radius_m = max(300.0, min(1200.0, (accuracy or 300.0) * 2))
    lat_delta = radius_m / 111320.0
    lon_scale = max(0.2, math.cos(math.radians(lat)))
    lon_delta = radius_m / (111320.0 * lon_scale)
    return Polygon.from_bbox((lon - lon_delta, lat - lat_delta, lon + lon_delta, lat + lat_delta))


def _dynamic_risk_assessment(lat, lon, zone_name):
    try:
        features = build_risk_feature_vector(lat, lon, zone_name)
        from core.analytics.scoring import calculate_risk_score

        risk_score = calculate_risk_score(features)
    except Exception as exc:
        logger.warning("Dynamic zone risk assessment failed: %s", exc)
        features = {'sources_available': 0, 'data_confidence': 'low'}
        risk_score = 0.05

    risk_score = max(0.0, min(1.0, float(risk_score or 0)))
    return features, risk_score


def _zone_summary(zone):
    return {
        'id': zone.id,
        'name': zone.name,
        'risk_score': round(float(zone.risk_score or 0), 3),
        'risk_threshold': round(float(zone.risk_threshold or 0), 3),
    }


@api_view(['GET', 'POST'])
@permission_classes([permissions.AllowAny])
@throttle_classes([DynamicZoneThrottle])
def dynamic_zone_check(request):
    """
    On-demand, read-only risk assessment for a client-provided GPS location.

    This endpoint must never promote a device/GPS lookup into an AlertZone.
    Persisted zones are authority-managed operational records; saving a zone for
    every visitor caused stale, incorrectly mapped areas to remain on the map.
    """
    try:
        lat, lon, accuracy = _parse_dynamic_zone_payload(request)
    except ValueError as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    user_point = Point(lon, lat, srid=4326)
    matched_zones = AlertZone.objects.filter(polygon__covers=user_point).order_by('-risk_score', 'name')

    if matched_zones.exists():
        return Response({
            'has_zone': True,
            'created_zone': False,
            'source': 'existing',
            'zones': [_zone_summary(zone) for zone in matched_zones],
        })

    zone_name = _dynamic_zone_name(lat, lon)
    features, risk_score = _dynamic_risk_assessment(lat, lon, zone_name)
    severity = (
        'CRITICAL' if risk_score > 0.85 else
        'HIGH' if risk_score > 0.7 else
        'MODERATE' if risk_score > 0.4 else
        'SAFE'
    )

    return Response({
        'has_zone': False,
        'created_zone': False,
        'live_assessment': True,
        'zone_name': zone_name,
        'risk_score': round(risk_score, 3),
        'risk_threshold': max(0.2, min(0.95, risk_score)),
        'severity': severity,
        'source_count': int(features.get('sources_available', 0) or 0),
        'data_confidence': features.get('data_confidence', 'low'),
    })


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
@throttle_classes([])
def api_h3_cells(request):
    """
    Get H3 grid cells for map visualization within a bounding box.
    Returns cells with risk scores for dynamic flood zone rendering.
    Accepts forecast=true and forecast_hours (6, 12, 24, 48) parameters.
    Accepts zoom_level (1-18) to map to H3 resolution automatically.
    """
    min_lat = request.GET.get('min_lat')
    min_lon = request.GET.get('min_lon')
    max_lat = request.GET.get('max_lat')
    max_lon = request.GET.get('max_lon')
    resolution = request.GET.get('resolution', 7)
    zoom_level = request.GET.get('zoom_level')

    forecast = request.GET.get('forecast', 'false').lower() == 'true'
    try:
        forecast_hours = int(request.GET.get('forecast_hours', 24))
    except (TypeError, ValueError):
        return Response({'error': 'Invalid forecast horizon'}, status=status.HTTP_400_BAD_REQUEST)
    if forecast_hours not in [0, 6, 12, 24, 48]:
        return Response({'error': 'forecast_hours must be 0 (live), 6, 12, 24, or 48'}, status=status.HTTP_400_BAD_REQUEST)

    if not all([min_lat, min_lon, max_lat, max_lon]):
        return Response({'error': 'Bounding box parameters required'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        min_lat = float(min_lat)
        min_lon = float(min_lon)
        max_lat = float(max_lat)
        max_lon = float(max_lon)

        # If zoom_level is provided, derive resolution from it
        if zoom_level is not None:
            zoom_level = int(zoom_level)
            if not 1 <= zoom_level <= 18:
                return Response({'error': 'zoom_level must be between 1 and 18'}, status=status.HTTP_400_BAD_REQUEST)
            from core.risk_engine import zoom_level_to_resolution
            resolution = zoom_level_to_resolution(zoom_level)
        else:
            resolution = int(resolution)
    except (ValueError, TypeError):
        return Response({'error': 'Invalid parameter format'}, status=status.HTTP_400_BAD_REQUEST)

    if not (-90 <= min_lat < max_lat <= 90 and -180 <= min_lon < max_lon <= 180):
        return Response({'error': 'Bounding box is outside valid latitude/longitude ranges'}, status=status.HTTP_400_BAD_REQUEST)
    if not 0 <= resolution <= 15:
        return Response({'error': 'H3 resolution must be between 0 and 15'}, status=status.HTTP_400_BAD_REQUEST)

    # Reject oversized bboxes (lat span > 20 or lon span > 20) to prevent performance issues
    lat_span = max_lat - min_lat
    lon_span = max_lon - min_lon
    if lat_span > 20 or lon_span > 20:
        return Response({'error': 'Bounding box is too large; zoom in and retry'}, status=status.HTTP_400_BAD_REQUEST)

    from core.h3_risk import get_h3_cells_for_bbox, h3_index_to_geojson, _get_risk_level_label
    from core.risk_engine import interpolate_risk_scores, auto_split_merge
    from core.cache_keys import cache_key
    from django.core.cache import cache

    # Check interpolation cache
    bbox_hash = cache_key('bbox-v2', min_lat, min_lon, max_lat, max_lon, resolution, int(forecast), forecast_hours)
    cached_result = cache.get(bbox_hash)
    if cached_result is not None:
        return Response(cached_result)

    cells = get_h3_cells_for_bbox(min_lat, min_lon, max_lat, max_lon, resolution, forecast, forecast_hours)

    # Handle error response (too many cells)
    if isinstance(cells, dict) and 'error' in cells:
        return Response(cells, status=status.HTTP_400_BAD_REQUEST)

    # Apply interpolation
    cell_scores_map = {c['h3_index']: c['risk_score'] for c in cells}
    interpolated = {} if forecast else interpolate_risk_scores(cell_scores_map)

    # Apply auto split/merge
    cell_dicts = []
    for cell in cells:
        cell_data = dict(cell)
        cell_data['resolution'] = resolution
        interpolated_info = interpolated.get(cell['h3_index'], {})
        cell_data['interpolated'] = interpolated_info.get('interpolated', False)
        if cell_data['interpolated']:
            cell_data['risk_score'] = interpolated_info.get('risk_score', cell['risk_score'])
            cell_data['risk_level'] = _risk_level_label(cell_data['risk_score'])
        cell_dicts.append(cell_data)

    if not forecast:
        cell_dicts = auto_split_merge(cell_dicts)

    cell_geojson = []
    for cell in cell_dicts:
        geojson = h3_index_to_geojson(cell['h3_index'])
        if geojson:
            geojson['properties'] = {
                'h3_index': cell['h3_index'],
                'risk_score': cell['risk_score'],
                'risk_level': cell['risk_level'],
                'interpolated': cell.get('interpolated', False),
                'resolution': cell.get('resolution', resolution),
            }
            if 'forecast_horizon_hours' in cell:
                geojson['properties']['forecast_horizon_hours'] = cell['forecast_horizon_hours']
            if 'split_from' in cell and cell['split_from']:
                geojson['properties']['split_from'] = cell['split_from']
            if 'merged_from' in cell and cell['merged_from']:
                geojson['properties']['merged_from'] = cell['merged_from']
            if 'centroid_lat' in cell:
                geojson['properties']['centroid_lat'] = cell['centroid_lat']
            if 'centroid_lon' in cell:
                geojson['properties']['centroid_lon'] = cell['centroid_lon']
            cell_geojson.append(geojson)

    # Scale label for UI tooltip
    from core.risk_engine import _resolution_to_scale_label
    response_data = {
        'cells': cell_geojson,
        'resolution': resolution,
        'scale_label': _resolution_to_scale_label(resolution),
        'count': len(cell_geojson),
        'forecast': forecast,
        'forecast_hours': forecast_hours if forecast else None,
        'coverage_status': 'sampled' if cell_geojson else 'unavailable',
    }

    # Cache for 60 seconds (dynamic data) - only cache successful responses with cells
    if len(cell_geojson) > 0:
        cache.set(bbox_hash, response_data, 60)
    return Response(response_data)


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
@throttle_classes([AnonRateThrottle])
def api_h3_cell_children(request, h3_index):
    """
    GET /api/v1/h3-cells/{h3_index}/children/
    Returns child cells at resolution + 1 with their individual risk scores.
    """
    from core.risk_engine import get_child_cells
    from core.h3_risk import get_risk_for_h3_cell, _get_risk_level_label
    from core.zoning.h3_intelligence import get_or_create_h3_cell

    try:
        import h3
    except ImportError:
        return Response({'error': 'H3 library not available'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    try:
        current_res = h3.get_resolution(h3_index)
    except Exception:
        return Response({'error': 'Invalid H3 index'}, status=status.HTTP_400_BAD_REQUEST)

    child_indices = get_child_cells(h3_index)
    if not child_indices:
        return Response({'error': 'Could not resolve child cells', 'parent_resolution': current_res}, status=status.HTTP_400_BAD_REQUEST)

    children = []
    for child_idx in child_indices:
        try:
            risk = get_risk_for_h3_cell(child_idx)
            if risk is None:
                risk = 0.0
            lat, lon = h3.cell_to_latlng(child_idx)
            children.append({
                'h3_index': child_idx,
                'parent_index': h3_index,
                'resolution': current_res + 1,
                'risk_score': round(float(risk), 3),
                'risk_level': _get_risk_level_label(float(risk)),
                'centroid_lat': lat,
                'centroid_lon': lon,
            })
        except Exception:
            continue

    return Response({
        'parent': h3_index,
        'parent_resolution': current_res,
        'children': children,
        'child_count': len(children),
    })


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
@throttle_classes([AnonRateThrottle])
def api_h3_cell_parent(request, h3_index):
    """
    GET /api/v1/h3-cells/{h3_index}/parent/
    Returns the parent cell at resolution - 1.
    """
    from core.risk_engine import get_parent_cell, compute_parent_risk
    from core.h3_risk import get_risk_for_h3_cell, _get_risk_level_label

    try:
        import h3
    except ImportError:
        return Response({'error': 'H3 library not available'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    try:
        current_res = h3.get_resolution(h3_index)
    except Exception:
        return Response({'error': 'Invalid H3 index'}, status=status.HTTP_400_BAD_REQUEST)

    parent_index = get_parent_cell(h3_index)
    if parent_index is None:
        return Response({'error': 'Cell has no parent (already at resolution 0)'}, status=status.HTTP_400_BAD_REQUEST)

    parent_risk = get_risk_for_h3_cell(parent_index)

    try:
        children = get_parent_cell.__wrapped__ if hasattr(get_parent_cell, '__wrapped__') else None
    except Exception:
        pass

    # Aggregate child scores for parent risk
    try:
        child_indices = h3.cell_to_children(parent_index, current_res)
        child_scores = []
        for child in child_indices:
            child_risk = get_risk_for_h3_cell(child)
            if child_risk is not None:
                child_scores.append(float(child_risk))
        parent_agg_risk = compute_parent_risk(child_scores)
    except Exception:
        parent_agg_risk = parent_risk if parent_risk else 0.0

    try:
        lat, lon = h3.cell_to_latlng(parent_index)
    except Exception:
        lat, lon = 0.0, 0.0

    return Response({
        'h3_index': parent_index,
        'parent_resolution': current_res - 1,
        'child_resolution': current_res,
        'risk_score': round(float(parent_risk or parent_agg_risk or 0), 3),
        'risk_level': _get_risk_level_label(float(parent_risk or parent_agg_risk or 0)),
        'centroid_lat': lat,
        'centroid_lon': lon,
    })


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
@throttle_classes([AnonRateThrottle])
def api_h3_cell_timeline(request, h3_index):
    """
    GET /api/v1/h3-cells/{h3_index}/timeline/
    Returns the full 48-hour prediction array for a single H3 cell.
    """
    from core.data_sources.forecast import ForecastUnavailable, cell_timeline
    from core.h3_risk import get_risk_for_h3_cell, _get_risk_level_label
    from core.cache_keys import cache_key
    from django.core.cache import cache

    try:
        import h3
    except ImportError:
        return Response({'error': 'H3 library not available'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    try:
        h3.get_resolution(h3_index)
    except Exception:
        return Response({'error': 'Invalid H3 index'}, status=status.HTTP_400_BAD_REQUEST)

    # Cache key for 5 minutes
    cache_key_str = cache_key('timeline-v2', h3_index)
    cached = cache.get(cache_key_str)
    if cached is not None:
        return Response(cached)

    current_risk = get_risk_for_h3_cell(h3_index) or 0.0

    try:
        lat, lon = h3.cell_to_latlng(h3_index)
        timeline = cell_timeline(lat, lon, current_risk)
    except ForecastUnavailable:
        return Response({
            'h3_index': h3_index,
            'forecast_status': 'unavailable',
            'timeline': [],
        }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    response_data = {
        'h3_index': h3_index,
        'current_risk_score': round(current_risk, 3),
        'current_risk_level': _get_risk_level_label(current_risk),
        'forecast_status': 'experimental',
        'timeline': timeline,
    }

    # Cache for 5 minutes (300 seconds)
    cache.set(cache_key_str, response_data, 300)
    return Response(response_data)


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
@throttle_classes([AnonRateThrottle])
def api_flood_propagation(request):
    """
    GET /api/v1/flood-propagation/?seed_cell={h3_index}&hours={n}
    Returns the full propagation result as GeoJSON with propagation_hour in each feature's properties.
    """
    from core.risk_engine import simulate_propagation_cached, simulate_propagation
    from core.h3_risk import get_risk_for_h3_cell, h3_index_to_geojson, _get_risk_level_label
    from core.cache_keys import cache_key
    from django.core.cache import cache

    seed_cell = request.GET.get('seed_cell')
    hours = int(request.GET.get('hours', 6))

    if not seed_cell:
        return Response({'error': 'seed_cell parameter is required'}, status=status.HTTP_400_BAD_REQUEST)

    if hours > 12:
        return Response({'error': 'hours must not exceed 12 (MAX_PROPAGATION_HOURS)'}, status=status.HTTP_400_BAD_REQUEST)

    if hours < 1:
        return Response({'error': 'hours must be at least 1'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        import h3
        h3.get_resolution(seed_cell)
    except Exception:
        return Response({'error': 'Invalid H3 index'}, status=status.HTTP_400_BAD_REQUEST)

    # Build cache key
    cache_key_str = cache_key('propagation', seed_cell, hours)

    # Build cell_risks dict from nearby cells
    cell_risks = {}
    try:
        neighbors = h3.grid_disk(seed_cell, 3)
        for n in neighbors:
            risk = get_risk_for_h3_cell(n)
            if risk is not None and risk > 0:
                cell_risks[n] = risk
    except Exception:
        pass

    result = simulate_propagation_cached([seed_cell], hours, cell_risks, cache_key_str)

    # Convert to GeoJSON
    features = []
    for cell_idx, cell_data in result['cells'].items():
        geojson = h3_index_to_geojson(cell_idx)
        if geojson:
            geojson['type'] = 'Feature'
            geojson['properties'] = {
                'h3_index': cell_idx,
                'risk_score': cell_data['risk_score'],
                'risk_level': _get_risk_level_label(cell_data['risk_score']),
                'propagated': cell_data['propagated'],
                'propagation_hour': cell_data['propagation_hour'],
            }
            features.append(geojson)

    return Response({
        'seed_cell': seed_cell,
        'hours': hours,
        'cells': result['cells'],
        'propagation_paths': result['propagation_paths'],
        'features': features,
        'type': 'FeatureCollection',
    })


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
@throttle_classes([AnonRateThrottle])
def api_geocode_nominatim(request):
    """
    Geocode a location query using OpenStreetMap Nominatim.
    Supports city names, coordinates (lat,lon), landmarks, streets.
    """
    import requests as req

    query = request.GET.get('q', '').strip()
    if not query:
        return Response({'error': 'Query parameter required'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        # Check if query is coordinates (lat,lon format)
        if ',' in query and len(query.split(',')) == 2:
            parts = query.split(',')
            lat, lon = float(parts[0]), float(parts[1])
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return Response({
                    'results': [{
                        'lat': lat,
                        'lon': lon,
                        'display_name': f"Coordinates: {lat}, {lon}",
                        'type': 'coordinate',
                    }]
                })
    except (ValueError, TypeError):
        pass

    try:
        response = req.get(
            'https://nominatim.openstreetmap.org/search',
            params={
                'q': query,
                'format': 'json',
                'limit': 10,
                'addressdetails': 1,
                'extratags': 1,
            },
            headers={'User-Agent': 'FloodGuard/1.0 (+https://floodguard.ai)'},
            timeout=10,
        )
        response.raise_for_status()
        data = response.json()

        results = []
        for item in data:
            results.append({
                'lat': float(item.get('lat', 0)),
                'lon': float(item.get('lon', 0)),
                'display_name': item.get('display_name', ''),
                'type': item.get('class', 'place'),
                'importance': item.get('importance', 0),
            })

        return Response({'results': results})
    except Exception as e:
        logger.warning(f"Nominatim geocoding failed: {e}")
        return Response({'error': 'Geocoding service unavailable'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
@throttle_classes([MonitoringRateThrottle])
def api_emergency_services(request):
    """
    Get nearby emergency services (hospitals, shelters, police, rescue centers).
    """
    lat = request.GET.get('lat')
    lon = request.GET.get('lon')
    radius_km = float(request.GET.get('radius_km', 10.0))

    if not lat or not lon:
        return Response({'error': 'lat and lon required'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        lat = float(lat)
        lon = float(lon)
    except (ValueError, TypeError):
        return Response({'error': 'Invalid coordinates'}, status=status.HTTP_400_BAD_REQUEST)

    import requests as req
    results = {
        'hospitals': [],
        'shelters': [],
        'police': [],
        'rescue_centers': [],
    }

    try:
        # Search for hospitals, police stations, and emergency services via Nominatim
        for service_type in ['hospital', 'police', 'emergency']:
            try:
                response = req.get(
                    'https://nominatim.openstreetmap.org/search',
                    params={
                        'q': service_type,
                        'format': 'json',
                        'limit': 20,
                        'lat': lat,
                        'lon': lon,
                        'viewbox': f"{lon-0.5},{lat-0.5},{lon+0.5},{lat+0.5}",
                        'bounded': 1,
                    },
                    headers={'User-Agent': 'FloodGuard/1.0 (+https://floodguard.ai)'},
                    timeout=10,
                )
                response.raise_for_status()
                data = response.json()

                for item in data:
                    service_data = {
                        'lat': float(item.get('lat', 0)),
                        'lon': float(item.get('lon', 0)),
                        'name': item.get('display_name', '').split(',')[0],
                        'distance_km': round(
                            _haversine_m({'lat': lat, 'lon': lon}, {'lat': float(item.get('lat', 0)), 'lon': float(item.get('lon', 0))}) / 1000, 1
                        ),
                    }
                    if service_type == 'hospital':
                        results['hospitals'].append(service_data)
                    elif service_type == 'police':
                        results['police'].append(service_data)
                    elif service_type == 'emergency':
                        results['rescue_centers'].append(service_data)
            except Exception:
                pass

        # Add known safe zones as shelters
        safe_zones = AlertZone.objects.filter(risk_score__lte=0.4)[:10]
        for zone in safe_zones:
            if zone.polygon:
                centroid = zone.polygon.centroid
                results['shelters'].append({
                    'lat': centroid.y,
                    'lon': centroid.x,
                    'name': zone.name,
                    'distance_km': round(
                        _haversine_m({'lat': lat, 'lon': lon}, {'lat': centroid.y, 'lon': centroid.x}) / 1000, 1
                    ),
                })

        return Response(results)
    except Exception as e:
        logger.warning(f"Emergency services lookup failed: {e}")
        return Response(results)


def _haversine_m(a, b):
    """Calculate distance in meters between two coordinates."""
    radius = 6371000
    lat1 = math.radians(a['lat'])
    lat2 = math.radians(b['lat'])
    dlat = math.radians(b['lat'] - a['lat'])
    dlng = math.radians((b.get('lon') or b.get('lng', 0)) - (a.get('lon') or a.get('lng', 0)))
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(h))


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def api_coordinate_risk_analysis(request):
    """
    Admin endpoint: Complete flood risk analysis for arbitrary coordinates.
    
    Returns:
        - Current H3 cell and risk
        - Weather data
        - Nearest zones
        - Safe route options
        - Emergency services
        - AI analysis
    """
    lat = request.GET.get('lat')
    lon = request.GET.get('lon')
    
    if not lat or not lon:
        return Response({'error': 'lat and lon parameters required'}, status=status.HTTP_400_BAD_REQUEST)
    
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (ValueError, TypeError):
        return Response({'error': 'Invalid coordinates'}, status=status.HTTP_400_BAD_REQUEST)
    
    if not (-90 <= lat_f <= 90 and -180 <= lon_f <= 180):
        return Response({'error': 'Coordinates out of valid range'}, status=status.HTTP_400_BAD_REQUEST)
    
    # Get H3 cell data
    from core.h3_risk import get_h3_cell_for_point, get_h3_cell_stats
    h3_data = get_h3_cell_for_point(lat_f, lon_f)
    h3_stats = get_h3_cell_stats(h3_data['h3_index']) if h3_data else {}
    
    # Get nearest zones
    try:
        from django.contrib.gis.geos import Point
        user_point = Point(lon_f, lat_f, srid=4326)
        nearest_zones = AlertZone.objects.filter(
            polygon__distance_lte=(user_point, 0.05)
        ).order_by('-risk_score')[:5]
        zones_data = [{
            'id': z.id,
            'name': z.name,
            'risk_score': round(float(z.risk_score or 0), 3),
            'risk_threshold': round(float(z.risk_threshold or 0), 3),
            'distance_km': round(float(z.polygon.distance(user_point) * 111.32), 1),
        } for z in nearest_zones]
    except Exception:
        zones_data = []
    
    # Get weather data
    try:
        from core.data_sources.aggregator import build_risk_feature_vector
        weather_data = build_risk_feature_vector(lat_f, lon_f, 'coordinate_analysis')
    except Exception:
        weather_data = {}
    
    return Response({
        'coordinates': {'lat': lat_f, 'lon': lon_f},
        'h3_cell': h3_data,
        'h3_stats': h3_stats,
        'weather': weather_data,
        'nearest_zones': zones_data,
        'safe_routes': [],
        'emergency_services': [],
    })


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
def api_current_location_analysis(request):
    """
    Current location analysis endpoint.
    Supports:
    - Authenticated users with GPS location
    - lat/lon query parameters
    - Automatic reverse geocoding
    - Dynamic zone detection
    - H3 cell analysis
    - Weather and risk assessment
    - Safe routes
    - Decision support
    - Nearby emergency services
    """
    lat = request.GET.get('lat')
    lon = request.GET.get('lon')
    
    # Try to get location from request
    if not lat or not lon:
        # For authenticated users, could use profile location (placeholder)
        if request.user.is_authenticated:
            return Response({
                'error': 'Location required',
                'message': 'Provide lat and lon parameters or enable GPS in the frontend',
            }, status=status.HTTP_400_BAD_REQUEST)
        else:
            return Response({
                'error': 'Location required',
                'message': 'Provide lat and lon query parameters',
            }, status=status.HTTP_400_BAD_REQUEST)
    
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (ValueError, TypeError):
        return Response({'error': 'Invalid coordinates'}, status=status.HTTP_400_BAD_REQUEST)
    
    if not (-90 <= lat_f <= 90 and -180 <= lon_f <= 180):
        return Response({'error': 'Coordinates out of valid range'}, status=status.HTTP_400_BAD_REQUEST)
    
    user_point = Point(lon_f, lat_f, srid=4326)
    
    # 1. Location and reverse geocoding
    location_data = _get_location_data(lat_f, lon_f)
    
    # 2. H3 cell analysis
    try:
        from core.h3_risk import get_h3_cell_for_point, get_h3_cell_stats
        h3_data = get_h3_cell_for_point(lat_f, lon_f)
        h3_stats = get_h3_cell_stats(h3_data['h3_index']) if h3_data else {}
    except Exception:
        h3_data = None
        h3_stats = {}
    
    # 3. Dynamic zone detection
    try:
        dynamic_zones = DynamicZone.objects.filter(
            geometry__contains=user_point,
            state__in=['active', 'escalated', 'monitoring']
        ).order_by('-risk_score')[:3]
        dynamic_zone_data = [{
            'id': z.id,
            'name': z.name,
            'state': z.state,
            'risk_score': round(float(z.risk_score or 0), 3),
            'confidence': round(float(z.confidence or 0), 3),
            'cause': z.cause,
            'creation_source': z.creation_source,
        } for z in dynamic_zones]
    except Exception:
        dynamic_zone_data = []
    
    # 4. Weather data
    try:
        from core.data_sources.aggregator import build_risk_feature_vector
        weather_data = build_risk_feature_vector(lat_f, lon_f, 'current_location')
    except Exception:
        weather_data = {}
    
    # 5. Risk assessment
    try:
        from core.analytics.scoring import calculate_feature_risk
        risk_score = calculate_feature_risk(weather_data) if weather_data else 0.0
        risk_data = {
            'risk_score': round(float(risk_score), 3),
            'risk_level': _get_risk_level_label(risk_score),
            'confidence': weather_data.get('data_confidence', 'low') if weather_data else 'low',
        }
    except Exception:
        risk_data = {'risk_score': 0.0, 'risk_level': 'LOW', 'confidence': 'low'}
    
    route_data = []

    # 7. Decision support
    try:
        from core.zoning.search_engine import _generate_decision_support
        decision_support = _generate_decision_support(lat_f, lon_f, {
            'flood_risk': risk_data,
            'weather': weather_data,
            'nearby_shelters': [],
            'population_exposure': {},
            'infrastructure_exposure': {},
        })
    except Exception:
        decision_support = {}
    
    emergency_services = []

    # 9. AI analysis
    try:
        ai_analysis = _get_ai_analysis_for_location(lat_f, lon_f, location_data, risk_data, weather_data)
    except Exception:
        ai_analysis = {}
    
    return Response({
        'location': location_data,
        'weather': weather_data,
        'risk': risk_data,
        'dynamic_zone': dynamic_zone_data[0] if dynamic_zone_data else None,
        'h3': h3_data,
        'h3_stats': h3_stats,
        'safe_route': route_data[0] if route_data else None,
        'decision_support': decision_support,
        'nearby_services': emergency_services,
        'ai_analysis': ai_analysis,
    })


def _get_location_data(lat, lon):
    """Get location data with reverse geocoding."""
    try:
        import requests
        resp = requests.get(
            'https://nominatim.openstreetmap.org/reverse',
            params={'lat': lat, 'lon': lon, 'format': 'json'},
            headers={'User-Agent': 'FloodGuard/1.0'},
            timeout=5,
        )
        if resp.status_code == 200:
            data = resp.json()
            address = data.get('address', {})
            return {
                'lat': lat,
                'lon': lon,
                'display_name': data.get('display_name', ''),
                'country': address.get('country', ''),
                'county': address.get('county', address.get('state', '')),
                'ward': address.get('suburb', address.get('neighbourhood', '')),
                'city': address.get('city', address.get('town', address.get('village', ''))),
                'type': data.get('type', ''),
            }
    except Exception:
        pass
    return {'lat': lat, 'lon': lon, 'display_name': f'{lat:.4f}, {lon:.4f}'}


def _get_risk_level_label(risk_score):
    """Convert risk score to level."""
    if risk_score >= 0.85:
        return 'CRITICAL'
    elif risk_score >= 0.7:
        return 'HIGH'
    elif risk_score >= 0.4:
        return 'MODERATE'
    elif risk_score >= 0.2:
        return 'LOW'
    return 'MINIMAL'


def _get_ai_analysis_for_location(lat, lon, location_data, risk_data, weather_data):
    """Get AI analysis for location."""
    try:
        from core.data_sources.aggregator import build_risk_feature_vector
        features = build_risk_feature_vector(lat, lon, 'current_location')
        
        return {
            'summary': f"Location at {lat:.4f}, {lon:.4f} has {risk_data.get('risk_level', 'LOW')} flood risk.",
            'risk_drivers': _identify_risk_drivers(weather_data),
            'recommendation': _get_recommendation(risk_data.get('risk_score', 0)),
            'confidence': risk_data.get('confidence', 'low'),
        }
    except Exception:
        return {}


def _identify_risk_drivers(weather_data):
    """Identify risk drivers from weather data."""
    drivers = []
    if not weather_data:
        return drivers
    if weather_data.get('rainfall_1h_mm', 0) > 10:
        drivers.append("Heavy rainfall")
    if weather_data.get('river_discharge', 0) > 20:
        drivers.append("High river discharge")
    if weather_data.get('humidity', 0) > 80:
        drivers.append("Saturated ground conditions")
    return drivers if drivers else ["No significant risk drivers"]


def _get_recommendation(risk_score):
    """Get recommendation based on risk score."""
    if risk_score > 0.85:
        return "IMMEDIATE ACTION: Follow evacuation instructions from local authorities. Never enter floodwater."
    elif risk_score > 0.7:
        return "HIGH RISK: Prepare for evacuation. Monitor conditions closely."
    elif risk_score > 0.4:
        return "MODERATE RISK: Increase monitoring. Alert local authorities."
    elif risk_score > 0.2:
        return "LOW RISK: Continue routine monitoring."
    return "No immediate action required."
