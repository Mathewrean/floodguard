// FloodGuard GIS Dashboard - H3-based Dynamic Risk Zoning
// Implements modern GIS flood intelligence with location search and safe route integration

const RISK_COLORS = Object.freeze({
    EXTREME: { label: 'Extreme', threshold: 0.95, color: '#751f38', opacity: 0.60, range: '0.95–1.00' },
    CRITICAL: { label: 'Critical', threshold: 0.85, color: '#a82c35', opacity: 0.50, range: '0.85–0.94' },
    HIGH: { label: 'High', threshold: 0.70, color: '#bd5126', opacity: 0.45, range: '0.70–0.84' },
    MODERATE: { label: 'Moderate', threshold: 0.40, color: '#9b6117', opacity: 0.32, range: '0.40–0.69' },
    LOW: { label: 'Low index', threshold: 0.20, color: '#466e87', opacity: 0.24, range: '0.20–0.39' },
    SAFE: { label: 'Very low index', threshold: 0, color: '#597078', opacity: 0.17, range: 'Below 0.20' },
});
const UNKNOWN_RISK = { label: 'Unknown', color: '#59616a', opacity: 0.13 };

function getGisRiskBand(score) {
    if (score === null || score === undefined || score === '' || !Number.isFinite(Number(score))) {
        return { colour: UNKNOWN_RISK.color, label: UNKNOWN_RISK.label };
    }
    const band = Object.values(RISK_COLORS).find(level => Number(score) >= level.threshold) || UNKNOWN_RISK;
    return { colour: band.color, label: band.label };
}

let gisMap = null;
let h3Layer = null;
let h3GridLayer = null;
let userMarker = null;
let selectedCell = null;
let accuracyCircle = null;
let routePick = null;
let locationRequest = 0;
const routePins = {};
let routeState = { origin: null, destination: null, profile: 'balanced' };
let layerVisibility = {
    flood: true,
    satellite: false,
};
let searchMarkers = [];

// Initialize the GIS dashboard
async function initGisDashboard() {
    const mapEl = document.getElementById('gis-map');
    if (!mapEl || typeof L === 'undefined') return;

    gisMap = L.map('gis-map', {
        center: [0.2, 37.8],
        zoom: 6,
        minZoom: 2,
        maxZoom: 19,
    });

    const params = new URLSearchParams(window.location.search);
    setGisViewport(params.get('view') || 'kenya');

    // Add English-labeled base layer (Esri World Street Map shows English labels globally)
    const streetLayer = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}', {
        attribution: 'Tiles &copy; Esri',
        maxZoom: 19,
    }).addTo(gisMap);

    // Add satellite layer
    const satelliteLayer = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', {
        attribution: 'Tiles &copy; Esri',
        maxZoom: 19,
    });

    // Layer control
    const baseLayers = { 'Street Map': streetLayer, 'Satellite': satelliteLayer };
    L.control.layers(baseLayers, {}, { position: 'topright' }).addTo(gisMap);

    // Add scale control
    L.control.scale({ position: 'bottomright', metric: true, imperial: false }).addTo(gisMap);

    // Add compass control
    addCompassControl();

    // Bind UI events
    bindGisControls();

    // Render risk legend
    renderRiskLegend();
    if (params.get('view') === 'place') {
        const rawLat = params.get('lat');
        const rawLon = params.get('lon');
        const lat = Number(rawLat);
        const lon = Number(rawLon);
        if (rawLat?.trim() && rawLon?.trim() &&
            Number.isFinite(lat) && Math.abs(lat) <= 90 &&
            Number.isFinite(lon) && Math.abs(lon) <= 180) {
            userMarker = L.marker([lat, lon], { title: 'Named-place reference point' }).addTo(gisMap);
            gisMap.setView([lat, lon], 13);
            checkLocationRisk(lat, lon);
        }
    } else if (!params.has('view')) {
        locateIfAlreadyAllowed();
    }

    // Load zones, readings, and the actual H3 risk cells for the initial viewport.
    await Promise.all([loadZones(), loadReadings()]);
    await loadH3Cells();

    // Re-fetch on zoom with animated transition
    let zoomDebounce;
    gisMap.on('zoomend', () => {
        clearTimeout(zoomDebounce);
        zoomDebounce = setTimeout(() => {
            loadH3CellsWithAnimation();
        }, 300);
    });
    gisMap.on('moveend', debounce(loadH3Cells, 350));
    
    // Connect WebSocket for live updates
    connectFloodMapSocket();
}

function renderRiskLegend() {
    const legendEl = document.getElementById('gis-risk-bands');
    if (!legendEl) return;
    legendEl.innerHTML = Object.values(RISK_COLORS).map(({ label, color, range }) =>
        `<li class="gis-legend-item"><span class="gis-legend-swatch" style="background:${color}" aria-hidden="true"></span>
        <strong>${label}</strong><span class="gis-legend-range">${range}</span></li>`
    ).join('');
}

async function locateIfAlreadyAllowed() {
    if (!navigator.permissions?.query || !navigator.geolocation) return;
    try {
        const permission = await navigator.permissions.query({ name: 'geolocation' });
        if (permission.state === 'granted' && locationRequest === 0 && !routePick) {
            await useMyLocation(false, true);
        }
    } catch (_) {
        // Some browsers do not expose this permission. The button still works.
    }
}

