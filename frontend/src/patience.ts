/**
 * How long this device waits for the server when it can go on without it (something was downloaded to this browser).
 * A phone away from home often has a network but no way to the server: a request then neither answers nor fails for a
 * minute or more. The app's own page has the same limit in the service worker (public/sw.js).
 */
export const PATIENCE_MS = 4000;

/** The server is not there: no connection, no answer in time, or its proxy says so. */
export function serverGone(err: unknown): boolean {
  const status = (err as { status?: unknown } | null)?.status;
  return err instanceof TypeError || status === 502 || status === 503 || status === 504;
}

/** The answer when it comes in time, else a TypeError like the one of a failed connection. An answer that comes after
 *  that goes to `late`. */
export function answerWithin<T>(asked: Promise<T>, late?: (value: T) => void, ms = PATIENCE_MS): Promise<T> {
  return new Promise((resolve, reject) => {
    let waiting = true;
    const timer = setTimeout(() => {
      waiting = false;
      reject(new TypeError("The server does not answer"));
    }, ms);
    asked.then(
      (value) => {
        clearTimeout(timer);
        if (waiting) resolve(value);
        else late?.(value);
      },
      (err: unknown) => {
        clearTimeout(timer);
        if (waiting) reject(err);
      },
    );
  });
}
