/*
 * Service worker (app/views/offline_views.py serves it at /sw.js).
 * Keeps the offline page and its files, and opens that page when a page
 * can't be reached. Nothing else is kept: signed-in pages always come from
 * the server.
 */
const VERSION = '{{ version }}';
const CACHE = 'offline-shell-' + VERSION;
const SHELL = {{ shell|safe }};

self.addEventListener('install', event => {
    event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', event => {
    event.waitUntil(caches.keys()
        .then(keys => Promise.all(keys.filter(k => k.startsWith('offline-shell-') && k !== CACHE).map(k => caches.delete(k))))
        .then(() => self.clients.claim()));
});

self.addEventListener('fetch', event => {
    const request = event.request;
    if (request.method !== 'GET') return;
    const url = new URL(request.url);
    if (url.origin !== self.location.origin) return;

    if (request.mode === 'navigate') {
        // The network first; with none, the offline page
        event.respondWith(fetch(request).catch(() => caches.match('/offline/')));
        return;
    }
    if (SHELL.includes(url.pathname)) {
        // The offline page's own files: fresh when online, kept when not
        event.respondWith(fetch(request).then(response => {
            if (response.ok) caches.open(CACHE).then(cache => cache.put(url.pathname, response.clone()));
            return response;
        }).catch(() => caches.match(url.pathname)));
    }
});
