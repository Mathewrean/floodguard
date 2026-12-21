/**
 * Admin Dashboard - Global Command Center
 * Handles global map, heatmap, zone monitoring, real-time alerts
 */

let adminMap = null;
let zonesLayer = null;
let heatmapLayer = null;
let zoneMarkers = [];
let isSidebarCollapsed = false;
let userLatLng = null;
const ADMIN_KENYA_BOUNDS = [[-4.7, 33.9], [5.3, 42.0]];
const ADMIN_NAIROBI_CENTER = [-1.2864, 36.8172];

async function adminApiData(url, maxAge = 10000) {
    if (window.cachedFetch) return window.cachedFetch(url, maxAge);
    const response = await fetch(url);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
}

function getRiskBand(score) {
    if (typeof window.getRiskBand === 'function') {
        return window.getRiskBand(score);
    }
    const value = Number(score) || 0;
    if (value >= 0.85) return { label: 'CRITICAL', colour: '#7F1D1D', className: 'critical' };
    if (value >= 0.70) return { label: 'HIGH RISK', colour: '#DC2626', className: 'high' };
    if (value >= 0.40) return { label: 'MODERATE', colour: '#D97706', className: 'warning' };
    return { label: 'SAFE', colour: '#059669', className: 'safe' };
}

function initSidebarToggle() {
    const sidebar = document.querySelector('.dashboard-sidebar');
    const toggleBtn = document.getElementById('sidebar-toggle');
    const dashboard = document.querySelector('.admin-dashboard .dashboard-content');
    if (!sidebar || !toggleBtn) return;

    const applyState = (collapsed) => {
        isSidebarCollapsed = collapsed;
        if (collapsed) {
            sidebar.classList.add('collapsed');
            dashboard.classList.add('sidebar-collapsed');
            toggleBtn.setAttribute('aria-expanded', 'false');
            toggleBtn.textContent = '☰';
        } else {
            sidebar.classList.remove('collapsed');
            dashboard.classList.remove('sidebar-collapsed');
            toggleBtn.setAttribute('aria-expanded', 'true');
            toggleBtn.textContent = '✕';
        }
    };

    toggleBtn.addEventListener('click', () => {
        applyState(!isSidebarCollapsed);
    });

    const navToggle = document.querySelector('.dashboard-nav-toggle');
    if (navToggle) {
        navToggle.addEventListener('click', () => {
            applyState(false);
            navToggle.setAttribute('aria-expanded', 'true');
        });
    }
}

// Initialize admin dashboard
document.addEventListener('DOMContentLoaded', function() {
    initSidebarToggle();
    initAdminTabs();
    initAdminMap();
    fetchZones();
    fetchDashboardStats();
    fetchDataSources();
    document.getElementById('fg-view-all-alerts')?.addEventListener('click', () => {
        const tab = document.getElementById('tab-alerts');
        tab?.click();
        tab?.focus();
    });

    document.getElementById('fg-refresh-monitoring')?.addEventListener('click', () => loadKenyaMonitoring(true));
    document.getElementById('fg-review-alerts')?.addEventListener('click', () => {
        const tab = document.getElementById('tab-alerts');
        tab?.click();
        tab?.focus();
    });

    // Setup controls
    const showHeatmap = document.getElementById('show-heatmap');
    const showClusters = document.getElementById('show-clusters');
    if (showHeatmap) showHeatmap.addEventListener('change', toggleHeatmap);
    if (showClusters) showClusters.addEventListener('change', toggleClusters);

    // WebSocket handles real-time changes; polling is a fallback.
    const zonesInterval = setInterval(fetchZones, 60000);
    const statsInterval = setInterval(fetchDashboardStats, 30000);
    const dataInterval = setInterval(fetchDataSources, 30000);

    // Store intervals for cleanup if needed
    window._adminIntervals = [zonesInterval, statsInterval, dataInterval];
});

