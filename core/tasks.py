from celery import shared_task
from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.utils import timezone
from core.models import AlertZone, FloodReading, IncidentReport, AlertLog, UserProfile
import requests
import json
import redis
import joblib
from django.conf import settings
import logging
from datetime import timedelta
from core.alerts.email import send_email_alert
from core.data_sources.aggregator import build_risk_feature_vector
from channels.layers import get_channel_layer
from asgiref.sync import async_to_sync

logger = logging.getLogger(__name__)

# Initialize Redis connection lazily to avoid import-time failures when Redis is unavailable.
redis_client = None

_FLOOD_MODEL = None


def get_flood_model():
    global _FLOOD_MODEL
    if _FLOOD_MODEL is None:
        try:
            _FLOOD_MODEL = joblib.load(settings.FLOOD_MODEL_PATH)
        except Exception as e:
            logger.error(f"Model load failed: {e}")
            raise
    return _FLOOD_MODEL


def get_redis_client():
    global redis_client
    if redis_client is not None:
        return redis_client
    try:
        redis_client = redis.Redis.from_url(settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=2)
        redis_client.ping()
        return redis_client
    except Exception as exc:
        logger.warning('Redis unavailable during task initialization: %s', exc)
        return None

@shared_task
def fetch_flood_api(zone_id):
    """
    Fetch multi-source flood data for a given zone and create a FloodReading.
    """
    try:
        zone = AlertZone.objects.get(id=zone_id)
    except AlertZone.DoesNotExist:
        logger.error(f"AlertZone with id {zone_id} does not exist.")
        return

    centroid = zone.polygon.centroid
    lat, lon = centroid.y, centroid.x

    try:
        features = build_risk_feature_vector(lat, lon, zone.name)
        from core.analytics.scoring import calculate_risk_score
        source_count = int(features.get('sources_available', 0) or 0)
        if not source_count:
            logger.warning("No weather data for zone %s; retaining last risk score", zone.id)
            return
        score = calculate_risk_score(zone.id)
        # Modeled discharge is not a measured water level. Store the zone index only.
        zone.risk_score = score
        weather = features.get('sources', {}).get('open_meteo', {})
        if weather.get('available') and weather.get('forecast_fetched_at_utc'):
            zone.metadata = {
                **(zone.metadata or {}),
                'route_risk_observed_at': weather['forecast_fetched_at_utc'],
            }
            zone.save(update_fields=['risk_score', 'metadata', 'updated_at'])
        else:
            # A score recomputed without route-quality input must not inherit freshness.
            zone.metadata = dict(zone.metadata) if isinstance(zone.metadata, dict) else {}
            zone.metadata.pop('route_risk_observed_at', None)
            zone.save(update_fields=['risk_score', 'metadata', 'updated_at'])

        channel_layer = get_channel_layer()
        async_to_sync(channel_layer.group_send)(
            'flood_map_updates',
            {
                'type': 'flood.update',
                'zone_id': zone.id,
                'zone_name': zone.name,
                'risk_score': float(zone.risk_score),
                'severity': 'CRITICAL' if score > 0.85 else 'HIGH' if score > 0.7 else 'MODERATE' if score > 0.4 else 'LOW',
                'timestamp': timezone.now().isoformat(),
            }
        )
        logger.info("Successfully fetched and stored multi-source flood data for zone %s", zone.name)

    except Exception as e:
        logger.error(f"Error fetching flood data for zone {zone.id}: {str(e)}")
        return


