// 0.45: after a deploy, a tab opened before it asks for page chunks the new image no longer has
// (their names change with every build) and showed a blank page. The first such failure reloads the tab once (the
// new index.html names the new chunks); a second one within RELOAD_WINDOW_MS shows the error card instead, so a
// chunk that is really missing never reloads in a loop.

const KEY = "rl-chunk-reload-at";
const RELOAD_WINDOW_MS = 60_000;

/** Reloads the tab unless it already did so for this reason in the last minute. True when it reloads. */
export function reloadOnce(): boolean {
  try {
    const last = Number(sessionStorage.getItem(KEY) || 0);
    if (last && Date.now() - last < RELOAD_WINDOW_MS) return false;
    sessionStorage.setItem(KEY, String(Date.now()));
  } catch {
    return false; // no sessionStorage (private mode quirks): never risk a loop
  }
  window.location.reload();
  return true;
}

/** A failed dynamic import or chunk preload (wording differs per browser). */
export function isChunkError(err: unknown): boolean {
  const text = `${(err as { name?: string })?.name ?? ""} ${(err as { message?: string })?.message ?? err}`;
  return /dynamically imported module|importing a module script failed|module script|unable to preload|chunkloaderror|failed to fetch/i.test(text);
}

/** 0.46: wrap every lazy page's import(). When the preload handler below cancels Vite's error (the tab reloads),
 * Vite resolves the import with `undefined`; React's lazy() (and a `.then((m) => m.Page)`) then logged a TypeError
 * just before the reload. This answers a promise that never settles instead: the Suspense fallback stays up until the
 * reload replaces the page. */
export function chunk<T>(load: Promise<T>): Promise<T> {
  return load.then((m) => (m === undefined ? new Promise<T>(() => {}) : m));
}

/** Vite's own event for a chunk (or its CSS) that cannot be loaded: reload once instead of throwing. */
export function listenForPreloadErrors(): void {
  window.addEventListener("vite:preloadError", (event) => {
    if (reloadOnce()) event.preventDefault();
  });
}
