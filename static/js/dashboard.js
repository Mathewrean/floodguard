const DASHBOARD_DEFAULT_LOCATION = { lat: 0, lng: 0 };

function statusBadge(status) {
    return `<span class="status-badge ${status}">${status}</span>`;
}

function timeAgo(dateString) {
    const seconds = Math.floor((Date.now() - new Date(dateString).getTime()) / 1000);
    if (seconds < 60) return `${seconds}s ago`;
    if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
    return `${Math.floor(seconds / 86400)}d ago`;
}

function getRiskBand(score) {
    if (score >= 0.85) return { label: 'CRITICAL', colour: '#7F1D1D' };
    if (score >= 0.7) return { label: 'HIGH', colour: '#DC2626' };
    if (score >= 0.4) return { label: 'MODERATE', colour: '#D97706' };
    return { label: 'LOW', colour: '#059669' };
}

async function initCitizenDashboard() {
    const [zones, reports, globalCount] = await Promise.all([
        fetchJSON('/api/v1/zones/').then(normaliseList).catch(() => []),
        fetchJSON('/api/v1/reports/?submitted_by=me').then(normaliseList).catch(() => []),
        fetchJSON('/api/v1/zones/').then(r => r.count || r.results?.length || 0).catch(() => 0),
    ]);

    if (document.getElementById('global-zone-count')) {
        document.getElementById('global-zone-count').textContent = globalCount;
    }

    renderNearestZone(zones);
    renderMyReports(reports);
    initReportsMap(reports);
    initAiSummaryCard();
    initGlobalSearch();
    initLocationButton();
}

async function initGlobalSearch() {
    const input = document.getElementById('global-search-input');
    const btn = document.getElementById('global-search-btn');
    const resultsDiv = document.getElementById('global-search-results');
    const tableBody = document.getElementById('global-search-table');
    if (!input || !btn || !resultsDiv || !tableBody) return;

    let debounceTimer;
    const recentSearches = JSON.parse(localStorage.getItem('recentSearches') || '[]');

    function saveRecentSearch(query) {
        if (!query) return;
        const updated = [query, ...recentSearches.filter(s => s !== query)].slice(0, 5);
        localStorage.setItem('recentSearches', JSON.stringify(updated));
    }

    input.addEventListener('input', () => {
        clearTimeout(debounceTimer);
        const q = input.value.trim();
        if (!q) {
            resultsDiv.style.display = 'none';
            return;
        }
        debounceTimer = setTimeout(() => doSearch(q), 300);
    });

    btn.addEventListener('click', () => {
        const q = input.value.trim();
        if (q) { saveRecentSearch(q); doSearch(q); }
    });

    input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            const q = input.value.trim();
            if (q) { saveRecentSearch(q); doSearch(q); }
        }
    });

    // Keyboard shortcut: Ctrl+K or / to focus search
    document.addEventListener('keydown', (e) => {
        if ((e.ctrlKey && e.key === 'k') || (e.key === '/' && document.activeElement === document.body)) {
            e.preventDefault();
            input.focus();
            input.select();
        }
    });

    async function doSearch(q) {
        try {
            const data = await fetchJSON(`/api/v1/global-search/?q=${encodeURIComponent(q)}`);
            tableBody.innerHTML = data.results.length ? data.results.map(zone => {
                const band = getRiskBand(zone.risk_score);
                return `<tr>
                    <td><strong>${zone.name}</strong></td>
                    <td style="color:${band.colour};font-weight:bold;">${band.label} (${zone.risk_score})</td>
                    <td>${zone.risk_threshold}</td>
                    <td><a class="btn btn-sm btn-primary" href="/map/#zone-${zone.id}">View</a></td>
                </tr>`;
            }).join('') : '<tr><td colspan="4">No zones found.</td></tr>';
            resultsDiv.style.display = 'block';
        } catch (e) {
            tableBody.innerHTML = `<tr><td colspan="4">Search failed: ${e.message}</td></tr>`;
            resultsDiv.style.display = 'block';
        }
    }
}