@shared_task
def notify_responders_of_report(report_id):
    """
    Notify emergency responders about a new incident report.
    Adds the report to the emergency responder alert list and sends notifications.
    """
    try:
        report = IncidentReport.objects.select_related('submitted_by').get(id=report_id)
    except IncidentReport.DoesNotExist:
        logger.error(f"IncidentReport with id {report_id} does not exist.")
        return

    severity_name = dict(IncidentReport.SEVERITY_CHOICES).get(report.severity, 'Unknown')
    logger.info(f"Notifying responders for report #{report.id} with severity {severity_name}")

    channel_layer = get_channel_layer()
    location = report.location
    lat = location.y if location else None
    lon = location.x if location else None

    async_to_sync(channel_layer.group_send)(
        'incident_reports',
        {
            'type': 'incident.report.created',
            'report_id': report.id,
            'severity': report.severity,
            'severity_label': severity_name,
            'location': {'lat': lat, 'lon': lon} if lat is not None and lon is not None else None,
            'status': report.status,
            'created_at': report.created_at.isoformat(),
        }
    )

    if not (getattr(settings, 'FLOODGUARD_EXTERNAL_ALERTS_ENABLED', False)
            and getattr(settings, 'FLOODGUARD_REPORT_NOTIFICATIONS_ENABLED', False)):
        return {'notified': 0}

    authority_users = User.objects.filter(
        groups__name='EmergencyTeam',
        is_active=True
    ).prefetch_related('profile').distinct()

    notified = 0
    for user in authority_users:
        try:
            profile = user.profile
        except UserProfile.DoesNotExist:
            continue

        if not profile.phone_number or not profile.phone_verified or not profile.sms_enabled:
            continue

        redis_key = f"report_alert:{report.id}:{user.id}"
        client = get_redis_client()
        if client and client.exists(redis_key):
            continue

        message = (
            f"INCIDENT REPORT #{report.id} - Severity: {severity_name} - "
            f"Respond via FloodGuard dashboard."
        )

        delivery_success, provider_message_id = _send_sms_alert(user, None, message, redis_key)
        notified += int(bool(delivery_success))

    logger.info(f"Notified {notified} responders for report #{report.id}")
    return {'notified': notified}


@shared_task
def fetch_all_zones():
    """
    Fetch flood data for all active zones globally.
    Iterates over all AlertZones and dispatches fetch_flood_api for each.
    """
    zones = AlertZone.objects.filter(is_active=True)
    total = zones.count()
    logger.info(f"Starting global fetch for {total} active zones")
    
    for zone in zones:
        try:
            fetch_flood_api.delay(zone.id)
        except Exception as e:
            logger.error(f"Failed to dispatch fetch for zone {zone.id}: {str(e)}")
            continue
    
    logger.info(f"Dispatched fetch_flood_api for {total} active zones")


@shared_task
def fetch_flood_data():
    """Fetch flood data for all active zones (Celery beat entrypoint)."""
    try:
        return fetch_all_zones()
    except Exception as e:
        logger.error(f"fetch_flood_data failed: {str(e)}")
        return
    return total

@shared_task
def run_risk_scoring(reading_id):
    """
    Calculate risk score for a given FloodReading and update the record.
    """
    try:
        reading = FloodReading.objects.select_related().get(id=reading_id)
    except FloodReading.DoesNotExist:
        logger.error(f"FloodReading with id {reading_id} does not exist.")
        return

    # Find the zone that contains this reading
    try:
        zone = AlertZone.objects.get(polygon__covers=reading.location)
    except AlertZone.DoesNotExist:
        logger.warning(f"No zone found for reading at {reading.location}")
        return

    try:
        if reading.metadata:
            from core.analytics.scoring import calculate_risk_score
            risk_score = calculate_risk_score(zone.id)
        else:
            logger.warning("Skipping legacy ML scoring: validated feature data missing")
            return

        # The task keeps the specific reading in sync with the final score.
        reading.risk_score = risk_score
        reading.save(update_fields=['risk_score'])
        logger.info(f"Updated risk score for reading {reading.id} to {risk_score}")
    except Exception as e:
        logger.error(f"Error calculating risk score for reading {reading.id}: {str(e)}")


@shared_task
def run_risk_scoring_all():
    """Run risk scoring for all active zones (Celery beat entrypoint)."""
    try:
        zones = AlertZone.objects.filter(is_active=True)
        count = 0
        for zone in zones:
            try:
                from core.analytics.scoring import calculate_risk_score
                calculate_risk_score(zone.id)
                count += 1
            except Exception as e:
                logger.error(f"Risk scoring failed for zone {zone.id}: {str(e)}")
        logger.info(f"run_risk_scoring_all completed: scored {count} zones")
        return count
    except Exception as e:
        logger.error(f"run_risk_scoring_all failed: {str(e)}")
        return

