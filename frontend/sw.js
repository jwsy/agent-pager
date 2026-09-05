// Minimal service worker: cache the static app shell so the PWA launches
// offline. API and WebSocket traffic always go to the network (never cached).
//
// Strategy is NETWORK-FIRST for the shell: when online you always get the
// freshest assets (so deploys show up on next launch with no manual clearing),
// and the cache is only a fallback when the network is unavailable.
//
// VERSION: bump this to force-evict the old cache. No build step injects a
// content hash here, so we use the release date by convention. You only need to
// bump when you change the SHELL list or want to purge stale offline copies —
// network-first already serves fresh files whenever you're online.
const VERSION = "2026-09-04a";
const CACHE = `agent-pager-${VERSION}`;
const SHELL = [
  "/",
  "/index.html",
  "/styles.css",
  "/app.js",
  "/api.js",
  "/ws.js",
  "/manifest.webmanifest",
  "/icon.svg",
];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  // Never cache API or WebSocket traffic.
  if (url.pathname.startsWith("/api") || url.pathname.startsWith("/ws")) return;
  if (e.request.method !== "GET") return;

  // Navigations (opening the app) fall back to the cached shell when offline.
  const isNavigation =
    e.request.mode === "navigate" || e.request.destination === "document";

  e.respondWith(
    fetch(e.request)
      .then((resp) => {
        // Refresh the cache with the latest good response.
        const copy = resp.clone();
        caches.open(CACHE).then((c) => c.put(e.request, copy)).catch(() => {});
        return resp;
      })
      .catch(() =>
        // Offline: serve the cached copy, or the app shell for navigations.
        caches.match(e.request).then((cached) =>
          cached || (isNavigation ? caches.match("/index.html") : undefined)
        )
      )
  );
});