function initAdminTabs() {
    const tabs = document.querySelectorAll('.admin-tab');
    tabs.forEach(tab => {
        tab.addEventListener('click', function() {
            const view = this.dataset.view;
            tabs.forEach(t => {
                const active = t.dataset.view === view;
                t.classList.toggle('active', active);
                t.setAttribute('aria-selected', String(active));
            });
            document.querySelectorAll('.admin-tab-content').forEach(content => {
                content.classList.remove('active');
            });
            const target = document.getElementById(`tab-content-${view}`);
            if (target) target.classList.add('active');
            if (view === 'overview' && adminMap) adminMap.invalidateSize();
            if (view === 'monitoring') loadKenyaMonitoring();
        });
    });
}

async function loadKenyaMonitoring(force = false) {
    const panel = document.getElementById('tab-content-monitoring');
    if (!panel || panel.dataset.loading === 'true' || (!force && panel.dataset.loaded === 'true')) return;
    const state = document.getElementById('fg-monitoring-status');
    const output = document.getElementById('fg-monitoring-records');
    const reload = document.getElementById('fg-refresh-monitoring');
    panel.dataset.loading = 'true';
    reload.disabled = true;
    state.textContent = 'Loading the latest saved records…';
    try {
        const response = await fetch(panel.dataset.monitoringUrl, { cache: 'no-store', credentials: 'same-origin' });
        if (!response.ok || response.redirected) throw new Error('Monitoring unavailable');
        // This is a same-origin, admin-authenticated template with Django autoescaping.
        output.innerHTML = await response.text();
        panel.dataset.loaded = 'true';
        state.textContent = '';
        output.querySelector('#fg-monitor-place-search')?.addEventListener('submit', event => {
            event.preventDefault();
            findMonitoringPlace(panel, new FormData(event.currentTarget).get('q'));
        });
    } catch {
        output.replaceChildren();
        panel.dataset.loaded = 'false';
        state.textContent = 'Monitoring records are unavailable. Reload the snapshot to retry.';
    } finally {
        reload.disabled = false;
        panel.dataset.loading = 'false';
    }
}

let placeSearchRequest = 0;
async function findMonitoringPlace(panel, query) {
    const token = ++placeSearchRequest;
    const status = panel.querySelector('#fg-monitor-place-status');
    const list = panel.querySelector('#fg-monitor-place-results');
    status.textContent = 'Checking the Kenya place index…';
    list.replaceChildren();
    try {
        const endpoint = new URL(panel.dataset.placeUrl, window.location.origin);
        endpoint.searchParams.set('q', query);
        const response = await fetch(endpoint, { cache: 'no-store', credentials: 'same-origin' });
        if (!response.ok || response.redirected) throw new Error('Place lookup unavailable');
        const { places } = await response.json();
        if (token !== placeSearchRequest) return;
        for (const place of places) {
            const item = document.createElement('li');
            const link = document.createElement('a');
            const map = new URL('/gis/', window.location.origin);
            map.search = new URLSearchParams({ view: 'place', lat: place.lat, lon: place.lon }).toString();
            link.href = map.href;
            link.textContent = `${place.name} (${place.lat}, ${place.lon}) · Check mapped coverage`;
            item.append(link);
            list.append(item);
        }
        status.textContent = places.length ? '' : 'No matching place in the index. Try a nearby town.';
    } catch {
        if (token === placeSearchRequest) status.textContent = 'Place lookup is unavailable. Try again.';
    }
}

function initAdminMap() {
    const mapEl = document.getElementById('admin-map');
    if (!mapEl || typeof L === 'undefined') return;
    
    adminMap = L.map('admin-map');
    setAdminMapView('kenya');
    document.querySelectorAll('[data-admin-map-view]').forEach(button => {
        button.addEventListener('click', () => setAdminMapView(button.dataset.adminMapView));
    });
    
    addBasemap(adminMap, 0);
    
    // Add scale control
    L.control.scale({ position: 'bottomright' }).addTo(adminMap);
}