def _consume_pending_alerts():
    """Consume pending alerts from Redis list alerts:pending and dispatch to users."""
    client = get_redis_client()
    if not client:
        return
    
    import json
    from core.alerts.messages import build_alert_message
    
    while True:
        raw = client.lpop('alerts:pending')
        if raw is None or raw == b'':
            break
        
        try:
            alert_data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        
        zone_id = alert_data.get('zone_id')
        user_ids = alert_data.get('user_ids', [])
        risk_score = alert_data.get('risk_score', 0)
        
        if not zone_id or not user_ids:
            continue
        
        try:
            zone = AlertZone.objects.get(id=zone_id)
        except AlertZone.DoesNotExist:
            continue
        
        if zone.is_override_active:
            continue
        
        message, severity_label = build_alert_message(zone, risk_score)
        
        for user_id in user_ids:
            dedup_key = f"alert:dedup:{user_id}:{zone_id}"
            if client.exists(dedup_key):
                continue
            
            try:
                user = User.objects.select_related('profile').get(id=user_id, is_active=True)
                profile = user.profile
                if profile.phone_number and profile.sms_enabled:
                    _send_sms_alert(user, zone, message, dedup_key)
                elif user.email:
                    _send_email_alert_fallback(user, zone, message, severity_label)
                
                client.setex(dedup_key, 6 * 60 * 60, 1)
            except Exception as e:
                logger.warning(f"Failed to process pending alert for user {user_id}: {e}")


@shared_task
def dispatch_alerts(zone_id, risk_score):
    """
    Dispatch alerts for a given zone when risk score exceeds threshold.
    Sends SMS (primary) and Email (fallback) to authority users.
    Also consumes pending alerts from Redis queue.
    """
    if not (getattr(settings, 'FLOODGUARD_AUTOMATIC_ALERTS_ENABLED', False)
            and getattr(settings, 'FLOODGUARD_EXTERNAL_ALERTS_ENABLED', False)):
        logger.info("Automatic flood notifications disabled")
        return []
    try:
        zone = AlertZone.objects.get(id=zone_id)
    except AlertZone.DoesNotExist:
        logger.error(f"AlertZone with id {zone_id} does not exist.")
        return

    # Check for manual alert override - if active, do not dispatch alerts
    if not zone.is_active or zone.is_override_active or risk_score < zone.risk_threshold:
        logger.info(f"Alert dispatch skipped for zone {zone.name} due to active manual override")
        return

    # Build alert message
    from core.alerts.messages import build_alert_message
    message, severity_label = build_alert_message(zone, risk_score)

    # Only contact active, opted-in profiles with recent coordinates in the zone.
    from django.db.models import Q
    authority_users = User.objects.filter(
        is_active=True,
        profile__sms_enabled=True,
        profile__location__coveredby=zone.polygon,
        profile__location_updated_at__gte=timezone.now() - timedelta(hours=24),
    ).filter(
        Q(groups__name='EmergencyTeam') | Q(profile__phone_verified=True)
    ).select_related('profile').distinct()

    alert_logs_created = []
    
    for user in authority_users:
        try:
            profile = user.profile
        except UserProfile.DoesNotExist:
            logger.warning(f"User {user.username} has no profile, skipping")
            continue
        
        # Check if we have sent an alert in the last 6 hours (using zone ID as H3 cell proxy)
        redis_key = f"alert:dedup:{user.id}:{zone.id}"
        client = get_redis_client()
        
        # Check if we have sent an alert in the last 6 hours
        if client and client.exists(redis_key):
            logger.info(f"Alert deduplication: Skipping alert for user {user.username} in zone {zone.name}")
            continue
        
        delivery_success = False
        provider_message_id = None
        
        # Try SMS first if phone number available and SMS enabled
        if profile.phone_number and profile.phone_verified and profile.sms_enabled:
            delivery_success, provider_message_id = _send_sms_alert(user, zone, message, redis_key)
        
        channel = 'SMS' if profile.phone_number and profile.phone_verified and profile.sms_enabled else 'Email'
        # Fallback to email if SMS failed or not available.
        if not delivery_success and user.email:
            channel = 'Email'
            delivery_success = _send_email_alert_fallback(user, zone, message, severity_label)
            # Email doesn't have provider message ID like SMS
            provider_message_id = None
        
        # Create AlertLog record
        alert_log = AlertLog.objects.create(
            alert_zone=zone,
            message=message,
            channel=channel,
            recipient_count=1,
            triggered_at=timezone.now(),
            delivery_status='sent' if delivery_success else 'failed',
            provider_message_id=provider_message_id,
        )
        alert_logs_created.append(alert_log)
        if delivery_success and client:
            client.setex(redis_key, 6 * 60 * 60, 1)
    
    logger.info(f"Alert dispatch completed for zone {zone.name} with risk score {risk_score}. Sent to {len(alert_logs_created)} recipients")

    channel_layer = get_channel_layer()
    async_to_sync(channel_layer.group_send)(
        'alert_updates',
        {
            'type': 'alert_message',
            'zone': zone.name,
            'severity': severity_label,
            'message': message,
            'risk_score': risk_score,
            'timestamp': timezone.now().isoformat(),
        }
    )
    return alert_logs_created