async function initLocationButton() {
    const btn = document.getElementById('global-location-btn');
    if (!btn) return;

    btn.addEventListener('click', async () => {
        if (typeof FloodLocation === 'undefined') {
            alert('Geolocation is not available');
            return;
        }

        btn.disabled = true;
        btn.textContent = 'Locating...';

        try {
            await new Promise((resolve, reject) => {
                const timeout = setTimeout(() => reject(new Error('Location timeout')), 30000);
                FloodLocation.on((loc, isReal) => {
                    clearTimeout(timeout);
                    if (loc && Number.isFinite(loc.lat) && Number.isFinite(loc.lon)) {
                        resolve(loc);
                    } else {
                        reject(new Error('Invalid location received'));
                    }
                });
                FloodLocation.detect('auto');
            });

            const loc = FloodLocation.current;
            const lat = loc.lat;
            const lon = loc.lon;

            const data = await fetchJSON(`/api/v1/user-zone/?lat=${lat}&lon=${lon}`);
            const tableBody = document.getElementById('global-search-table');
            const resultsDiv = document.getElementById('global-search-results');

            if (!data.has_zone && data.live_assessment) {
                const band = getRiskBand(data.risk_score);
                if (tableBody && resultsDiv) {
                    tableBody.innerHTML = `<tr>
                        <td><strong>${data.zone_name}</strong><br><small>Live assessment</small></td>
                        <td style="color:${band.colour};font-weight:bold;">${band.label} (${data.risk_score})</td>
                        <td>${data.risk_threshold}</td>
                        <td><span class="badge low">DYNAMIC</span></td>
                    </tr>`;
                    resultsDiv.style.display = 'block';
                }
            } else if (!data.has_zone && tableBody && resultsDiv) {
                const cell = document.createElement('td');
                cell.colSpan = 4;
                cell.textContent = data.message || 'No mapped coverage at this location.';
                const row = document.createElement('tr');
                row.appendChild(cell);
                tableBody.replaceChildren(row);
                resultsDiv.style.display = 'block';
            } else if (data.has_zone) {
                const zone = data.zone;
                const band = getRiskBand(zone.risk_score);
                if (tableBody && resultsDiv) {
                    tableBody.innerHTML = `<tr>
                        <td><strong>${zone.name}</strong></td>
                        <td style="color:${band.colour};font-weight:bold;">${band.label} (${zone.risk_score})</td>
                        <td>${zone.risk_threshold}</td>
                        <td><a class="btn btn-sm btn-primary" href="/map/#zone-${zone.id}">View</a></td>
                    </tr>`;
                    resultsDiv.style.display = 'block';
                }
            }
        } catch (e) {
            alert('Unable to retrieve your location: ' + e.message);
        } finally {
            btn.disabled = false;
            btn.textContent = 'Use My Location';
        }
    });
}

async function initAiSummaryCard() {
    const container = document.getElementById('ai-summary');
    if (!container || typeof window.fetchAiAnalysis !== 'function' || typeof window.renderAiSummaryCard !== 'function') return;

    async function refresh() {
        try {
            const data = await window.fetchAiAnalysis();
            window.renderAiSummaryCard(container, data.analysis || {}, { showSafeZones: true, showOutlook: true });
        } catch (error) {
            container.innerHTML = '<span class="badge low">UNKNOWN</span><p>Flood intelligence is temporarily unavailable.</p>';
        }
    }

    refresh();
    setInterval(refresh, 300000);
}

function renderNearestZone(zones) {
    const risk = document.getElementById('nearest-zone-risk');
    const name = document.getElementById('nearest-zone-name');
    if (!risk || !name) return;
    if (!zones.length) {
        risk.textContent = '--';
        name.textContent = 'No zones configured';
        return;
    }

    const zone = [...zones].sort((a, b) => Number(b.risk_score || 0) - Number(a.risk_score || 0))[0];
    const band = getRiskBand(zone.risk_score);
    risk.textContent = band.label;
    risk.style.color = band.colour;
    name.textContent = zone.name;
}

function renderMyReports(reports) {
    const table = document.getElementById('my-reports-table');
    const count = document.getElementById('my-reports-count');
    const verified = document.getElementById('verified-reports-count');
    if (count) count.textContent = reports.length;
    if (verified) verified.textContent = reports.filter(report => report.status === 'verified').length;
    if (!table) return;

    table.innerHTML = reports.length ? reports.map(report => `
        <tr>
            <td>${statusBadge(report.status)}</td>
            <td>${report.severity}</td>
            <td>${timeAgo(report.created_at)}</td>
            <td>${report.description}</td>
        </tr>
    `).join('') : '<tr><td colspan="4">No reports submitted yet.</td></tr>';
}

function initReportsMap(reports) {
    const element = document.getElementById('reports-map');
    if (!element || typeof L === 'undefined' || element._leaflet_id) return;
    const map = L.map('reports-map').setView(
        [DASHBOARD_DEFAULT_LOCATION.lat, DASHBOARD_DEFAULT_LOCATION.lng],
        2
    );
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
        attribution: '&copy; OpenStreetMap contributors'
    }).addTo(map);

    reports.forEach(report => {
        if (!report.location || !report.location.coordinates) return;
        const [lon, lat] = report.location.coordinates;
        L.circleMarker([lat, lon], {
            radius: 7,
            color: '#fff',
            fillColor: '#1677C8',
            fillOpacity: .9,
            weight: 2
        }).bindPopup(report.description).addTo(map);
    });
}

document.addEventListener('DOMContentLoaded', initCitizenDashboard);
window.initCitizenDashboard = initCitizenDashboard;
