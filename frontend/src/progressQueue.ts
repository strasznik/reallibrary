/**
 * Reading progress of comics and books that could not be sent, kept in this browser and sent later. Without the
 * network layer, so a test can run it (audiobook positions have their own: audioLocal.ts):
 *
 * - per USER (`rc-progress-queue:<user id>`): what one user read on a shared tablet is never sent as another's;
 * - a live save carries no time (the server's clock stamps it); a queued one is sent with its AGE in seconds, so a
 *   device whose clock is off still compares correctly with the server's progress. The server keeps what is newer;
 * - a save waits here when the server did not take it for a reason that passes: no connection, the server or its proxy
 *   down or paused (5xx), signed out (401), a refused token (403). Any other refusal is final.
 */

export interface SavedProgress {
  page: number;
  completed?: boolean;
  /** e-books: the position inside the chapter (an EPUB CFI) and how far through the book (0..1) */
  location?: string;
  percentage?: number;
}
export interface QueuedProgress extends SavedProgress {
  /** when it was read, by this device's clock (ISO); only ever compared with this device's clock */
  at: string;
}
type Queue = Record<string, QueuedProgress>;
type User = number | null;
export type Post = (path: string, body: unknown) => Promise<unknown>;

export const QUEUE_PREFIX = "rc-progress-queue";

function read(user: User): Queue {
  if (!user) return {};
  try {
    return (JSON.parse(localStorage.getItem(`${QUEUE_PREFIX}:${user}`) || "{}") as Queue | null) ?? {};
  } catch {
    return {};
  }
}
function write(user: User, q: Queue) {
  try {
    localStorage.setItem(`${QUEUE_PREFIX}:${user}`, JSON.stringify(q));
  } catch {
    /* storage unavailable: progress is simply not kept offline */
  }
}

/** Whether a save that failed this way can still go through later. */
function passes(err: unknown): boolean {
  if (err instanceof TypeError || (typeof navigator !== "undefined" && navigator.onLine === false)) return true;
  const status = (err as { status?: unknown } | null)?.status;
  return typeof status === "number" && (status === 401 || status === 403 || status >= 500);
}

let started = 0;
/** the newest save of each item (user:id) that got an answer: an older one that ends after it changes nothing */
const newest = new Map<string, number>();

/** Sends progress now; kept for later when it cannot go through at the moment. Any other failure is thrown. */
export async function save(post: Post, user: User, id: number, progress: SavedProgress): Promise<void> {
  const at = new Date().toISOString();
  const order = ++started;
  let kept = false;
  try {
    await post(`/comics/${id}/progress`, progress);
  } catch (err) {
    if (!user || !passes(err)) throw err;
    kept = true;
  }
  if (!user || (newest.get(`${user}:${id}`) ?? 0) > order) return;
  newest.set(`${user}:${id}`, order);
  const q = read(user);
  if (kept) q[id] = { ...progress, at };
  else if (q[id]) delete q[id]; // the server has a later place now
  else return;
  write(user, q);
}

/** Sends what waits for this user, each with its age. Returns how many went. */
export async function flush(post: Post, currentUser: () => User, now: () => number = Date.now): Promise<number> {
  try {
    // the queue of versions before this one, shared by everyone who used this browser: whose it is cannot be told
    localStorage.removeItem(QUEUE_PREFIX);
  } catch {
    /* storage unavailable */
  }
  const user = currentUser();
  let sent = 0;
  for (const [id, { at, ...progress }] of Object.entries(read(user))) {
    if (currentUser() !== user) break; // another user signed in meanwhile
    // below 0: the clock was set back since; the server then takes only a place further on
    const age = (now() - Date.parse(at)) / 1000;
    if (Number.isFinite(age)) {
      try {
        await post(`/comics/${id}/progress`, { ...progress, age });
        sent++;
      } catch (err) {
        if ((err as { status?: unknown } | null)?.status === 403) continue; // kept; one refused item holds up no other
        if (passes(err)) break; // tried again later
      }
    }
    // the queue is read again: a page turned meanwhile may have put a newer place in it, which stays
    const q = read(user);
    if (q[id]?.at === at) {
      delete q[id];
      write(user, q);
    }
  }
  return sent;
}

export function queued(user: User, id: number): QueuedProgress | undefined {
  return read(user)[id];
}

export function pending(user: User): number {
  return Object.keys(read(user)).length;
}