def _send_sms_alert(user, zone, message, redis_key):
    """Send SMS via Africa's Talking API. Returns (success: bool, provider_message_id: str)"""
    if not getattr(settings, 'FLOODGUARD_EXTERNAL_ALERTS_ENABLED', False):
        return False, None
    try:
        if not getattr(settings, 'SMS_ENABLED', True):
            logger.info("SMS delivery disabled; skipping SMS to %s", user.username)
            return False, None
        if not settings.AFRICASTALKING_USERNAME or not settings.AFRICASTALKING_API_KEY:
            logger.warning("Africa's Talking credentials missing; skipping SMS to %s", user.username)
            return False, None

        profile = user.profile
        
        # Africa's Talking API endpoint
        sandbox = getattr(settings, 'FLOODGUARD_SMS_SANDBOX', True)
        if sandbox and settings.AFRICASTALKING_USERNAME != 'sandbox':
            return False, None
        if not sandbox and settings.AFRICASTALKING_USERNAME == 'sandbox':
            return False, None
        sms_endpoint = (
            "https://api.sandbox.africastalking.com/version1/messaging"
            if sandbox else "https://api.africastalking.com/version1/messaging"
        )
        
        payload = {
            'username': settings.AFRICASTALKING_USERNAME,
            'to': profile.phone_number,
            'message': message[:159]  # Ensure within 160 chars
        }
        headers = {
            'apikey': settings.AFRICASTALKING_API_KEY,
            'Content-Type': 'application/x-www-form-urlencoded'
        }
        
        response = requests.post(sms_endpoint, data=payload, headers=headers, timeout=10)
        response.raise_for_status()
        
        recipients = response.json().get('SMSMessageData', {}).get('Recipients', [])
        if not recipients:
            return False, None
        recipient = recipients[0]
        provider_message_id = recipient.get('messageId')
        if not provider_message_id or str(recipient.get('statusCode')) not in {'100', '101', '102'}:
            return False, None

        # Set Redis deduplication key (6 hours)
        client = get_redis_client()
        if client:
            client.setex(redis_key, 6 * 60 * 60, 1)
        
        zone_name = zone.name if zone else getattr(zone, 'name', 'alert')
        logger.info("SMS accepted by provider for %s", zone_name)
        return True, provider_message_id
        
    except Exception as e:
        logger.error(f"Failed to send SMS to {user.username}: {str(e)}")
        return False, None


def _send_email_alert_fallback(user, zone, message, severity_label):
    """Send email alert as fallback when SMS fails or not available."""
    if not getattr(settings, 'FLOODGUARD_EXTERNAL_ALERTS_ENABLED', False):
        return False
    zone_name = zone.name if zone else 'Incident Report'
    try:
        success = send_email_alert(
            recipient_email=user.email,
            subject=f"{severity_label} FLOOD ALERT - {zone_name}",
            template='emails/flood_alert.html',
            context={
                'zone_name': zone_name,
                'message': message,
                'severity': severity_label,
                'risk_score': None,  # Will be retrieved from zone if needed
            }
        )
        if success:
            logger.info(f"Email alert sent to {user.email} for zone {zone_name}")
        return success
    except Exception as e:
        logger.error(f"Failed to send email to {user.username}: {str(e)}")
        return False