async function loadH3Cells() {
    if (!gisMap) return;
    const bounds = gisMap.getBounds();
    if (!bounds.isValid()) return;

    const zoom = gisMap.getZoom();
    const isForecast = document.getElementById('gis-forecast-toggle')?.checked || false;
    const forecastHours = document.getElementById('gis-forecast-hours')?.value || '24';
    const showInterpolation = document.getElementById('gis-interpolation-toggle')?.checked;
    const showPropagation = window.propagationState && window.propagationState.active;

    const query = new URLSearchParams({
        min_lat: bounds.getSouth().toFixed(6), min_lon: bounds.getWest().toFixed(6),
        max_lat: bounds.getNorth().toFixed(6), max_lon: bounds.getEast().toFixed(6),
        zoom_level: zoom,
    });

    if (isForecast) {
        query.set('forecast', 'true');
        query.set('forecast_hours', forecastHours);
    }

    if (showInterpolation !== undefined) {
        query.set('interpolation', showInterpolation ? 'true' : 'false');
    }

    try {
        const data = await fetchJSON(`/api/v1/h3-cells/?${query}`);

        if (h3GridLayer) h3GridLayer.remove();
        h3GridLayer = L.layerGroup().addTo(gisMap);

        let splitCount = 0;
        let mergeCount = 0;

        (data.cells || []).forEach(cell => {
            const props = cell.properties || {};
            const score = Number(props.risk_score || 0);
            const isForecastCell = props.forecast_horizon_hours !== undefined;
            const isInterpolated = props.interpolated === true;
            const isPropagated = props.propagated === true;
            const propagationHour = props.propagation_hour;

            const band = RISK_COLORS[props.risk_level] || UNKNOWN_RISK;
            let opacity = isForecastCell ? 0.40 : (band?.opacity || 0.25);

            // Interpolated cells at 65% opacity (0.65 * base)
            if (isInterpolated && !isForecastCell) {
                opacity *= 0.65;
            }

            // Propagated cells at 55% opacity (lighter tint effect)
            if (isPropagated) {
                opacity = 0.55;
            }

            // Hide interpolated cells if toggle is off
            if (!showInterpolation && isInterpolated) {
                return;
            }

            const color = band?.color || '#888888';

            const layer = L.geoJSON(cell, {
                style: {
                    color: color,
                    fillColor: isPropagated ? _lightenColor(color, 30) : color,
                    weight: isForecastCell ? 2 : (props.split_from ? 3 : 1),
                    opacity: isForecastCell ? 1 : 0.6,
                    fillOpacity: opacity,
                    dashArray: isForecastCell ? '5,5' : (props.merged_from ? '4,3' : undefined),
                }
            });

            let popupContent = `<strong>H3 risk cell</strong><br>`;
            popupContent += `Risk index: ${(score * 100).toFixed(0)}/100<br>`;
            popupContent += `Risk Level: ${escapeHTML(band.label)}<br>`;
            popupContent += `Resolution: ${props.resolution} — ${_getResolutionLabel(props.resolution)}<br>`;
            if (isInterpolated) {
                popupContent += `<em>Interpolated estimate</em><br>`;
            }
            if (isForecastCell) {
                popupContent += `Forecast horizon: +${props.forecast_horizon_hours}h<br>`;

            }
            if (isPropagated) {
                popupContent += `Propagated (hour ${propagationHour})<br>`;
                popupContent += `<button onclick="stopSimulation()" class="btn btn-sm btn-secondary" style="margin-top:4px">Stop Simulation</button>`;
            }
            popupContent += `<small>${escapeHTML(props.h3_index)}</small>`;

            if (props.split_from) {
                popupContent += `<br><small style="color:#666">Split from ${escapeHTML(props.split_from)}</small>`;
            }
            if (props.merged_from) {
                popupContent += `<br><small style="color:#666">Merged from ${props.merged_from.length} cells</small>`;
            }

            // Timeline button for single cell
            if (props.risk_level === 'HIGH' || props.risk_level === 'CRITICAL') {
                popupContent += `<br><button onclick="showTimelinePopup('${props.h3_index}')" class="btn btn-sm btn-primary" style="margin-top:4px">View 48h Timeline</button>`;
            }

            layer.options.cellData = props;
            layer.bindPopup(popupContent);
            layer.addTo(h3GridLayer);

            if (props.split_from) splitCount++;
            if (props.merged_from) mergeCount++;
        });

        // Update info panel with split/merge counts
        const scaleLabel = data.scale_label || '';
        if (scaleLabel) {
            const infoPanel = document.querySelector('.gis-panel-content');
            if (infoPanel) {
                const scaleEl = document.getElementById('gis-scale-label');
                if (!scaleEl) {
                    const div = document.createElement('div');
                    div.id = 'gis-scale-label';
                    div.style.cssText = 'padding:8px 16px;font-size:12px;color:#666;border-bottom:1px solid var(--border);';
                    infoPanel.parentNode.insertBefore(div, infoPanel);
                }
                const el = document.getElementById('gis-scale-label');
                if (el) {
                    el.textContent = `${scaleLabel} | ${splitCount} cells split, ${mergeCount} cells merged`;
                }
            }
        }

        if (!layerVisibility.flood) gisMap.removeLayer(h3GridLayer);
    } catch (e) {
        if (e.message && !e.message.includes('Bounding box is too large')) console.warn('Failed to load H3 cells:', e);
    }
}

function _getResolutionLabel(res) {
    const labels = {
        3: 'Country Scale',
        4: 'Regional Scale',
        5: 'District Scale',
        6: 'Neighbourhood Scale',
        7: 'Street Scale',
        8: 'Building Scale',
    };
    return labels[res] || '';
}

