/**
 * Reading progress of comics and books that could not be sent, kept in this browser and sent later. Without the
 * network layer, so a test can run it (audiobook positions have their own: audioLocal.ts):
 *
 * - per USER (`rc-progress-queue:<user id>`): what one user read on a shared tablet is never sent as another's;
 * - every place is written here BEFORE it is sent and leaves with the server's answer: a tab closed while the server
 *   does not answer loses nothing;
 * - a live save carries no time (the server's clock stamps it) and says which place it started from; a queued one is
 *   sent with its AGE in seconds, so a device whose clock is off still compares correctly with the server's progress.
 *   The server keeps what is newer;
 * - a save stays here when the server did not take it for a reason that passes: no connection, the server or its proxy
 *   down or paused (5xx), signed out (401), a refused token (403). Any other refusal is final.
 */
import { putFirst } from "./bookLocations";

export interface SavedProgress {
  page: number;
  completed?: boolean;
  /** e-books: the position inside the chapter (an EPUB CFI) and how far through the book (0..1) */
  location?: string;
  percentage?: number;
}
export interface QueuedProgress extends SavedProgress {
  /** when it was read, by this device's clock (ISO) */
  at: string;
  /** the server's time stamp of the place it started from ("" = none; entries of older versions do not say) */
  from?: string;
}
/** the server's answer to a save: the place it holds now (`elsewhere`: a newer one of another device) */
export interface SaveAnswer {
  page: number;
  completed: boolean;
  location: string | null;
  percentage: number | null;
  updated_at: string;
  again?: boolean;
  elsewhere?: boolean;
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
    putFirst(`${QUEUE_PREFIX}:${user}`, JSON.stringify(q)); // the kept layouts of books make room for it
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

/** Writes a place down on this device, before it is sent. */
export function keep(user: User, id: number, progress: SavedProgress, from: string): void {
  if (!user) return;
  const q = read(user);
  q[id] = { ...progress, at: new Date().toISOString(), from };
  write(user, q);
}

/** the places on their way to the server now: "Send what waits" leaves them alone */
const sending = new Set<string>();

/** Sends the place written down with `keep`. null: it cannot go through at the moment and stays here. Any other failure
 *  is thrown. A newer place written down meanwhile stays, whatever the answer to this one is. */
export async function send(post: Post, user: User, id: number, progress: SavedProgress, from: string): Promise<SaveAnswer | null> {
  const at = read(user)[id]?.at;
  const drop = () => {
    const q = read(user);
    if (!at || q[id]?.at !== at) return;
    delete q[id];
    write(user, q);
  };
  const key = `${user}:${id}`;
  sending.add(key);
  try {
    const answer = (await post(`/comics/${id}/progress`, { ...progress, based_on: from })) as SaveAnswer;
    drop();
    return answer;
  } catch (err) {
    if (user && passes(err)) return null;
    drop();
    throw err;
  } finally {
    sending.delete(key);
  }
}

/** Forgets what waits for an item: its progress was reset by hand. */
export function forget(user: User, id: number): void {
  const q = read(user);
  if (!q[id]) return;
  delete q[id];
  write(user, q);
}

/** Sends what waits for this user, each with its age. Returns how many went; `onAnswer` gets the server's places. */
export async function flush(post: Post, currentUser: () => User, now: () => number = Date.now,
                            onAnswer: (id: number, answer: SaveAnswer) => void = () => undefined): Promise<number> {
  try {
    // the queue of versions before this one, shared by everyone who used this browser: whose it is cannot be told
    localStorage.removeItem(QUEUE_PREFIX);
  } catch {
    /* storage unavailable */
  }
  const user = currentUser();
  let sent = 0;
  for (const [id, { at, from: _, ...progress }] of Object.entries(read(user))) {
    if (currentUser() !== user) break; // another user signed in meanwhile
    if (sending.has(`${user}:${id}`)) continue; // its reader is saving it right now
    // below 0: the clock was set back since; the server then takes only a place further on
    const age = (now() - Date.parse(at)) / 1000;
    if (Number.isFinite(age)) {
      try {
        const answer = (await post(`/comics/${id}/progress`, { ...progress, age })) as SaveAnswer;
        sent++;
        if (currentUser() === user) onAnswer(Number(id), answer);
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
