const CACHE = 'floodguard-shell-v2';
const PUBLIC_STATIC = [
    '/static/css/style.css',
    '/static/js/location.js',
    '/static/js/main.js',
    '/static/js/alerts.js',
    '/static/js/offline.js',
    '/static/js/offline_store.js',
];
const APP_PAGES = new Set(['/', '/gis/', '/safe-route/', '/about/']);

self.addEventListener('install', event => {
    // Only public assets. The HTML routes can contain account details and CSRF state.
    event.waitUntil((async () => {
        const cache = await caches.open(CACHE);
        await Promise.allSettled(PUBLIC_STATIC.map(path =>
            cache.add(new Request(path, { credentials: 'omit' }))
        ));
        await self.skipWaiting();
    })());
});

self.addEventListener('activate', event => {
    event.waitUntil(caches.keys().then(keys =>
        Promise.all(keys.filter(key => key.startsWith('floodguard-') && key !== CACHE)
            .map(key => caches.delete(key)))
    ).then(() => self.clients.claim()));
});

self.addEventListener('fetch', event => {
    const { request } = event;
    const url = new URL(request.url);
    if (request.method !== 'GET' || url.origin !== self.location.origin) return;

    // Never replay a cached flood reading, decision, report or API response.
    if (request.mode === 'navigate' && APP_PAGES.has(url.pathname)) {
        event.respondWith(fetch(request).catch(() => new Response(
            'You are offline. Current flood information is unavailable. Follow local official advice.',
            { status: 503, headers: { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' } }
        )));
        return;
    }
    if (url.pathname.startsWith('/static/')) {
        event.respondWith(caches.match(request).then(cached => cached || fetch(request)));
    }
});

self.addEventListener('push', e => {
    const data = e.data ? e.data.json() : {};
    e.waitUntil(
        self.registration.showNotification(data.title || 'FloodGuard Alert', {
            body: data.body || 'New flood alert in your area',
            icon: '/static/icons/icon-192.png',
            badge: '/static/icons/icon-192.png',
            vibrate: [200, 100, 200],
            data: { url: data.url || '/gis/' },
            actions: [{ action: 'view', title: 'View Map' }, { action: 'dismiss', title: 'Dismiss' }],
        })
    );
});

self.addEventListener('notificationclick', e => {
    e.notification.close();
    if (e.action === 'view') {
        e.waitUntil(clients.openWindow(e.notification.data.url || '/gis/'));
    }
});