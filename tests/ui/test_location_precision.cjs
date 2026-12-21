const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {places} = require('../../static/data/kenya-places-geonames.json');
const {window} = (() => {
    const context = {window: {}, setTimeout, clearTimeout};
    vm.runInNewContext(fs.readFileSync('static/js/location-precision.js', 'utf8'), context);
    return context;
})();
const {bestFix, nearestKenyaPlace} = window.FGLocationPrecision;
function geoMock(...accuracies) {
    const state = {cleared: null};
    return {...state, state, watchPosition(good) {
        for (const accuracy of accuracies) queueMicrotask(() => good({coords: {latitude: -0.0962, longitude: 34.27322, accuracy}}));
        return 2;
    }, clearWatch(id) { state.cleared = id; }};
}
(async () => {
    const improving = geoMock(33, 7, 4);
    assert.equal((await bestFix(improving, {target: 10, maxWait: 30})).coords.accuracy, 7);
    assert.equal(improving.state.cleared, 2);
    const bounded = geoMock(33, 62, 21);
    assert.equal((await bestFix(bounded, {target: 10, maxWait: 12})).coords.accuracy, 21);
    assert.equal(bounded.state.cleared, 2);
    const noSignal = geoMock();
    await assert.rejects(bestFix(noSignal, {maxWait: 10}), /No usable fix/);
    assert.equal(noSignal.state.cleared, 2);
    assert.equal(nearestKenyaPlace(-0.0962, 34.27322, 33, places).name, 'Bondo');
    assert.equal(nearestKenyaPlace(-0.0962, 34.27322, 2200, places), null);
    assert.equal(nearestKenyaPlace(51.5, 0, 10, places), null);
    console.log('GPS target, best-fix fallback, cleanup and offline Kenya labels passed.');
})().catch(error => {console.error(error); process.exitCode = 1;});