@shared_task
def dispatch_manual_alert(zone_id, user_ids, channels, message):
    """
    Manually dispatch alerts to specific users in a zone.
    Used by admin panel for manual alert triggering.

    Args:
        zone_id: ID of the AlertZone
        user_ids: list of User IDs to alert
        channels: list of channels ['sms', 'email']
        message: custom alert message
    """
    try:
        zone = AlertZone.objects.get(id=zone_id)
    except AlertZone.DoesNotExist:
        logger.error(f"AlertZone with id {zone_id} does not exist.")
        return {'error': 'Zone not found'}

    if not user_ids:
        return {'error': 'No users specified'}

    alert_logs_created = []
    failed_count = 0

    for user_id in user_ids:
        try:
            user = User.objects.get(id=user_id, is_active=True)
        except User.DoesNotExist:
            logger.warning(f"User {user_id} not found or inactive, skipping")
            failed_count += 1
            continue

        try:
            profile = user.profile
        except UserProfile.DoesNotExist:
            logger.warning(f"User {user.username} has no profile, skipping")
            failed_count += 1
            continue

        # For manual alerts, we don't use deduplication (test alerts bypass it)
        # But still create a Redis key to prevent accidental duplicate sends within 10 minutes
        redis_key = f"manual_alert:{zone.id}:{user.id}:{int(timezone.now().timestamp() // 600)}"

        delivery_success = False
        provider_message_id = None

        # Try SMS if requested
        if 'sms' in channels and profile.phone_number and profile.sms_enabled:
            delivery_success, provider_message_id = _send_sms_alert(user, zone, message, redis_key)

        # Try Email if requested and SMS didn't succeed (or email also requested)
        if 'email' in channels and user.email:
            email_success = _send_email_alert_fallback(user, zone, message, 'MANUAL')
            if email_success:
                delivery_success = True
            # If both were attempted, use last channel's status

        # Create AlertLog record
        channel_used = 'SMS' if 'sms' in channels and profile.phone_number else 'Email'
        alert_log = AlertLog.objects.create(
            alert_zone=zone,
            message=message,
            channel=channel_used,
            recipient_count=1,
            triggered_at=timezone.now(),
            delivery_status='sent' if delivery_success else 'failed',
            provider_message_id=provider_message_id,
        )
        alert_logs_created.append(alert_log)

        if not delivery_success:
            failed_count += 1

    logger.info(f"Manual alert dispatch completed for zone {zone.name}. Sent: {len(alert_logs_created) - failed_count}, Failed: {failed_count}")

    return {
        'zone_id': zone_id,
        'zone_name': zone.name,
        'total_targeted': len(user_ids),
        'success_count': len(alert_logs_created) - failed_count,
        'failed_count': failed_count,
        'logs_created': len(alert_logs_created)
    }


@shared_task
def generate_7day_forecasts():
    """Store a daily, uncalibrated river-discharge risk index for active zones."""
    from core.data_sources.forecast import ForecastUnavailable, daily_discharge
    from core.models import FloodPrediction
    from django.db import transaction

    written = 0
    for zone in AlertZone.objects.filter(is_active=True):
        centroid = zone.polygon.centroid
        try:
            discharges = daily_discharge(centroid.y, centroid.x)
        except ForecastUnavailable:
            logger.warning("Daily river forecast unavailable for zone %s", zone.id)
            continue

        now = timezone.now()
        with transaction.atomic():
            for day, discharge in discharges.items():
                if day < now.date() or discharge is None:
                    continue
                FloodPrediction.objects.update_or_create(
                    zone=zone,
                    target_date=day,
                    defaults={
                        'risk_score': calculate_discharge_risk(discharge),
                        'water_level_metres': None,
                        'river_discharge_m3s': discharge,
                        'confidence': 0.0,
                        'metadata': {
                            'source': 'open_meteo_flood',
                            'method': 'uncalibrated_discharge_index',
                            'fetched_at': now.isoformat(),
                        },
                    },
                )
                written += 1
    return written


def calculate_discharge_risk(discharge):
    if discharge <= 0:
        return 0.05
    if discharge < 3:
        return 0.05 + (discharge / 3.0) * 0.20
    if discharge < 10:
        return 0.25 + ((discharge - 3.0) / 7.0) * 0.30
    if discharge < 30:
        return 0.55 + ((discharge - 10.0) / 20.0) * 0.25
    if discharge < 80:
        return 0.80 + ((discharge - 30.0) / 50.0) * 0.15
    return 0.98


@shared_task
def expire_manual_overrides():
    AlertZone.objects.filter(
        manual_override_active=True,
        manual_override_until__lt=timezone.now()
    ).update(manual_override_active=False, manual_override_until=None)


