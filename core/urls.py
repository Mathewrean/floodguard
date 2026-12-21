from django.urls import include, path
from django.views.generic import TemplateView
from rest_framework.authtoken.views import obtain_auth_token
from rest_framework.routers import DefaultRouter
from . import views
from .views import AlertZoneViewSet, FloodReadingViewSet, IncidentReportViewSet, AlertLogViewSet, FloodPredictionViewSet

router = DefaultRouter()
router.register(r'zones', AlertZoneViewSet)
router.register(r'readings', FloodReadingViewSet)
router.register(r'reports', IncidentReportViewSet)
router.register(r'alerts', AlertLogViewSet)
router.register(r'predictions', FloodPredictionViewSet)

urlpatterns = [
    # Landing page and user interface routes
    path('', views.landing_index, name='landing_index'),
    path('about/', views.about, name='about'),
    path('impact/', views.impact_page, name='impact'),
    path('viability/', views.viability_page, name='viability'),
    path('login/', views.login_view, name='login'),
    path('register/', views.register_view, name='register'),
    path('logout/', views.logout_view, name='logout'),
    path('dashboard/', views.dashboard_redirect, name='dashboard_redirect'),
    path('dashboard/citizen/', views.citizen_dashboard, name='citizen_dashboard'),
    path('dashboard/authority/', views.authority_dashboard, name='authority_dashboard'),
    path('dashboard/admin/monitoring/', views.admin_kenya_monitoring, name='admin_kenya_monitoring'),
    path('dashboard/admin/monitoring/places/', views.admin_kenya_monitoring_places, name='admin_kenya_monitoring_places'),
    path('dashboard/admin/', views.admin_dashboard, name='admin_dashboard'),
    path('authority/', views.authority_dashboard, name='authority_redirect'),
    path('admin-dashboard/', views.admin_dashboard, name='admin_dashboard_redirect'),
    path('dashboard/decision-support/', views.decision_support, name='decision_support'),
    path('reports/submit/', views.report_submit, name='report_submit'),
    path('reports/', views.report_list, name='report_list'),
    path('alerts/history/', views.alert_history, name='alert_history'),
    path('map/', views.map_view, name='map_view'),
    path('map-selection/', views.map_selection_view, name='map_selection'),
    path('safe-route/', views.safe_route_page, name='safe_route'),
    path('gis/', views.gis_dashboard, name='gis_dashboard'),
    path('health/', views.health_view, name='health'),
    path('favicon.ico', views.favicon_view, name='favicon'),
    path('service-worker.js', views.service_worker_view, name='service-worker'),
    path('sw.js', views.service_worker_view, name='sw'),
    path('manifest.json', views.manifest_view, name='manifest'),
    
    # API routes (versioned)
    path('api-token-auth/', obtain_auth_token, name='api_token_auth'),
    path('api/v1/stats/', views.stats_view, name='stats'),
    path('api/v1/impact/', views.impact_stats, name='api-impact'),
    path('api/v1/milestones/', views.milestones_list, name='api-milestones'),
    path('api/v1/beneficiaries/', views.beneficiaries_list, name='api-beneficiaries'),
    path('api/v1/data-sources/', views.data_sources_view, name='data-sources'),
    path('api/v1/ai-analysis/', views.ai_flood_analysis, name='ai-analysis'),
    path('api/v1/kenya-basins/', views.api_kenya_basins, name='api-kenya-basins'),
    path('api/v1/kenya-screening/', views.api_kenya_screening, name='api-kenya-screening'),
    path('api/v1/location-coverage/', views.api_location_coverage, name='api-location-coverage'),
    path('api/v1/safe-route/', views.safe_route_view, name='safe-route'),
    path('api/v1/safe-route/snap/', views.snap_coordinate_view, name='safe-route-snap'),
    path('api/v1/dynamic-zone/', views.dynamic_zone_check, name='dynamic-zone'),
    path('api/v1/user-zone/', views.api_user_zone, name='user-zone'),
    path('api/v1/dashboard/stats/', views.api_dashboard_stats, name='api-dashboard-stats'),
    path('api/v1/global-search/', views.api_global_search, name='api-global-search'),
    path('api/v1/nearby-zones/', views.api_nearby_zones, name='api-nearby-zones'),
    path('api/v1/zone-selection/', views.api_zone_selection, name='api-zone-selection'),
    path('api/v1/h3-cells/', views.api_h3_cells, name='api-h3-cells'),
    path('api/v1/h3-cells/<str:h3_index>/children/', views.api_h3_cell_children, name='api-h3-cell-children'),
    path('api/v1/h3-cells/<str:h3_index>/parent/', views.api_h3_cell_parent, name='api-h3-cell-parent'),
    path('api/v1/h3-cells/<str:h3_index>/timeline/', views.api_h3_cell_timeline, name='api-h3-cell-timeline'),
    path('api/v1/flood-propagation/', views.api_flood_propagation, name='api-flood-propagation'),
    path('api/v1/geocode/', views.api_geocode_nominatim, name='api-geocode'),
    path('api/v1/emergency-services/', views.api_emergency_services, name='api-emergency-services'),
    path('api/v1/coordinate-analysis/', views.api_coordinate_risk_analysis, name='api-coordinate-analysis'),
    path('api/v1/current-location-analysis/', views.api_current_location_analysis, name='api-current-location-analysis'),
    path('api/v1/reports/responder-alerts/', IncidentReportViewSet.as_view({'get': 'responder_alerts'}), name='api-responder-alerts'),
    path('api/v1/', include(router.urls)),
]
