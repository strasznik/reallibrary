/* RealLibrary service worker: keeps the app itself (page, scripts, icons) so it opens without a network.
 * Comics and books downloaded to the browser live in IndexedDB (see src/offline.ts); API calls are never cached here.
 * Browsers run service workers only over HTTPS (or on localhost). */
const SHELL = "rc-shell-v1";
/* a server that does not answer (a phone on the train, away from home): the cached app opens after this long, as long
 * as the app itself waits when it can go on without the server (src/patience.ts) */
const PATIENCE_MS = 4000;

self.addEventListener("install", (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(SHELL).then((cache) => cache.addAll(["/", "/manifest.webmanifest", "/icon-192.png", "/favicon.ico"])),
  );
});

self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

/* Stores a fresh page as the offline app and drops built assets of older releases: their hashed names change
 * with every build, so without this the cache would grow forever. The page lists the main bundle; lazy-loaded
 * chunks (the readers, and since 0.36 the admin, Dump and other pages) are named inside the bundle's scripts,
 * so those are kept too: a comic or book downloaded to the browser must still open offline. The app loads the
 * reader's chunk right after it starts, so it is in this cache before the network may go. */
async function keepShell(response) {
  const html = await response.clone().text();
  const cache = await caches.open(SHELL);
  await cache.put("/", response);
  const wanted = new Set(html.match(/\/assets\/[^"'\s)]+/g) || []);
  // 0.36: every chunk named by a kept script, and the chunks those name (pages are chunks of their own now)
  const todo = [...wanted];
  let unread = false;
  while (todo.length) {
    const path = todo.pop();
    if (!path.endsWith(".js")) continue;
    const hit = await cache.match(path);
    if (!hit) {
      unread = true;
      continue;
    }
    for (const name of (await hit.text()).match(/[\w.-]+\.(?:js|css)(?=["'`])/g) || []) {
      const asset = `/assets/${name}`;
      if (!wanted.has(asset)) {
        wanted.add(asset);
        todo.push(asset);
      }
    }
  }
  // a script of this page is not cached yet (the first load of a new version): the chunks it names are unknown,
  // so nothing is dropped now (the reader's chunk may be arriving at this very moment); the next load tidies up
  if (unread) return;
  for (const request of await cache.keys()) {
    const path = new URL(request.url).pathname;
    if (path.startsWith("/assets/") && !wanted.has(path)) await cache.delete(request);
  }
}

/* The app's page: the server's when it answers in time (a fresh app), else the cached one, also when only its proxy
 * answers (502-504). An answer that comes later still renews the cache. */
async function appPage(asked) {
  const cached = await caches.match("/");
  if (!cached) return asked;
  const late = new Promise((resolve) => setTimeout(() => resolve(cached), PATIENCE_MS));
  const answered = asked.then((response) => ([502, 503, 504].includes(response.status) ? cached : response), () => cached);
  return Promise.race([answered, late]);
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/opds")) return;

  if (request.mode === "navigate") {
    const asked = fetch(request).then((response) => {
      // never keep an error page (or a file opened directly) as the app
      const html = (response.headers.get("content-type") || "").includes("text/html");
      if (response.ok && html) event.waitUntil(keepShell(response.clone()));
      return response;
    });
    event.waitUntil(asked.catch(() => undefined));
    event.respondWith(appPage(asked));
    return;
  }
  if (url.pathname.startsWith("/assets/") || /\.(png|ico|webmanifest)$/.test(url.pathname)) {
    // file names of built assets change with every release: cache first is safe
    event.respondWith(
      caches.match(request).then(
        (hit) =>
          hit ||
          fetch(request).then((response) => {
            if (response.ok) {
              const copy = response.clone();
              caches.open(SHELL).then((cache) => cache.put(request, copy));
            }
            return response;
          }),
      ),
    );
  }
});