function addBasemap(map, index) {
    const BASEMAPS = [
        {
            url: 'https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png',
            options: { subdomains: 'abcd', maxZoom: 19, attribution: '&copy; OpenStreetMap &copy; CARTO' }
        },
        {
            url: 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
            options: { maxZoom: 19, attribution: '&copy; OpenStreetMap' }
        }
    ];
    
    const provider = BASEMAPS[index] || BASEMAPS[0];
    const layer = L.tileLayer(provider.url, provider.options).addTo(map);
    
    layer.on('tileerror', () => {
        if (index + 1 < BASEMAPS.length && !map._fallbackBasemapLoaded) {
            map._fallbackBasemapLoaded = true;
            map.removeLayer(layer);
            addBasemap(map, index + 1);
        }
    });
}

function fetchZones() {
    cachedFetch('/api/v1/zones/?limit=500')
        .then(data => {
            const zones = Array.isArray(data) ? data : (data.results || []);
            renderZones(zones);
        })
        .catch(err => console.error('Failed to fetch zones:', err));
}

function renderZones(zones) {
    if (!adminMap) return;
    
    // Clear existing layers
    if (zonesLayer) adminMap.removeLayer(zonesLayer);
    zonesLayer = L.layerGroup().addTo(adminMap);
    zoneMarkers = [];
    
    zones.forEach(zone => {
        const score = Number(zone.risk_score || 0);
        const band = getRiskBand(score);
        
        // Draw polygon with enhanced styling
        const polygon = L.geoJSON(zone.polygon, {
            style: function(feature) {
                return zoneStyle(score, false);
            }
        }).bindPopup(`
            <strong>${escapeHTML(zone.name)}</strong><br>
            Risk: ${(score * 100).toFixed(1)}%<br>
            Threshold: ${(zone.risk_threshold * 100).toFixed(1)}%<br>
            Status: ${band.label}<br>
            <button onclick="triggerOverride(${zone.id})" class="btn btn-sm">Override</button>
            <button onclick="triggerDispatch(${zone.id})" class="btn btn-sm btn-accent">Send Alert</button>
        `);
        
        // Store original style for hover reset
        polygon.riskScore = score;
        polygon.originalStyle = zoneStyle(score, false);
        
        // Hover: bring to front and dim others
        polygon.on('mouseover', function() {
            this.setStyle(zoneStyle(score, true));
            this.bringToFront();
            // Dim all other zones
            zonesLayer.eachLayer(other => {
                if (other !== polygon && other.setStyle) {
                    other.setStyle({ fillOpacity: 0.06, weight: 1 });
                }
            });
        });
        
        polygon.on('mouseout', function() {
            this.setStyle(this.originalStyle);
            // Restore all zones
            zonesLayer.eachLayer(other => {
                if (other.setStyle && other.originalStyle) {
                    other.setStyle(other.originalStyle);
                }
            });
        });
        
        polygon.addTo(zonesLayer);
        
        // Calculate centroid for heatmap point
        if (zone.polygon && zone.polygon.centroid) {
            const centroid = zone.polygon.centroid;
            zoneMarkers.push({
                lat: centroid.y,
                lng: centroid.x,
                intensity: score,
                zone: zone
            });
        }
    });
    
    // Update heatmap if enabled
    if (document.getElementById('show-heatmap').checked) {
        updateHeatmap();
    }
}

function setAdminMapView(area) {
    if (!adminMap) return;
    if (area === 'nairobi') {
        adminMap.setView(ADMIN_NAIROBI_CENTER, 12);
    } else {
        adminMap.fitBounds(ADMIN_KENYA_BOUNDS, { padding: [16, 16] });
    }
}

function zoneColour(score) {
    return getRiskBand(score).colour;
}

function zoneStyle(score, isHovered = false) {
    const baseColor = zoneColour(score);
    return {
        color: isHovered ? '#ffffff' : baseColor,
        weight: isHovered ? 4 : 3,
        fillColor: baseColor,
        fillOpacity: isHovered ? 0.25 : 0.12,
        dashArray: score > 0.7 ? null : (score > 0.4 ? '8, 4' : '2, 4'),
        className: 'zone-polygon'
    };
}

function zoneStatus(score) {
    return getRiskBand(score).label;
}