function _lightenColor(hex, percent) {
    if (!hex || hex.length < 7) return hex;
    const num = parseInt(hex.replace('#', ''), 16);
    const amt = Math.round(2.55 * percent);
    const R = (num >> 16) + amt;
    const G = (num >> 8 & 0x00FF) + amt;
    const B = (num & 0x0000FF) + amt;
    return '#' + (0x1000000 + (R < 0 ? 0 : R > 255 ? 255 : R) * 0x10000 +
        (G < 0 ? 0 : G > 255 ? 255 : G) * 0x100 +
        (B < 0 ? 0 : B > 255 ? 255 : B)).toString(16).slice(1);
}

async function loadH3CellsWithAnimation() {
    const zoom = gisMap.getZoom();
    const isForecast = document.getElementById('gis-forecast-toggle')?.checked || false;

    // Store old layer for dissolve animation
    const oldLayer = h3GridLayer;
    if (oldLayer) oldLayer.setOpacity(1);

    // Fade out old layer
    if (oldLayer) {
        oldLayer.setOpacity(0);
        setTimeout(() => {
            if (oldLayer && gisMap.hasLayer(oldLayer)) {
                oldLayer.remove();
            }
        }, 300);
    }

    // Load new cells with animation
    await loadH3Cells();

    // Fade in new layer
    if (h3GridLayer) {
        h3GridLayer.setOpacity(0);
        let opacity = 0;
        const fadeIn = setInterval(() => {
            opacity += 0.1;
            if (opacity >= 1) {
                opacity = 1;
                clearInterval(fadeIn);
            }
            h3GridLayer.setOpacity(opacity);
        }, 30);
    }
}

async function showTimelinePopup(h3Index) {
    try {
        const data = await fetchJSON(`/api/v1/h3-cells/${h3Index}/timeline/`);
        const timeline = data.timeline || [];
        if (!timeline.length) return;

        // Simple bar chart using ASCII/dots
        const maxScore = Math.max(0.001, ...timeline.map(t => t.predicted_score));
        const chartHeight = 120;
        const barWidth = 6;
        const gap = 2;
        const chartWidth = timeline.length * (barWidth + gap);

        let barsHtml = '';
        timeline.forEach(t => {
            const barHeight = (t.predicted_score / maxScore) * chartHeight;
            const color = t.predicted_level === 'CRITICAL' ? '#DC2626' :
                         t.predicted_level === 'HIGH' ? '#EA580C' :
                         t.predicted_level === 'MODERATE' ? '#D97706' :
                         t.predicted_level === 'LOW' ? '#16A34A' : '#059669';
            barsHtml += `<div style="display:inline-block;width:${barWidth}px;height:${barHeight}px;background:${color};vertical-align:bottom;margin-right:${gap}px" title="Hour ${t.hour}: ${(t.predicted_score * 100).toFixed(0)}% - ${t.predicted_level}"></div>`;
        });

        const container = document.createElement('div');
        container.style.maxWidth = '500px';
        container.innerHTML = `
            <strong>48h Experimental Risk Outlook</strong><br>
            <small>Not an official warning. River discharge is a daily mean.</small>
            <div style="margin-top:8px">
                <div style="height:${chartHeight}px;vertical-align:bottom;background:rgba(0,0,0,0.05);padding:4px;border-radius:4px">
                    ${barsHtml}
                </div>
            </div>
            <div style="margin-top:8px;font-size:11px;color:#666">
                Base risk: ${(data.current_risk_score * 100).toFixed(0)}% (${data.current_risk_level})
            </div>
            <div style="margin-top:4px;font-size:11px">
                Hover bars for hour-level detail
            </div>
        `;

        if (selectedCell && selectedCell.bindPopup) {
            selectedCell.bindPopup(container).openPopup();
        } else {
            L.popup().setContent(container).setLatLng(gisMap.getCenter()).openOn(gisMap);
        }
    } catch (e) {
        console.warn('Timeline fetch failed:', e);
        const unavailable = document.createElement('div');
        unavailable.textContent = 'Forecast unavailable. This does not mean flood risk is low.';
        if (selectedCell && selectedCell.bindPopup) {
            selectedCell.bindPopup(unavailable).openPopup();
        } else {
            L.popup().setContent(unavailable).setLatLng(gisMap.getCenter()).openOn(gisMap);
        }
    }
}

let propagationState = { active: false, layer: null, intervalId: null };

async function simulatePropagationFromCell(h3Index) {
    if (propagationState.active) return;

    propagationState.active = true;
    propagationState.layer = L.layerGroup().addTo(gisMap);

    try {
        const data = await fetchJSON(`/api/v1/flood-propagation/?seed_cell=${h3Index}&hours=6`);
        const features = data.features || [];
        const byHour = {};
        features.forEach(f => {
            const hour = f.properties.propagation_hour;
            if (!byHour[hour]) byHour[hour] = [];
            byHour[hour].push(f);
        });

        let currentHour = 0;
        const maxHour = Math.max(...Object.keys(byHour).map(h => parseInt(h)));
        propagationState.intervalId = setInterval(() => {
            const hourFeatures = byHour[currentHour];
            if (hourFeatures) {
                hourFeatures.forEach(f => {
                    const props = f.properties;
                    const band = RISK_COLORS[props.risk_level] || { color: '#888', opacity: 0.5 };
                    L.geoJSON(f, {
                        style: {
                            color: _lightenColor(band.color, 30),
                            fillColor: _lightenColor(band.color, 30),
                            weight: 1,
                            opacity: 0.8,
                            fillOpacity: 0.55,
                        }
                    }).addTo(propagationState.layer);
                });
            }
            currentHour++;
            if (currentHour > maxHour) {
                stopSimulation();
            }
        }, 1000);
    } catch (e) {
        console.warn('Propagation failed:', e);
        propagationState.active = false;
        if (propagationState.layer) propagationState.layer.remove();
    }
}

