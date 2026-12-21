/* Browser-only place lookup and a bounded GPS accuracy check. */
(() => {
    'use strict';
    function bestFix(geo, { target = 10, maxWait = 18000, onProgress = () => {} } = {}) {
        return new Promise((resolve, reject) => {
            if (!geo) { reject(new Error('Device location is unavailable')); return; }
            const options = { enableHighAccuracy: true, timeout: maxWait, maximumAge: 0 };
            const valid = position => {
                const c = position?.coords;
                return c && Number.isFinite(c.latitude) && Math.abs(c.latitude) <= 90 &&
                    Number.isFinite(c.longitude) && Math.abs(c.longitude) <= 180 &&
                    Number.isFinite(c.accuracy) && c.accuracy > 0;
            };
            if (typeof geo.watchPosition !== 'function') {
                geo.getCurrentPosition(position => {
                    if (valid(position)) resolve(position);
                    else reject(new Error('No usable fix'));
                }, reject, options);
                return;
            }
            let best;
            let id;
            let done = false;
            let timer;
            function finish(error) {
                if (done) return;
                done = true;
                clearTimeout(timer);
                if (id !== undefined) geo.clearWatch(id);
                if (best) resolve(best);
                else reject(error || new Error('No usable fix before timeout'));
            }
            timer = setTimeout(() => finish(), maxWait);
            try {
                id = geo.watchPosition(position => {
                    if (done || !valid(position)) return;
                    if (!best || position.coords.accuracy < best.coords.accuracy) {
                        best = position;
                        onProgress(best.coords.accuracy);
                    }
                    if (best.coords.accuracy <= target) finish();
                }, e => { if (e.code === 1) finish(e); }, options);
                if (done && id !== undefined) geo.clearWatch(id);
            } catch (error) { finish(error); }
        });
    }

    function nearestKenyaPlace(lat, lon, accuracy, places) {
        if (![lat, lon, accuracy].every(Number.isFinite) || Math.abs(lat) > 90 ||
            Math.abs(lon) > 180 || accuracy <= 0 || accuracy > 2000 || !Array.isArray(places)) return null;
        const radians = Math.PI / 180;
        let closest;
        let second = Infinity;
        for (const [name, pLat, pLon] of places) {
            if (Math.abs(lat - pLat) > 0.2 || Math.abs(lon - pLon) > 0.2) continue;
            const sinLat = Math.sin((lat - pLat) * radians / 2);
            const sinLon = Math.sin((lon - pLon) * radians / 2);
            const a = sinLat ** 2 + Math.cos(lat * radians) * Math.cos(pLat * radians) * sinLon ** 2;
            const metres = 12742000 * Math.asin(Math.sqrt(Math.min(1, a)));
            if (!closest || metres < closest.metres) {
                second = closest?.metres ?? Infinity;
                closest = { name, metres };
            } else if (metres < second) second = metres;
        }
        return closest && closest.metres <= 12000
            ? { ...closest, approximate: second - closest.metres <= 2 * accuracy }
            : null;
    }
    window.FGLocationPrecision = { bestFix, nearestKenyaPlace };
})();
