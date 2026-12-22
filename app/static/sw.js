const CACHE_NAME = "surya-ai-shell-v3";
const SHELL_URLS = [
  "/",
  "/manifest.json",
  "/icon-192.png",
  "/icon-512.png",
  "/apple-touch-icon.png"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_URLS)).catch(() => {})
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  // NEVER intercept cross-origin requests (Razorpay Checkout, CDNs, fonts) or API calls
  if (
    event.request.method !== "GET" ||
    url.origin !== self.location.origin ||
    url.pathname.startsWith("/api/")
  ) {
    return;
  }

  // Network-first with cached shell fallback for navigation requests (offline support)
  if (event.request.mode === "navigate") {
    event.respondWith(
      fetch(event.request)
        .then((res) => {
          const copy = res.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put("/", copy)).catch(() => {});
          return res;
        })
        .catch(() => caches.match("/") || new Response("Surya AI is offline. Please reconnect.", {
          status: 503,
          headers: { "Content-Type": "text/plain" }
        }))
    );
    return;
  }

  event.respondWith(
    fetch(event.request).catch(async () => {
      const hit = await caches.match(event.request);
      return hit || new Response("", { status: 504 });
    })
  );
});