function stopSimulation() {
    if (propagationState.intervalId) {
        clearInterval(propagationState.intervalId);
        propagationState.intervalId = null;
    }
    if (propagationState.layer) {
        propagationState.layer.remove();
        propagationState.layer = null;
    }
    propagationState.active = false;
}

function createZonePopup(zone) {
    const score = Number(zone.risk_score || 0);
    const band = getGisRiskBand(score);
    
    return `
        <div style="min-width:200px;font-family:-apple-system,Arial,sans-serif">
            <div style="background:${band.colour};padding:8px 12px;border-radius:6px 6px 0 0">
                <strong style="color:white;font-size:14px">${escapeHTML(zone.name)}</strong>
            </div>
            <div style="padding:10px 12px;background:var(--surface);color:var(--text)">
                <div style="font-size:13px;margin-bottom:6px">
                    <span style="color:var(--text);font-weight:700">${band.label}</span>
                    <span style="margin-left:8px">${(score * 100).toFixed(0)}/100 index</span>
                </div>
                <div style="font-size:12px;color:var(--text-muted)">
                    <div>Threshold: ${(zone.risk_threshold || 0.7) * 100}%</div>
                    <div>Updated: ${timeAgo(zone.updated || zone.created)}</div>
                </div>
                <div style="margin-top:8px">
                    <button onclick="findSafeRouteFromZone(${zone.id})" class="btn btn-sm btn-primary" style="width:100%">Set as destination</button>
                </div>
            </div>
        </div>
    `;
}

async function loadZones() {
    if (!gisMap) return;

    try {
        const zones = normaliseList(await fetchJSON('/api/v1/zones/'));
        if (h3Layer) h3Layer.remove();
        h3Layer = L.layerGroup().addTo(gisMap);
        const zoneStatus = document.getElementById('gis-zone-status');
        if (zoneStatus) zoneStatus.textContent = zones.length ? '' : 'No monitored zones are loaded. A blank area is not evidence of safety.';
        if (!zones.length) return;

        zones.forEach(zone => {
            const score = Number(zone.risk_score || 0);
            const band = getGisRiskBand(score);

            // Create GeoJSON from zone polygon
            if (zone.polygon && zone.polygon.coordinates) {
                try {
                    const geojson = {
                        type: 'Feature',
                        geometry: zone.polygon,
                        properties: {
                            id: zone.id,
                            name: zone.name,
                            risk_score: score,
                            severity: band.label,
                            risk_threshold: zone.risk_threshold || 0.7,
                            updated: zone.updated || zone.created
                        }
                    };

                    const polygon = L.geoJSON(geojson, {
                        style: {
                            fillColor: band.colour,
                            fillOpacity: score >= 0.7 ? 0.45 : score >= 0.4 ? 0.35 : 0.25,
                            color: band.colour,
                            weight: 1,
                            opacity: 0.6
                        }
                    }).bindPopup(createZonePopup(zone)).addTo(h3Layer);
                } catch (e) {
                    console.warn('Failed to render zone:', zone.name, e);
                }
            }
        });

    } catch (e) {
        console.warn('Failed to load zones:', e);
    }
}

async function loadReadings() {
    if (!gisMap) return;
    
    try {
        const readings = normaliseList(await fetchJSON('/api/v1/readings/?limit=50'));
        if (!readings.length) return;
        
        const readingsLayer = L.layerGroup();
        readings.forEach(reading => {
            if (!reading.location || !reading.location.coordinates) return;
            const [lon, lat] = reading.location.coordinates;
            const score = Number(reading.risk_score || 0);
            const band = getGisRiskBand(score);
            
            L.circleMarker([lat, lon], {
                radius: 7,
                color: '#fff',
                weight: 2,
                fillColor: band.colour,
                fillOpacity: 0.9
            }).bindPopup(`
                <strong>Flood Reading</strong><br>
                Water level: ${reading.water_level_metres || 'N/A'}m<br>
                Risk Score: ${(score * 100).toFixed(0)}%<br>
                <small>${timeAgo(reading.timestamp || reading.created_at)}</small>
            `).addTo(readingsLayer);
        });
        readingsLayer.addTo(gisMap);
    } catch (e) {
        console.warn('Failed to load readings:', e);
    }
}

async function connectFloodMapSocket() {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    let reconnectDelay = 2000;
    
    function startSocket() {
        const socket = new WebSocket(`${protocol}//${window.location.host}/ws/flood-map/`);
        
        socket.onopen = () => {
            const status = document.getElementById('ws-status');
            if (status) status.textContent = 'Live';
            reconnectDelay = 2000;
        };
        
        socket.onerror = () => {
            const status = document.getElementById('ws-status');
            if (status) status.textContent = 'Reconnecting...';
        };
        
        socket.onclose = () => {
            if (reconnectDelay < 30000) {
                reconnectDelay *= 2;
            }
            setTimeout(startSocket, reconnectDelay);
        };
        
        socket.onmessage = event => {
            const data = JSON.parse(event.data);
            if (data.type === 'flood.update') {
                loadZones();
                if (data.alert) {
                    const ticker = document.querySelector('.ticker-track');
                    if (ticker && data.alert.message) {
                        const msg = document.createElement('span');
                        msg.textContent = data.alert.message;
                        ticker.appendChild(msg);
                    }
                }
            }
        };
    }
    
    startSocket();
}

