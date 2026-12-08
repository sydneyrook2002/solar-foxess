const CACHE_NAME = 'foxess-solar-v14';
const SHELL_WAIT_MS = 2500;
const KEEP_FILES = 80;

self.addEventListener('install', () => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k.startsWith('foxess-solar-') && k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

async function keep(request, res) {
  const cache = await caches.open(CACHE_NAME);
  await cache.put(request, res);
  const keys = await cache.keys();
  await Promise.all(keys.slice(0, Math.max(0, keys.length - KEEP_FILES)).map((k) => cache.delete(k)));
}

// Built files never change under one name: once downloaded they come straight from this device.
async function builtFile(event) {
  // ignoreVary: the server marks files 'Vary: Origin', and a script tag sends an Origin that the stored request may not have had.
  const held = await caches.match(event.request, { ignoreVary: true });
  if (held) return held;
  const res = await fetch(event.request);
  if (res.ok) event.waitUntil(keep(event.request, res.clone()));
  return res;
}

// The page itself is asked for afresh, but a slow or silent server must not leave a blank screen: the last copy opens instead.
async function page(event) {
  const fresh = fetch(event.request).then((res) => {
    if (res.ok) event.waitUntil(keep('/', res.clone()));
    return res;
  });
  const held = await caches.match('/');
  if (!held) return fresh;
  const late = new Promise((resolve) => setTimeout(() => resolve(held), SHELL_WAIT_MS));
  return Promise.race([fresh.then((res) => (res.ok ? res : held)).catch(() => held), late]);
}

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== self.location.origin || url.pathname.startsWith('/api/')) return;
  if (url.pathname.startsWith('/assets/')) event.respondWith(builtFile(event));
  else if (event.request.mode === 'navigate') event.respondWith(page(event));
  else {
    event.respondWith(
      fetch(event.request)
        .then((res) => {
          if (res.ok) event.waitUntil(keep(event.request, res.clone()));
          return res;
        })
        .catch(() => caches.match(event.request, { ignoreVary: true }))
    );
  }
});
