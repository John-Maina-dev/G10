/**
 * G-10 Self Help Group — Lightweight PWA Service Worker
 * Caches ONLY static shell assets (`/static/...`) for fast mobile load & installability.
 * NEVER caches authenticated HTML, JSON, or PII responses (preserving Cache-Control: no-store).
 */
const CACHE_NAME = "g10-shell-v2";
const STATIC_SHELL = [
    "/static/vendor/bootstrap/bootstrap.min.css",
    "/static/vendor/bootstrap/bootstrap.bundle.min.js",
    "/static/vendor/bootstrap-icons/bootstrap-icons.min.css",
    "/static/vendor/fonts/inter/inter.css",
    "/static/vendor/htmx/htmx.min.js",
    "/static/css/g10.min.css",
    "/static/js/g10.min.js",
    "/static/img/g10-logo.svg",
    "/static/img/favicon.svg",
    "/static/img/g10-logo-192.png",
];

self.addEventListener("install", function (event) {
    event.waitUntil(
        caches.open(CACHE_NAME).then(function (cache) {
            return cache.addAll(STATIC_SHELL);
        }).then(function () {
            return self.skipWaiting();
        })
    );
});

self.addEventListener("activate", function (event) {
    event.waitUntil(
        caches.keys().then(function (keys) {
            return Promise.all(
                keys.filter(function (k) { return k !== CACHE_NAME; }).map(function (k) { return caches.delete(k); })
            );
        }).then(function () {
            return self.clients.claim();
        })
    );
});

self.addEventListener("fetch", function (event) {
    const req = event.request;
    if (req.method !== "GET") return;
    const url = new URL(req.url);
    if (url.origin !== self.location.origin) return;

    // Cache-first ONLY for static assets; always network-only for dynamic HTML/API routes
    if (url.pathname.startsWith("/static/")) {
        event.respondWith(
            caches.match(req).then(function (cached) {
                if (cached) return cached;
                return fetch(req).then(function (resp) {
                    if (resp && resp.status === 200) {
                        const copy = resp.clone();
                        caches.open(CACHE_NAME).then(function (c) { c.put(req, copy); });
                    }
                    return resp;
                });
            })
        );
    }
});