function setGisViewport(requestedView) {
    const view = requestedView === 'nairobi' ? 'nairobi' : 'kenya';
    if (view === 'nairobi') {
        gisMap.setView([-1.2864, 36.8172], 11);
    } else {
        gisMap.fitBounds([[-4.8, 33.8], [5.1, 42.0]], { padding: [16, 16] });
    }
    document.querySelectorAll('[data-gis-view]').forEach(button => {
        button.setAttribute('aria-pressed', String(button.dataset.gisView === view));
    });
}

function bindGisControls() {
    document.querySelectorAll('[data-gis-view]').forEach(button => {
        button.addEventListener('click', () => setGisViewport(button.dataset.gisView));
    });
    const searchInput = document.getElementById('gis-search-input');
    const searchBtn = document.getElementById('gis-search-btn');
    const locationBtn = document.getElementById('gis-location-btn');
    const routeBtn = document.getElementById('gis-route-btn');
    const toggleBtn = document.getElementById('gis-panel-toggle');
    const closeBtn = document.getElementById('gis-panel-close');
    const legendToggle = document.getElementById('gis-legend-toggle');
    document.getElementById('gis-near-me-dismiss')?.addEventListener('click', () => {
        document.getElementById('gis-near-me').hidden = true;
    });


    if (searchBtn) searchBtn.addEventListener('click', doLocationSearch);
    if (searchInput) searchInput.addEventListener('keydown', e => { if (e.key === 'Enter') doLocationSearch(); });
    if (locationBtn) locationBtn.addEventListener('click', () => useMyLocation(false));
    if (routeBtn) routeBtn.addEventListener('click', openRouteMode);
    document.getElementById('gis-route-form')?.addEventListener('submit', openSelectedRoute);
    document.getElementById('gis-route-use-location')?.addEventListener('click', () => useMyLocation(true));
    document.querySelectorAll('[data-gis-route-pick]').forEach(button => {
        button.addEventListener('click', () => setRoutePick(button.dataset.gisRoutePick));
    });
    if (toggleBtn) toggleBtn.addEventListener('click', togglePanel);
    if (closeBtn) closeBtn.addEventListener('click', () => {
        const panel = document.getElementById('gis-panel');
        if (panel) panel.classList.add('collapsed');
        const toggle = document.querySelector('#gis-panel-toggle button');
        if (toggle) toggle.setAttribute('aria-expanded', 'false');
    });
    if (legendToggle) legendToggle.addEventListener('click', () => {
        const legend = document.querySelector('.gis-legend');
        if (!legend) return;
        const isCollapsed = legend.classList.toggle('is-collapsed');
        legendToggle.setAttribute('aria-expanded', String(!isCollapsed));
        legendToggle.setAttribute('aria-label', isCollapsed ? 'Expand flood risk legend' : 'Minimize flood risk legend');
        const label = legendToggle.querySelector('.gis-legend-toggle-label');
        if (label) label.textContent = isCollapsed ? 'Show legend' : 'Hide legend';
    });

    gisMap.on('click', (event) => {
        const { lat, lng } = event.latlng;
        if (routePick) {
            applyRoutePin(routePick, lat, lng);
            setRoutePick('cancel');
            return;
        }
        if (userMarker) userMarker.remove();
        if (accuracyCircle) accuracyCircle.remove();
        userMarker = L.marker([lat, lng]).addTo(gisMap);
        checkLocationRisk(lat, lng);
    });

    // Layer toggles
    const floodToggle = document.getElementById('layer-flood');
    const satelliteToggle = document.getElementById('layer-satellite');
    if (floodToggle) floodToggle.addEventListener('change', e => {
        layerVisibility.flood = e.target.checked;
        if (h3Layer) {
            layerVisibility.flood ? gisMap.addLayer(h3Layer) : gisMap.removeLayer(h3Layer);
        }
        if (h3GridLayer) {
            layerVisibility.flood ? gisMap.addLayer(h3GridLayer) : gisMap.removeLayer(h3GridLayer);
        }
    });
    const forecastToggle = document.getElementById('gis-forecast-toggle');
    const forecastSlider = document.getElementById('gis-forecast-slider-container');
    if (forecastToggle) {
        forecastToggle.addEventListener('change', () => {
            if (forecastSlider) forecastSlider.style.display = forecastToggle.checked ? 'block' : 'none';
            loadH3Cells();
        });
    }
    const interpolationToggle = document.getElementById('gis-interpolation-toggle');
    if (interpolationToggle) {
        interpolationToggle.addEventListener('change', () => {
            loadH3Cells();
        });
    }
    if (satelliteToggle) satelliteToggle.addEventListener('change', e => {
        layerVisibility.satellite = e.target.checked;
    });
}

function togglePanel() {
    const panel = document.getElementById('gis-panel');
    if (!panel) return;
    const isCollapsed = panel.classList.toggle('collapsed');
    const toggle = document.querySelector('#gis-panel-toggle button');
    if (toggle) toggle.setAttribute('aria-expanded', String(!isCollapsed));
}

