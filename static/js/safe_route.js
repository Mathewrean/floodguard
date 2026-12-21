(() => {
    'use strict';

    const POINTS = ['origin', 'destination'];
    const LABELS = { origin: 'starting point', destination: 'destination' };
    const LOCATION_CONFIRM_METRES = 100;
    const COORDINATE = /^[-+]?(?:\d+(?:\.\d*)?|\.\d+)$/;
    const state = {
        map: null, pick: null, markers: {}, routes: [], accuracyCircle: null,
        pointVersion: { origin: 0, destination: 0 }, routeVersion: 0,
    };
    const byId = id => document.getElementById(id);

    function validPoint(lat, lng) {
        return Number.isFinite(lat) && Number.isFinite(lng) && Math.abs(lat) <= 90 && Math.abs(lng) <= 180;
    }

    function parseCoordinateInput(value) {
        const parts = String(value || '').split(',').map(part => part.trim());
        if (parts.length !== 2 || !parts.every(part => COORDINATE.test(part))) return null;
        const [lat, lng] = parts.map(Number);
        return validPoint(lat, lng) ? { lat, lng } : null;
    }

    function status(message, tone = 'info') {
        const node = byId('route-status');
        node.textContent = message;
        node.dataset.tone = tone;
    }

    function clearRoutes() {
        state.routes.forEach(layer => layer.remove());
        state.routes = [];
        byId('route-results').replaceChildren();
    }

    function invalidateRoutes() {
        state.routeVersion += 1;
        byId('calculate-route').disabled = false;
        clearRoutes();
    }

    function clearPin(type) {
        state.markers[type]?.remove();
        delete state.markers[type];
        if (type === 'origin' && state.accuracyCircle) {
            state.accuracyCircle.remove();
            state.accuracyCircle = null;
        }
    }

    function placePin(type, point) {
        if (!state.map) return;
        const position = [point.lat, point.lng];
        if (state.markers[type]) {
            state.markers[type].setLatLng(position);
        } else {
            const title = type === 'origin' ? 'Starting point' : 'Destination';
            const icon = L.divIcon({
                className: `route-marker ${type}`,
                html: type === 'origin' ? 'A' : 'B',
                iconSize: [28, 28], iconAnchor: [14, 14],
            });
            state.markers[type] = L.marker(position, { icon, title, alt: title }).addTo(state.map);
        }
    }

    function setPoint(type, point, detail = 'Point selected.') {
        state.pointVersion[type] += 1;
        byId(`${type}-choices`).replaceChildren();
        byId(`${type}-input`).value = `${point.lat.toFixed(6)}, ${point.lng.toFixed(6)}`;
        byId(`${type}-snap-status`).textContent = detail;
        clearPin(type);
        placePin(type, point);
        invalidateRoutes();
    }

    function selectMapPoint(type = null, returnFocus = false) {
        const previous = state.pick;
        state.pick = type;
        const mapStatus = byId('route-map-status');
        byId('route-pick-cancel').hidden = !type;
        document.querySelectorAll('[data-route-pick]').forEach(button => {
            button.setAttribute('aria-pressed', String(button.dataset.routePick === type));
        });
        mapStatus.textContent = type
            ? `Tap the map to place your ${LABELS[type]}. You can pan or zoom first.`
            : 'Use a “Pick on map” button to place or replace a pin.';
        if (type) {
            state.pointVersion[type] += 1;
            byId(`${type}-choices`).replaceChildren();
            byId('route-map-section').scrollIntoView({ block: 'nearest' });
        } else if (returnFocus && previous) {
            document.querySelector(`[data-route-pick="${previous}"]`)?.focus();
        }
    }

    function showChoice(container, label, action) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn btn-secondary';
        button.textContent = label;
        button.addEventListener('click', action);
        container.appendChild(button);
    }

    async function searchPoint(type) {
        selectMapPoint();
        const input = byId(`${type}-input`);
        const feedback = byId(`${type}-snap-status`);
        const choices = byId(`${type}-choices`);
        choices.replaceChildren();
        const query = input.value.trim();
        const coord = parseCoordinateInput(query);
        if (coord) {
            setPoint(type, coord, 'Coordinates selected.');
            state.map?.setView([coord.lat, coord.lng], 14);
            return;
        }
        if (query.length < 3) {
            feedback.textContent = 'Enter a place name or valid latitude, longitude.';
            return;
        }
        const version = ++state.pointVersion[type];
        feedback.textContent = 'Searching for places…';
        try {
            const response = await fetchJSON(`/api/v1/geocode/?${new URLSearchParams({ q: query })}`);
            if (state.pointVersion[type] !== version) return;
            const matches = (Array.isArray(response?.results) ? response.results : [])
                .filter(match => match && validPoint(match.lat, match.lon) && typeof match.display_name === 'string')
                .slice(0, 5);
            feedback.textContent = matches.length ? 'Choose a matching place from the list.' : 'No match found. Try adding the town or county, or choose a map pin.';
            matches.forEach(match => showChoice(choices, match.display_name, () => {
                if (state.pointVersion[type] !== version) return;
                setPoint(type, { lat: match.lat, lng: match.lon }, match.display_name);
                state.map?.setView([match.lat, match.lon], 14);
            }));
        } catch {
            if (state.pointVersion[type] === version) feedback.textContent = 'Place search unavailable. Choose a map pin or enter coordinates.';
        }
    }

    function useDeviceLocation() {
        const button = byId('use-current-location');
        if (!window.isSecureContext || !navigator.geolocation) {
            status('Device location needs HTTPS and a browser that supports it. You can still pick a pin.', 'warning');
            return;
        }
        selectMapPoint();
        byId('origin-choices').replaceChildren();
        const version = ++state.pointVersion.origin;
        button.disabled = true;
        button.textContent = 'Locating…';
        status('Requesting a fresh device location…');
        const restoreButton = () => {
            button.disabled = false;
            button.textContent = 'Use my location';
        };
        navigator.geolocation.getCurrentPosition(position => {
            restoreButton();
            if (version !== state.pointVersion.origin) return;
            const { latitude: lat, longitude: lng, accuracy } = position.coords;
            if (!validPoint(lat, lng) || !Number.isFinite(accuracy) || accuracy <= 0) {
                status('No usable device location was returned. Pick your starting point on the map.', 'warning');
                return;
            }
            const radius = Math.ceil(accuracy);
            if (accuracy > LOCATION_CONFIRM_METRES) {
                state.map?.setView([lat, lng], radius > 1200 ? 11 : 14);
                if (state.map) {
                    state.accuracyCircle?.remove();
                    state.accuracyCircle = L.circle([lat, lng], { radius, color: '#1761a0', fillOpacity: 0.09, interactive: false }).addTo(state.map);
                }
                status(`Approximate location (±${radius} m). Pick your exact starting point or explicitly use this estimate.`, 'warning');
                showChoice(byId('origin-choices'), `Use approximate start (±${radius} m)`, () => {
                    if (version !== state.pointVersion.origin) return;
                    setPoint('origin', { lat, lng }, `Approximate device location: ±${radius} m.`);
                    status('Approximate starting point selected. Confirm it before travelling.', 'warning');
                });
                return;
            }
            setPoint('origin', { lat, lng }, `Device estimate: ±${radius} m.`);
            if (state.map) {
                state.map.setView([lat, lng], 16);
                state.accuracyCircle = L.circle([lat, lng], { radius, color: '#1761a0', fillOpacity: 0.09, interactive: false }).addTo(state.map);
            }
            status('Starting point set. Confirm the pin, then choose a destination.');
        }, error => {
            restoreButton();
            if (version !== state.pointVersion.origin) return;
            const message = error?.code === 1 ? 'Location permission was denied.' : 'The device could not provide a fresh location.';
            status(`${message} Pick a starting point on the map or enter coordinates.`, 'warning');
        }, { enableHighAccuracy: true, maximumAge: 0, timeout: 10000 });
    }

    function routeCoverage(route) {
        const { coverage_status: coverage, risk_status: risk } = route;
        if (risk === 'known_hazard') {
            const gap = coverage === 'complete' ? '' : ' Coverage is incomplete; other hazards may be missed.';
            return `Known flood hazard along this route.${gap}`;
        }
        if (coverage === 'partial') {
            return 'Partial monitoring. Flood risk on unassessed sections is unknown.';
        }
        if (coverage === 'complete' && risk === 'no_known_hazard') {
            return 'No hazard reported in the assessed data. Not a safety clearance.';
        }
        return 'Flood risk unknown. No confirmed assessment is available for this route.';
    }

    function renderRoutes(routes) {
        const results = byId('route-results');
        const allPositions = [];
        const palette = ['#104e94', '#7e4c18', '#64408f'];
        routes.forEach((route, index) => {
            const article = document.createElement('article');
            article.className = 'route-result-card';
            const heading = document.createElement('h3');
            heading.textContent = routes.length === 1 ? 'Road route' : `Option ${index + 1}`;
            const metrics = document.createElement('p');
            const km = Number.isFinite(route.distance_km) && route.distance_km >= 0 ? route.distance_km
                : Number.isFinite(route.distance_m) && route.distance_m >= 0 ? route.distance_m / 1000 : null;
            const min = Number.isFinite(route.duration_minutes) && route.duration_minutes >= 0 ? route.duration_minutes
                : Number.isFinite(route.duration_min) && route.duration_min >= 0 ? route.duration_min : null;
            metrics.textContent = `${km === null ? 'Distance unavailable' : `${km.toFixed(1)} km`} · ${min === null ? 'Time unavailable' : `${Math.round(min)} min estimated`}`;
            const assessment = document.createElement('p');
            assessment.textContent = routeCoverage(route);
            article.append(heading, metrics, assessment);
            const hazards = (Array.isArray(route.hazards) ? route.hazards : [])
                .filter(item => item && typeof item.name === 'string' && item.name.trim()).slice(0, 10);
            if (hazards.length) {
                const flagged = document.createElement('p');
                flagged.textContent = `Flagged areas: ${hazards.map(item => item.name + (item.fresh === false ? ' (stale data)' : '')).join(', ')}`;
                article.appendChild(flagged);
            }
            results.appendChild(article);
            const positions = (Array.isArray(route.geometry) ? route.geometry : [])
                .filter(coord => Array.isArray(coord) && validPoint(coord[0], coord[1]));
            if (state.map && positions.length >= 2) {
                const line = L.polyline(positions, {
                    color: palette[index % palette.length], weight: 5,
                    opacity: 0.82, interactive: false,
                }).addTo(state.map);
                state.routes.push(line);
                allPositions.push(...positions);
            }
        });
        if (state.map && allPositions.length) state.map.fitBounds(allPositions, { padding: [34, 34] });
    }

    async function calculateRoute(event) {
        event.preventDefault();
        selectMapPoint();
        const points = {};
        for (const type of POINTS) {
            const input = byId(`${type}-input`);
            const point = parseCoordinateInput(input.value);
            if (!point) {
                status(`Select a valid ${LABELS[type]} by searching, choosing a pin, or entering latitude, longitude.`, 'warning');
                input.focus();
                return;
            }
            points[type] = point;
        }
        if (points.origin.lat === points.destination.lat && points.origin.lng === points.destination.lng) {
            status('Choose a destination different from the starting point.', 'warning');
            return;
        }
        invalidateRoutes();
        POINTS.forEach(type => placePin(type, points[type]));
        const version = state.routeVersion;
        const button = byId('calculate-route');
        button.disabled = true;
        status('Checking road route options…');
        const token = event.currentTarget.elements.namedItem('csrfmiddlewaretoken')?.value;
        try {
            const response = await fetchJSON('/api/v1/safe-route/', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token || '' },
                body: JSON.stringify({ ...points, vehicle: 'car' }),
            });
            if (state.routeVersion !== version) return;
            const routes = (Array.isArray(response?.routes) ? response.routes : [])
                .filter(route => route && typeof route === 'object');
            if (!routes.length) {
                status('No road route was returned for these points. Check the pins and try again.', 'warning');
                return;
            }
            renderRoutes(routes);
            const recommendation = typeof response.recommendation === 'string' ? response.recommendation.trim() : '';
            const summary = routes.length === 1
                ? 'Only one road route was found; no alternate to compare. This is not a safety clearance.'
                : `${routes.length} road route options found. None are verified safe.`;
            status(recommendation || summary, routes.length === 1 || routes.every(route => route.risk_status === 'known_hazard') ? 'warning' : 'info');
        } catch (error) {
            if (state.routeVersion !== version) return;
            if (error?.code === 'no_route') {
                status('No connected road route was found for these points and travel mode. Check the pins and try again.', 'warning');
            } else {
                status('Road routing is temporarily unavailable. Try again later.', 'error');
            }
        } finally {
            if (state.routeVersion === version) button.disabled = false;
        }
    }

    function init() {
        if (!byId('route-options-form')) return;
        const mapReady = typeof L !== 'undefined' && typeof createBaseMap === 'function';
        if (mapReady) {
            state.map = createBaseMap('safe-route-map', 6);
            state.map.fitBounds([[-4.8, 33.8], [5.1, 42.0]], { padding: [14, 14] });
            state.map.on('click', event => {
                const type = state.pick;
                if (!type) return;
                const { lat, lng: rawLng } = event.latlng;
                const lng = ((rawLng + 180) % 360 + 360) % 360 - 180;
                if (!validPoint(lat, lng)) return;
                setPoint(type, { lat, lng }, 'Map pin selected.');
                selectMapPoint(null, true);
                status(`Map pin set for your ${LABELS[type]}.`);
            });
        } else {
            byId('route-map-status').textContent = 'The map could not load. Search for places or enter coordinates instead.';
        }
        document.querySelectorAll('[data-route-pick]').forEach(button => {
            button.disabled = !mapReady;
            button.addEventListener('click', () => selectMapPoint(button.dataset.routePick));
        });
        document.querySelectorAll('[data-route-search]').forEach(button => {
            button.addEventListener('click', () => searchPoint(button.dataset.routeSearch));
        });
        byId('route-pick-cancel').addEventListener('click', () => selectMapPoint(null, true));
        byId('route-options-form').addEventListener('keydown', event => {
            if (event.key === 'Escape' && state.pick) selectMapPoint(null, true);
        });
        byId('route-options-form').addEventListener('submit', calculateRoute);
        byId('use-current-location').addEventListener('click', useDeviceLocation);

        let transferredPoints = null;
        try {
            const key = 'floodguard-route-points';
            const payload = window.sessionStorage.getItem(key);
            window.sessionStorage.removeItem(key);
            transferredPoints = payload ? JSON.parse(payload) : null;
        } catch { /* Storage blocked or invalid: proceed with an empty planner. */ }
        const initialPoints = [];
        POINTS.forEach(type => {
            const input = byId(`${type}-input`);
            input.addEventListener('input', () => {
                state.pointVersion[type] += 1;
                clearPin(type);
                byId(`${type}-choices`).replaceChildren();
                byId(`${type}-snap-status`).textContent = 'Edited. Search for the place or enter coordinates.';
                invalidateRoutes();
                status('Points changed. Compare routes when ready.');
            });
            const point = transferredPoints?.[type];
            if (point && validPoint(point.lat, point.lng)) {
                setPoint(type, point, 'Point selected on the flood map.');
                initialPoints.push([point.lat, point.lng]);
            }
        });
        if (state.map && initialPoints.length) state.map.fitBounds(initialPoints, { padding: [34, 34], maxZoom: 14 });
    }

    document.addEventListener('DOMContentLoaded', init);
})();