function toggleHeatmap() {
    if (document.getElementById('show-heatmap').checked) {
        updateHeatmap();
    } else if (heatmapLayer) {
        adminMap.removeLayer(heatmapLayer);
        heatmapLayer = null;
    }
}

function updateHeatmap() {
    if (!adminMap || !document.getElementById('show-heatmap').checked) return;
    
    if (heatmapLayer) adminMap.removeLayer(heatmapLayer);
    
    // Simple circle-based heatmap simulation
    const points = zoneMarkers.map(m => [m.lat, m.lng, m.intensity]);
    
    heatmapLayer = L.layerGroup();
    points.forEach(point => {
        const [lat, lng, intensity] = point;
        const radius = 30000 * intensity + 10000; // 10-40km radius based on risk
        const color = getRiskBand(intensity).colour;
        
        L.circle([lat, lng], {
            radius: radius,
            color: color,
            fillColor: color,
            fillOpacity: 0.25 * intensity,
            weight: 1
        }).addTo(heatmapLayer);
    });
    
    heatmapLayer.addTo(adminMap);
}

function toggleClusters() {
    // Cluster visualization toggle
    if (zonesLayer) {
        zonesLayer.eachLayer(layer => {
            if (layer.options && layer.options.cluster) {
                layer.setStyle({ opacity: document.getElementById('show-clusters').checked ? 1 : 0.3 });
            }
        });
    }
}

function fetchDashboardStats() {
    cachedFetch('/api/v1/dashboard/stats/')
        .then(stats => {
            const totalZones = document.getElementById('total-zones');
            const highRiskZones = document.getElementById('high-risk-zones');
            const criticalZones = document.getElementById('critical-zones');
            const pendingReports = document.getElementById('pending-reports');
            if (totalZones) totalZones.textContent = stats.total_zones || 0;
            if (highRiskZones) highRiskZones.textContent = stats.high_risk_zones || 0;
            if (criticalZones) criticalZones.textContent = stats.critical_zones || 0;
            if (pendingReports) pendingReports.textContent = stats.reports_this_week || 0;
        })
        .catch(err => console.error('Failed to fetch stats:', err));
}

function fetchDataSources() {
    adminApiData('/api/v1/data-sources/', 30000)
        .then(data => renderDataSources(data))
        .catch(err => {
            console.error('Failed to fetch data sources:', err);
            const summary = document.getElementById('data-sources-summary');
            const activeEl = document.getElementById('data-sources-active');
            const confidenceEl = document.getElementById('data-confidence');
            if (summary) summary.textContent = 'Authentication required for source status';
            if (activeEl) activeEl.textContent = '--/6';
            if (confidenceEl) {
                confidenceEl.textContent = 'Configuration unavailable';
                confidenceEl.className = 'status-badge pending';
            }
        });
}

function renderDataSources(data) {
    const sources = data.sources || [];
    const active = data.active_sources || sources.filter(source => source.configured).length;
    const total = sources.length || 6;
    const weatherNames = ['openweather', 'tomorrow_io', 'weather_api'];
    const satelliteNames = ['nasa_gpm', 'google_earth_engine'];
    const weatherActive = sources.filter(source => weatherNames.includes(source.name) && source.configured).length;
    const satelliteActive = sources.filter(source => satelliteNames.includes(source.name) && source.configured).length;

    const activeEl = document.getElementById('data-sources-active');
    const summaryEl = document.getElementById('data-sources-summary');
    const confidenceEl = document.getElementById('data-confidence');
    const openMeteoEl = document.getElementById('source-open-meteo');
    const weatherEl = document.getElementById('source-weather-count');
    const satelliteEl = document.getElementById('source-satellite-count');
    const listEl = document.getElementById('data-sources-list');

    if (activeEl) activeEl.textContent = `${active}/${total}`;
    if (summaryEl) summaryEl.textContent = `${active} of ${total} providers configured`;
    if (confidenceEl) {
        confidenceEl.textContent = 'Setup status only';
        confidenceEl.className = 'status-badge pending';
    }
    if (openMeteoEl) openMeteoEl.textContent = sources.find(source => source.name === 'open_meteo')?.configured ? 'Configured' : 'Not configured';
    if (weatherEl) weatherEl.textContent = `${weatherActive}/3`;
    if (satelliteEl) satelliteEl.textContent = `${satelliteActive}/2`;
    if (listEl) {
        listEl.innerHTML = sources.map(source => {
            const label = source.configured ? 'configured' : 'needs key';
            return `<span class="status-badge ${source.configured ? 'verified' : 'pending'}">${escapeHTML(source.name)}: ${label}</span>`;
        }).join(' ');
    }
}