async function doLocationSearch() {
    const input = document.getElementById('gis-search-input');
    if (!input) return;

    const query = input.value.trim();
    if (!query) return;

    try {
        let results = [];
        let latlng = null;

        // Check if query is coordinates (lat,lon format)
        const coordMatch = query.match(/^(-?\d+\.?\d*)\s*,\s*(-?\d+\.?\d*)$/);
        if (coordMatch) {
            const lat = parseFloat(coordMatch[1]);
            const lon = parseFloat(coordMatch[2]);
            if (lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180) {
                latlng = [lat, lon];
                results = [{ lat, lon, display_name: `${lat.toFixed(6)}, ${lon.toFixed(6)}` }];
            }
        }

        if (!latlng) {
            const data = await cachedFetch(`/api/v1/geocode/?q=${encodeURIComponent(query)}`);
            results = data.results || [];
        }

        if (results.length) {
            clearSearchMarkers();
            const result = results[0];
            latlng = [result.lat, result.lon];

            const marker = L.marker(latlng).addTo(gisMap);
            const name = document.createElement('strong');
            name.textContent = result.display_name || query;
            marker.bindPopup(name).openPopup();
            searchMarkers.push(marker);

            gisMap.setView(latlng, 13);
            checkLocationRisk(result.lat, result.lon);

        } else {
            showError('Location not found. Try a city name, address, or coordinates (lat,lon).');
        }
    } catch (e) {
        showError('Search failed. Please try again.');
    }
}

function clearSearchMarkers() {
    searchMarkers.forEach(m => m.remove());
    searchMarkers = [];
}

function applyRoutePin(which, lat, lng) {
    const field = document.getElementById(which === 'source' ? 'origin-input' : 'destination-input');
    if (field) field.value = [lat.toFixed(6), lng.toFixed(6)].join(', ');
    if (routePins[which]) routePins[which].remove();
    const label = which === 'source' ? 'A · Start' : 'B · Destination';
    routePins[which] = L.marker([lat, lng], { title: label, alt: label })
        .addTo(gisMap).bindTooltip(label, { permanent: true, direction: 'top' });
}

function setRoutePick(which) {
    routePick = ['source', 'destination'].includes(which) ? which : null;
    const overlay = document.getElementById('gis-route-pick-overlay');
    const status = document.getElementById('gis-route-pick-status');
    const panel = document.getElementById('gis-panel');
    if (overlay) overlay.hidden = !routePick;
    if (status && routePick) status.textContent = routePick === 'source' ? 'Tap the map to place your start.' : 'Tap the map to place your destination.';
    document.querySelectorAll('[data-gis-route-pick]').forEach(button => {
        button.setAttribute('aria-pressed', String(button.dataset.gisRoutePick === routePick));
    });
    if (routePick) {
        panel?.classList.add('collapsed');
        document.getElementById('gis-map')?.focus();
    } else {
        panel?.classList.remove('collapsed');
    }
    gisMap.invalidateSize();
}

function readRouteField(id) {
    const value = (document.getElementById(id)?.value || '').trim();
    const match = value.match(/^(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)$/);
    if (!match) return null;
    const lat = Number(match[1]), lng = Number(match[2]);
    return Math.abs(lat) <= 90 && Math.abs(lng) <= 180 ? { lat, lng } : null;
}

function openSelectedRoute(event) {
    event.preventDefault();
    const origin = readRouteField('origin-input');
    const destination = readRouteField('destination-input');
    const status = document.getElementById('gis-route-content');
    if (!origin || !destination) {
        if (status) status.textContent = 'Enter coordinates or drop both pins before comparing routes.';
        return;
    }
    try {
        sessionStorage.setItem('floodguard-route-points', JSON.stringify({ origin, destination }));
    } catch (_) {
        if (status) status.textContent = 'Private browsing blocked the point transfer. Open Route Options and set the two points there.';
        return;
    }
    window.location.assign('/safe-route/');
}

async function useMyLocation(setStart = false, automatic = false) {
    const requestAtStart = locationRequest;
    const btn = document.getElementById(setStart ? 'gis-route-use-location' : 'gis-location-btn');
    const quality = document.getElementById('gis-location-quality');
    const label = btn?.textContent;
    if (!automatic && btn) { btn.disabled = true; btn.textContent = 'Locating…'; }
    try {
        if (!navigator.geolocation) throw Error('Device location is unavailable');
        const position = !automatic && window.FGLocationPrecision
            ? await window.FGLocationPrecision.bestFix(navigator.geolocation, {
                onProgress: accuracy => {
                    if (quality) quality.textContent = `Best GPS fix so far: ±${Math.ceil(accuracy)} m`;
                },
            })
            : await new Promise((resolve, reject) => navigator.geolocation.getCurrentPosition(
                resolve, reject, { enableHighAccuracy: true, timeout: 10000, maximumAge: 0 }
            ));
        if (automatic && (requestAtStart !== locationRequest || routePick || btn?.disabled)) return;
        const { latitude: lat, longitude: lon, accuracy } = position.coords;
        if (![lat, lon, accuracy].every(Number.isFinite) || accuracy <= 0) throw Error('Unknown accuracy');
        if (userMarker) userMarker.remove();
        if (accuracyCircle) accuracyCircle.remove();
        userMarker = L.marker([lat, lon], { title: 'Approximate device location' }).addTo(gisMap);
        accuracyCircle = L.circle([lat, lon], { radius: accuracy, color: '#305e77', fillOpacity: 0.08 }).addTo(gisMap);
        gisMap.fitBounds(accuracyCircle.getBounds(), { maxZoom: 16, padding: [25, 25] });
        if (quality) quality.textContent = `Device location ±${Math.ceil(accuracy)} m`;
        if (setStart && accuracy <= 100) applyRoutePin('source', lat, lon);
        if (setStart && accuracy > 100) {
            const status = document.getElementById('gis-route-content');
            if (status) status.textContent = 'Location is too approximate for a route start. Place the start pin manually.';
        }
        await checkLocationRisk(lat, lon, accuracy, automatic);
        if (!setStart) await showNearbyPlace(lat, lon, accuracy, locationRequest);
    } catch (_) {
        if (quality) quality.textContent = 'Location unavailable. Search for a place or choose a point on the map.';
        if (!automatic) showError('Could not read device location. Select a point on the map instead.');
    } finally {
        if (!automatic && btn) { btn.disabled = false; btn.textContent = label; }
    }
}