@shared_task
def sync_dynamic_zones():
    """
    Periodic task to maintain dynamic zones based on recent user activity.
    - Marks zones as inactive if no checkins in 30 days
    - Merges overlapping low-activity zones
    - Ensures all zones have recent risk scores
    """
    from datetime import timedelta
    
    cutoff = timezone.now() - timedelta(days=30)
    
    # Find zones with no recent activity
    stale_zones = AlertZone.objects.filter(
        updated_at__lt=cutoff,
        is_active=True
    )
    
    deactivated = 0
    for zone in stale_zones:
        recent_activity = zone.activities.filter(created_at__gte=cutoff).exists()
        if not recent_activity:
            zone.is_active = False
            zone.save(update_fields=['is_active', 'updated_at'])
            deactivated += 1
    
    logger.info(f"Deactivated {deactivated} stale zones")
    
    # Refresh risk scores for active zones
    active_zones = AlertZone.objects.filter(is_active=True)[:50]
    refreshed = 0
    for zone in active_zones:
        try:
            fetch_flood_api.delay(zone.id)
            refreshed += 1
        except Exception as e:
            logger.error(f"Failed to queue refresh for zone {zone.id}: {e}")
    
    logger.info(f"Queued risk refresh for {refreshed} active zones")
    return {'deactivated': deactivated, 'refreshed': refreshed}


@shared_task
def update_h3_risk_scores():
    """
    Update H3 cell risk scores from current AlertZone data.
    This enables fast flood-risk lookups for route planning.
    """
    from django.core.cache import cache
    from core.h3_risk import _get_h3_resolution
    from core.zoning.h3_intelligence import normalize_risk_score, update_cell_risk
    
    zones = AlertZone.objects.filter(is_active=True)
    total_cells = 0
    
    for zone in zones:
        try:
            # Get zone centroid and extent
            centroid = zone.polygon.centroid
            lat, lon = centroid.y, centroid.x
            resolution = _get_h3_resolution(lat, lon)
            
            # Get H3 cells covering this zone
            import h3
            # Get boundary coordinates from polygon
            coords = list(zone.polygon.coords[0]) if hasattr(zone.polygon, 'coords') and zone.polygon.coords else []
            if not coords:
                continue
            
            # Build GeoJSON for polygon_to_cells
            geojson = {'type': 'Polygon', 'coordinates': [coords]}
            h3shape = h3.geo_to_h3shape(geojson)
            h3_cells = set(h3.h3shape_to_cells(h3shape, resolution))
            
            # Only cells covered by the zone receive its risk. Expanding the
            # result with a k-ring incorrectly marks surrounding areas.
            for cell in h3_cells:
                risk = normalize_risk_score(zone.risk_score)
                update_cell_risk(cell, risk)
                cache.set(f"h3:{cell}:risk_score", risk, 3600)
                total_cells += 1
                
        except Exception as e:
            logger.error(f"Failed to update H3 cells for zone {zone.id}: {e}")
            continue
    
    logger.info(f"Updated {total_cells} H3 cells from {zones.count()} zones")
    return {'cells_updated': total_cells, 'zones_processed': zones.count()}


@shared_task
def update_forecast_cache():
    """Cache the same validated timeline used by the on-demand endpoint."""
    import h3
    from django.core.cache import cache
    from core.cache_keys import cache_key
    from core.data_sources.forecast import ForecastUnavailable, cell_timeline
    from core.h3_risk import get_risk_for_h3_cell, _get_risk_level_label
    from core.models import H3Cell

    cells = H3Cell.objects.order_by('-current_risk_score')[:50]
    cached_count = 0
    for cell in cells:
        current_risk = get_risk_for_h3_cell(cell.h3_index) or 0.0
        try:
            lat, lon = h3.cell_to_latlng(cell.h3_index)
            timeline = cell_timeline(lat, lon, current_risk)
        except (ForecastUnavailable, ValueError):
            logger.warning("Cell forecast unavailable for %s", cell.h3_index)
            continue

        cache.set(cache_key('timeline-v2', cell.h3_index), {
            'h3_index': cell.h3_index,
            'current_risk_score': round(current_risk, 3),
            'current_risk_level': _get_risk_level_label(current_risk),
            'forecast_status': 'experimental',
            'timeline': timeline,
        }, 300)
        cached_count += 1
    return {'cells_cached': cached_count, 'entries_cached': cached_count}


@shared_task
def refresh_kenya_weather_screening():
    from .county_screening import county_screening

    return county_screening(refresh=True)["status"]
