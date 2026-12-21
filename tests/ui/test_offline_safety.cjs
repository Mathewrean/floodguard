const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const handlers = {};
const calls = [];
const origin = 'https://floodguard.example';
const self = { location: { origin }, addEventListener: (type, callback) => {handlers[type] = callback;} };
vm.runInNewContext(fs.readFileSync('templates/service_worker.js', 'utf8'), {
    self, URL, Response, fetch: async () => { throw Error('offline'); },
    caches: {match: async (req) => {calls.push(req.url); return new Response('asset');}},
});
function fetchEvent(path, method = 'GET', mode = 'cors') {
    let response;
    handlers.fetch({request: {url: origin + path, method, mode}, respondWith(value) {response = value;}});
    return response;
}
(async () => {
    assert.equal(fetchEvent('/api/v1/location-coverage/', 'POST'), undefined);
    assert.equal(fetchEvent('/api/v1/zones/'), undefined);
    assert.equal(fetchEvent('/api/v1/reports/'), undefined);
    assert.equal(fetchEvent('/dashboard/admin/', 'GET', 'navigate'), undefined);
    const offline = await fetchEvent('/gis/', 'GET', 'navigate');
    assert.equal(offline.status, 503);
    assert.match(await offline.text(), /Current flood information is unavailable/);
    assert.equal((await fetchEvent('/static/css/style.css')).status, 200);
    assert.equal(calls.length, 1);
    console.log('Offline safety passed: private/API data bypass caches, map cannot replay stale risk.');
})().catch(error => {console.error(error); process.exitCode = 1;});
