// Bolo Order service worker: lets the app open with no network. It only remembers the app's own files (the page and
// its scripts, styles and icons). It never touches /api, /ws, /health or /internal: login, orders and the voice call
// always go to the server, and a failed one is reported as failed, never answered from a copy.
//
// Pages: network first (a new release is seen at once), the saved copy when the network is down.
// Files under /assets/: their names change with every build, so a saved copy is always the right one: copy first.

const CACHE = "bolo-shell-v2"; // a new name drops the saved files of the old one (v2: the yellow theme and icon)
const NEVER_CACHED = ["/api/", "/ws/", "/health", "/internal/"];

self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      const names = await caches.keys();
      await Promise.all(names.filter((name) => name !== CACHE).map((name) => caches.delete(name)));
      await self.clients.claim();
    })(),
  );
});

async function networkFirst(request) {
  const cache = await caches.open(CACHE);
  try {
    const response = await fetch(request);
    if (response.ok) {
      await cache.put("/", response.clone()); // every page of this app is the same single page
    }
    return response;
  } catch {
    const saved = await cache.match("/");
    if (saved) {
      return saved;
    }
    throw new Error("Offline and no saved copy of the app yet.");
  }
}

async function cacheFirst(request) {
  const cache = await caches.open(CACHE);
  const saved = await cache.match(request);
  if (saved) {
    return saved;
  }
  const response = await fetch(request);
  if (response.ok) {
    await cache.put(request, response.clone());
  }
  return response;
}

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) {
    return;
  }
  if (NEVER_CACHED.some((prefix) => url.pathname === prefix || url.pathname.startsWith(prefix))) {
    return;
  }
  if (request.mode === "navigate") {
    event.respondWith(networkFirst(request));
  } else if (url.pathname.startsWith("/assets/") || url.pathname === "/icon.svg" || url.pathname === "/favicon.ico") {
    event.respondWith(cacheFirst(request));
  }
});