async function checkLocationRisk(lat, lon, accuracy, automatic = false) {
    const request = ++locationRequest;
    const risk = document.getElementById('info-risk');
    const coverage = document.getElementById('info-severity');
    const title = document.getElementById('info-name');
    const updated = document.getElementById('info-updated');
    if (!risk || !coverage) return;
    if (title) title.textContent = accuracy ? 'Near me' : 'Selected location';
    risk.textContent = 'Checking coverage…';
    coverage.textContent = 'Not yet assessed';
    if (updated) updated.textContent = accuracy ? `Device accuracy ±${Math.ceil(accuracy)} m` : 'Map point';
    try {
        const data = await fetchJSON('/api/v1/location-coverage/', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': (typeof getCookie === 'function' && getCookie('csrftoken')) || document.querySelector('[name=csrfmiddlewaretoken]')?.value || '' },
            body: JSON.stringify({ lat, lon, ...(accuracy ? { accuracy_m: accuracy } : {}) }),
        });
        if (request !== locationRequest) return;
        const labels = {
            known_hazard: 'Mapped elevated risk at or near the selected point',
            no_known_hazard: 'No mapped elevated risk found; not confirmed safe',
            unknown: 'Risk unknown: incomplete or stale data',
        };
        const noFreshObservation = data.risk_status === 'known_hazard' && data.hazards?.length &&
            !data.hazards.some(hazard => hazard.fresh);
        risk.textContent = noFreshObservation
            ? 'Mapped elevated risk nearby; current conditions not verified'
            : labels[data.risk_status] || labels.unknown;
        coverage.textContent = data.coverage_status === 'complete' ? 'Within current monitored coverage' :
            data.coverage_status === 'partial' ? 'Only part of this area is monitored' : 'Current coverage unavailable';
        if (data.hazards?.length && title) title.textContent = data.hazards[0].name;
    } catch (_) {
        if (request === locationRequest) {
            risk.textContent = 'Risk unavailable';
            coverage.textContent = 'No current result. Check official advice.';
        }
    }
    if (request === locationRequest) {
        const panel = document.getElementById('gis-panel');
        if (!automatic || window.matchMedia('(min-width: 769px)').matches) panel?.classList.remove('collapsed');
        if (accuracy) showNearMeSummary(title?.textContent, risk.textContent, coverage.textContent, accuracy);
    }
}

let kenyaPlaces;
async function showNearbyPlace(lat, lon, accuracy, request) {
    const card = document.getElementById('gis-near-me');
    const target = card?.querySelector('[data-near-me-place]');
    const source = document.getElementById('gis-script')?.dataset?.placeData;
    if (!source || !target || !window.FGLocationPrecision) return;
    target.textContent = '';
    try {
        kenyaPlaces ??= fetch(source, { credentials: 'omit' }).then(r => {
            if (!r.ok) throw new Error('Place index unavailable');
            return r.json();
        });
        const { places } = await kenyaPlaces;
        if (locationRequest !== request) return;
        const place = window.FGLocationPrecision.nearestKenyaPlace(lat, lon, accuracy, places);
        target.textContent = place
            ? `${place.approximate ? 'Possible nearby place' : 'Nearest named place'}: ${place.name} (about ${(place.metres / 1000).toFixed(1)} km)`
            : 'No nearby place name verified.';
    } catch (_) {
        kenyaPlaces = undefined;
        if (locationRequest === request) target.textContent = 'Place names are unavailable offline until the list loads.';
    }
}

function showNearMeSummary(name, risk, coverage, accuracy) {
    const card = document.getElementById('gis-near-me');
    if (!card) return;
    card.querySelector('[data-near-me-name]').textContent = name === 'Near me' ? '' : name || '';
    card.querySelector('[data-near-me-result]').textContent = risk;
    card.querySelector('[data-near-me-coverage]').textContent = coverage +
        (accuracy ? ` · Device accuracy ±${Math.ceil(accuracy)} m` : '');
    card.hidden = false;
}

function openRouteMode() {
    const panel = document.getElementById('gis-panel');
    const routeSection = document.getElementById('gis-route-section');
    if (panel) panel.classList.remove('collapsed');
    if (routeSection) {
        routeSection.scrollIntoView({ behavior: 'smooth' });
    }
}

function closeRoutePanel() {
    const panel = document.getElementById('gis-panel');
    if (panel) panel.classList.add('collapsed');
}

