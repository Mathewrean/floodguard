const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const js = fs.readFileSync('static/js/dashboard_gis.js', 'utf8');

function setup(permission, reply, gpsError = false) {
    const elements = new Map();
    const child = key => {
        if (!elements.has(key)) elements.set(key, {});
        return elements.get(key);
    };
    const card = { hidden: true, querySelector: child };
    elements.set('gis-near-me', card);
    elements.set('gis-location-btn', {disabled: false, textContent: 'My location'});
    let gpsCalls = 0;
    const requests = [];
    const map = {fitBounds() {}, removeLayer() {}};
    const ctx = vm.createContext({
        window: { matchMedia: () => ({ matches: false }) },
        document: {getElementById: child, querySelector: () => ({ value: 'synthetic-csrf' })},
        navigator: {
            permissions: { query: async () => ({ state: permission }) },
            geolocation: {
                getCurrentPosition(resolve, reject) {
                    gpsCalls++;
                    if (gpsError) reject(new Error('position unavailable'));
                    else resolve({ coords: { latitude: -1.29, longitude: 36.82, accuracy: 25 } });
                },
            },
        },
        fetchJSON: async (path, options) => {
            requests.push({ path, options });
            if (reply instanceof Error) throw reply;
            return reply;
        },
        L: {
            marker: () => ({ addTo() { return this; } }),
            circle: () => ({ addTo() { return this; }, getBounds() {} }),
        },
        map,
    });
    for (const id of ['gis-county-screening', 'gis-county-select', 'gis-basin-screening']) elements.set(id, { addEventListener() {} });
    vm.runInContext(js + '\ngisMap = map;', ctx);
    return { ctx, card, requests, child, gpsCalls: () => gpsCalls };
}

(async () => {
    for (const permission of ['prompt', 'denied']) {
        const log = setup(permission, {});
        await log.ctx.locateIfAlreadyAllowed();
        assert.equal(log.gpsCalls(), 0);
        assert.equal(log.requests.length, 0);
        assert.equal(log.card.hidden, true);
    }

    const near = setup('granted', {risk_status: 'unknown', coverage_status: 'partial'});
    await near.ctx.locateIfAlreadyAllowed();
    assert.equal(near.gpsCalls(), 1);
    assert.equal(near.card.hidden, false);
    assert.match(near.child('[data-near-me-result]').textContent, /unknown/i);
    assert.match(near.child('[data-near-me-coverage]').textContent, /Only part/);
    const [{path, options}] = near.requests;
    assert.equal(path, '/api/v1/location-coverage/');
    assert.equal(options.method, 'POST');
    assert.equal(options.headers['X-CSRFToken'], 'synthetic-csrf');
    assert.deepEqual(JSON.parse(options.body), {lat: -1.29, lon: 36.82, accuracy_m: 25});

    const failed = setup('granted', new Error('API offline'));
    await failed.ctx.locateIfAlreadyAllowed();
    assert.match(failed.child('[data-near-me-result]').textContent, /unavailable/i);

    const gps = setup('granted', {}, true);
    await gps.ctx.locateIfAlreadyAllowed();
    assert.equal(gps.requests.length, 0);
    assert.equal(gps.card.hidden, true);

    near.ctx.renderRiskLegend();
    assert.match(near.child('gis-risk-bands').innerHTML, /Very low index/);
    assert.match(near.child('gis-risk-bands').innerHTML, /Critical/);
    assert.doesNotMatch(near.child('gis-risk-bands').innerHTML, /<button/);
    console.log('Nearby map checks passed: permission, location coverage, failures, and legend.');
})().catch(error => { console.error(error); process.exitCode = 1; });