// Override modal
function triggerOverride(zoneId) {
    document.getElementById('override-zone-id').value = zoneId;
    document.getElementById('override-modal').style.display = 'block';
}

function closeOverrideModal() {
    document.getElementById('override-modal').style.display = 'none';
}

// Dispatch alert modal
function triggerDispatch(zoneId) {
    document.getElementById('dispatch-zone-id').value = zoneId;
    document.getElementById('dispatch-result').style.display = 'none';
    document.getElementById('dispatch-message').value = '';
    document.getElementById('dispatch-test-mode').checked = true;
    // Reset channels to default (SMS checked, Email unchecked)
    document.querySelectorAll('input[name="channels"]').forEach(cb => {
        cb.checked = (cb.value === 'sms');
    });
    document.getElementById('dispatch-modal').style.display = 'block';
}

function closeDispatchModal() {
    document.getElementById('dispatch-modal').style.display = 'none';
}

document.getElementById('dispatch-form').addEventListener('submit', async function(event) {
    event.preventDefault();
    const zoneId = document.getElementById('dispatch-zone-id').value;
    const channels = Array.from(this.querySelectorAll('input[name="channels"]:checked'), box => box.value);
    const test_mode = document.getElementById('dispatch-test-mode').checked;
    const test_message = document.getElementById('dispatch-message').value.trim();
    const result = document.getElementById('dispatch-result');
    const button = event.submitter || this.querySelector('[type="submit"]');
    if (button?.disabled) return;
    result.style.display = 'block';
    result.style.whiteSpace = 'pre-line';
    result.setAttribute('role', 'status');
    result.textContent = 'Checking the alert request…';
    if (button) button.disabled = true;
    try {
        const response = await fetch(`/api/v1/zones/${zoneId}/dispatch_alert/`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken') },
            body: JSON.stringify({ channels, test_mode, test_message }),
        });
        const data = await response.json();
        result.className = response.ok ? 'alert alert-success' : 'alert alert-error';
        if (data.status === 'preview') {
            result.textContent = `Preview only. Nothing was sent.
Eligible recipients: ${data.target_user_count}
${data.message}`;
        } else if (data.status === 'queued') {
            result.textContent = `Queued for ${data.target_user_count} eligible recipient(s). Delivery is not confirmed.`;
        } else {
            result.textContent = data.error || data.detail ||
                (data.status === 'no_eligible_recipients' ? 'No eligible recipients. Nothing was sent.' : 'Could not queue the alert.');
        }
    } catch {
        result.className = 'alert alert-error';
        result.textContent = 'Request outcome unavailable. Check the alert history before retrying.';
    } finally {
        if (button) button.disabled = false;
    }
});

document.getElementById('override-form').addEventListener('submit', function(e) {
    e.preventDefault();
    const zoneId = document.getElementById('override-zone-id').value;
    const duration = parseInt(document.getElementById('override-duration').value);

    fetch(`/api/v1/zones/${zoneId}/manual_override/`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCookie('csrftoken')
        },
        body: JSON.stringify({
            active: true,
            duration_hours: duration
        })
    })
    .then(r => r.json())
    .then(data => {
        if (data.status === 'updated') {
            closeOverrideModal();
            fetchZones(); // Refresh map
            showToast('Override activated', 'success');
        } else {
            showToast('Failed to set override', 'error');
        }
    })
    .catch(err => {
        console.error(err);
        showToast('Error setting override', 'error');
    });
});

function showToast(message, type = 'info') {
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    toast.textContent = message;
    document.body.appendChild(toast);
    setTimeout(() => toast.remove(), 3000);
}