async function findSafeRouteFromZone(zoneId) {
    try {
        const zone = normaliseList(await fetchJSON('/api/v1/zones/')).find(item => item.id === zoneId);
        if (!zone) return;
        const point = zone.centroid;
        const lat = Array.isArray(point) ? Number(point[1]) : Number(point?.lat ?? point?.y);
        const lng = Array.isArray(point) ? Number(point[0]) : Number(point?.lng ?? point?.x);
        if (Number.isFinite(lat) && Number.isFinite(lng)) {
            openRouteMode();
            applyRoutePin('destination', lat, lng);
        }
    } catch (_) {
        showError('Could not locate this zone. Set a destination pin instead.');
    }
}

function showError(message) {
    const el = document.createElement('div');
    el.textContent = message;
    el.style.cssText = `
        position: fixed; bottom: 80px; left: 50%; transform: translateX(-50%);
        background: #0B5CAD; color: white; padding: 12px 20px; border-radius: 8px;
        z-index: 1100; font-size: 14px;
    `;
    document.body.appendChild(el);
    setTimeout(() => el.remove(), 4000);
}

function debounce(fn, delay = 300) {
    let timer;
    return (...args) => {
        clearTimeout(timer);
        timer = setTimeout(() => fn.apply(this, args), delay);
    };
}

function addCompassControl() {
    if (!gisMap) return;
    const compass = L.control({ position: 'topright' });
    compass.onAdd = function() {
        const div = L.DomUtil.create('div', 'gis-compass');
        div.innerHTML = '🧭';
        div.title = 'Reset north orientation';
        div.setAttribute('role', 'button');
        div.setAttribute('aria-label', 'Reset map orientation to north');
        div.tabIndex = 0;
        div.addEventListener('click', () => {
            gisMap.setView(gisMap.getCenter(), gisMap.getZoom());
        });
        div.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                gisMap.setView(gisMap.getCenter(), gisMap.getZoom());
            }
        });
        return div;
    };
    compass.addTo(gisMap);
}

// Expose for template
window.initGisDashboard = initGisDashboard;

window.loadZones = loadZones;
window.loadH3Cells = loadH3Cells;


const countyScreening = document.getElementById('gis-county-screening');
const countySelect = document.getElementById('gis-county-select');
const countyResult = document.getElementById('gis-county-result');
let countyRows;
countyScreening?.addEventListener('toggle', async () => {
    if (!countyScreening.open || countyRows) return;
    countyResult.textContent = 'Loading county readings…';
    try {
        const response = await fetch('/api/v1/kenya-screening/');
        if (!response.ok) throw new Error('weather unavailable');
        const data = await response.json();
        countyRows = new Map(data.counties.map(row => [row.id, row]));
        for (const row of data.counties) countySelect.add(new Option(row.name, row.id));
        countySelect.disabled = false;
        const fresh = data.counties.filter(row => row.status === 'fresh').length;
        countyResult.textContent = fresh + ' of 47 county weather points have current data.';
    } catch {
        countyResult.textContent = 'County weather is unavailable. Close and reopen to retry.';
    }
});
countySelect?.addEventListener('change', () => {
    const row = countyRows?.get(countySelect.value);
    if (!row) {
        countyResult.textContent = 'Choose a county to inspect its representative weather point.';
        return;
    }
    const rainfall = row.rainfall_next_24h_mm;
    const time = row.as_of ? new Date(row.as_of).toLocaleString('en-KE', { timeZone: 'Africa/Nairobi' }) + ' EAT' : '';
    countyResult.textContent = rainfall === null
        ? row.name + ': no rainfall estimate available.'
        : row.name + ': ' + rainfall + ' mm (24h forecast). ' + (row.status === 'stale' ? 'Stale reading, not current. ' : '') + 'Updated ' + time + '.';
    if (gisMap && Number.isFinite(row.latitude) && Number.isFinite(row.longitude)) {
        gisMap.setView([row.latitude, row.longitude], 9);
    }
});

const basinPanel = document.getElementById('gis-basin-screening');
basinPanel?.addEventListener('toggle', async () => {
    if (!basinPanel.open) return;
    const status = document.getElementById('gis-basin-status');
    const list = document.getElementById('gis-basin-list');
    status.textContent = 'Loading modelled river discharge…';
    try {
        const response = await fetch('/api/v1/kenya-basins/', { cache: 'no-store' });
        if (!response.ok) throw new Error('river forecast unavailable');
        const { basins } = await response.json();
        const fresh = basins.flatMap(basin => basin.points).filter(point => point.status === 'fresh');
        status.textContent = `${fresh.length} of 12 reaches have current model data across Kenya’s six basins.`;
        list.replaceChildren(...basins.map(basin => {
            const item = document.createElement('li');
            const group = document.createElement('details');
            const label = document.createElement('summary');
            label.textContent = `${basin.name} · ${basin.status}`;
            group.append(label);
            for (const point of basin.points) {
                const row = document.createElement('p');
                const next = point.daily?.[1];
                const measured = next ? `${next.discharge_m3_s.toLocaleString('en-KE', {maximumFractionDigits: 1})} m³/s on ${next.date_utc} UTC` : 'forecast unavailable';
                row.textContent = `${point.name}: ${measured}${point.status === 'stale' ? ' (stale, not current)' : ''}.`;
                group.append(row);
            }
            item.append(group);
            return item;
        }));
    } catch (_) {
        list.replaceChildren();
        status.textContent = 'River forecast unavailable. Close and reopen to retry.';
    }
});
