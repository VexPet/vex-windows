/* Vex phone companion — cache icons only. Never cache API, sprites, or HTML. */
const CACHE = "vex-phone-v3";
const SHELL = ["/icon-192.png", "/icon-512.png", "/apple-touch-icon.png"];

function isHtml(url) {
  const p = url.pathname;
  return p === "/" || p === "/index.html" || p === "/sw.js" || p === "/manifest.webmanifest";
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE).then((c) => c.addAll(SHELL)).catch(() => undefined)
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // APIs, sprites, and HTML: always network-first (HTML is never written to cache).
  if (url.pathname.startsWith("/api/") || isHtml(url)) {
    event.respondWith(
      fetch(req).catch(() => (isHtml(url) ? caches.match(req) : Promise.reject()))
    );
    return;
  }
  event.respondWith(
    fetch(req)
      .then((res) => {
        if (req.method === "GET" && res && res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(req, copy)).catch(() => undefined);
        }
        return res;
      })
      .catch(() => caches.match(req))
  );
});
