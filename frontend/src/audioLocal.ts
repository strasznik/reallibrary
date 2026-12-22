/**
 * Listening positions kept in this browser, without the network layer so a test can run it:
 *
 * - per USER: the key is `rl-audio-positions:<user id>`; on a shared tablet user B never starts from A's
 *   position and A's unsent positions are never posted as B's. Without a server (offline shell) the last signed-in
 *   user of this browser is used.
 * - a live save carries no time: the server's clock stamps it. Only a save that could not be sent is
 *   queued; it is sent later with its AGE in seconds (how long ago it was listened to), so a device whose clock is
 *   off by minutes still compares correctly with the server's positions.
 * - a stored copy is only used when it is the server's current audiobook (`copyState`).
 */

export interface LocalPosition {
  track: number;
  position: number;
  completed?: boolean;
  /** when it was listened to, by this device's clock (ISO); only ever compared with this device's clock */
  at: string;
  /** not on the server yet */
  pending?: boolean;
}
type Positions = Record<string, LocalPosition>;
export type Post = (path: string, body: unknown) => Promise<unknown>;

export const POS_PREFIX = "rl-audio-positions";
export const USER_KEY = "rl-audio-user";
let currentUser: number | null = null;

function storage(): Storage | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}

/** The signed-in user (null when signed out); remembered for the offline shell, which has no user. */
export function setPositionsUser(id: number | null): void {
  currentUser = id && id > 0 ? id : null;
  if (currentUser) {
    try {
      storage()?.setItem(USER_KEY, String(currentUser));
    } catch {
      /* not remembered */
    }
  }
}

/** The signed-in user, else (the offline shell, signed out) the last one of this browser. Also names whose reading
 * progress is queued (progressQueue.ts). */
export function browserUser(): number | null {
  if (currentUser) return currentUser;
  const kept = Number(storage()?.getItem(USER_KEY) ?? "");
  return Number.isInteger(kept) && kept > 0 ? kept : null;
}

function userKey(): string | null {
  const id = browserUser();
  return id ? `${POS_PREFIX}:${id}` : null;
}

function read(key: string | null): Positions {
  if (!key) return {};
  try {
    return JSON.parse(storage()?.getItem(key) || "{}") as Positions;
  } catch {
    return {};
  }
}
function write(key: string | null, p: Positions) {
  if (!key) return;
  try {
    storage()?.setItem(key, JSON.stringify(p));
  } catch {
    /* storage unavailable: the position is simply not kept locally */
  }
}
function settle(key: string | null, id: number | string, at: string) {
  const now = read(key);
  if (now[id]?.at === at) {
    now[id] = { ...now[id], pending: false };
    write(key, now);
  }
}

const offline = (err: unknown) => err instanceof TypeError || (typeof navigator !== "undefined" && navigator.onLine === false);
const status = (err: unknown): number | null =>
  err && typeof (err as { status?: unknown }).status === "number" ? (err as { status: number }).status : null;

export function localPosition(id: number): LocalPosition | null {
  return read(userKey())[id] ?? null;
}

/** Saves where the player is: here at once, on the server when it answers (else queued and sent later). */
export async function savePosition(post: Post, id: number, track: number, position: number, completed?: boolean): Promise<void> {
  const key = userKey();
  const at = new Date().toISOString();
  const extra = completed !== undefined ? { completed } : {};
  const all = read(key);
  all[id] = { track, position, at, ...extra, pending: true };
  write(key, all);
  try {
    await post(`/audiobooks/${id}/progress`, { track, position, ...extra }); // live: the server's clock decides
    settle(key, id, at);
  } catch (err) {
    if (offline(err)) return; // stays queued
    const code = status(err);
    if (code !== null && code >= 400 && code < 500 && code !== 401 && code !== 403) settle(key, id, at); // gone for good
  }
}

/** Sends this user's positions saved without a connection, each with its age. Returns how many went. */
export async function flushPositions(post: Post, now: () => number = Date.now): Promise<number> {
  const key = userKey();
  let sent = 0;
  for (const [id, p] of Object.entries(read(key))) {
    if (!p.pending) continue;
    const age = Math.max(0, (now() - Date.parse(p.at)) / 1000);
    try {
      await post(`/audiobooks/${id}/progress`, { track: p.track, position: p.position, age: Math.round(age),
                                                 ...(p.completed !== undefined ? { completed: p.completed } : {}) });
      sent++;
    } catch (err) {
      if (err instanceof TypeError) break; // still offline
      const code = status(err);
      if (code === null || code === 401 || code === 403 || code >= 500) break;
    }
    settle(key, id, p.at);
  }
  return sent;
}

export function pendingPositions(): number {
  return Object.values(read(userKey())).filter((p) => p.pending).length;
}

/** Where to start: the newer of the server's progress and this device's own (compared on this device's clock only
 * when the server's answer is older than the local save: a local position that is still pending wins). */
export function startPosition(detail: { id: number; progress: { track: number; position: number; updated_at: string } | null }):
  { track: number; position: number } {
  const local = localPosition(detail.id);
  const server = detail.progress;
  if (local && (!server || local.pending)) return { track: local.track, position: local.position };
  if (server) return { track: server.track, position: server.position };
  if (local) return { track: local.track, position: local.position };
  return { track: 0, position: 0 };
}

/** The copy stored on this device versus the server's audiobook: "none", "current", "outdated" (the files changed
 * on the server: never play the stored tracks by the server's track numbers) or "offline" (no server: the stored
 * copy plays with its own track list). */
export function copyState(stored: { detail: { stamp: string } } | null | undefined,
                          server: { stamp: string } | null | undefined): "none" | "current" | "outdated" | "offline" {
  if (!stored) return "none";
  if (!server) return "offline";
  return stored.detail.stamp === server.stamp ? "current" : "outdated";
}
