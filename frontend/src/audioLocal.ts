/**
 * Listening positions kept in this browser, without the network layer so a test can run it:
 *
 * - per USER: the key is `rl-audio-positions:<user id>`; on a shared tablet user B never starts from A's
 *   position and A's unsent positions are never posted as B's. Without a server (offline shell) the last signed-in
 *   user of this browser is used.
 * - a live save carries no time: the server's clock stamps it, and it says which place it started from. Only a save
 *   that could not be sent is queued; it is sent later with its AGE in seconds (how long ago it was listened to), so a
 *   device whose clock is off by minutes still compares correctly with the server's positions.
 * - where to start: the newest place known (placeKeeper.ts), the server's, or one of this device.
 * - a stored copy is only used when it is the server's current audiobook (`copyState`).
 */
import { laterStamp, newestPlace, resumes, type Known } from "./placeKeeper";

export interface AudioPlace {
  track: number;
  position: number;
  completed?: boolean;
}
/** a place as the server tells it (api/audiobooks.py); `again`: finished before and listened to since */
export interface ServerPosition extends AudioPlace {
  completed: boolean;
  updated_at: string;
  again?: boolean;
  elsewhere?: boolean;
}
export interface LocalPosition extends AudioPlace {
  again?: boolean;
  /** when it was listened to, by this device's clock (ISO); only ever compared with this device's clock */
  at: string;
  /** not on the server yet, and the time stamp of the server's place it started from ("" = none) */
  pending?: boolean;
  from?: string;
  /** on the server: its time stamp there (entries of older versions do not say) */
  stamp?: string;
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
/** The entry sent is no longer waiting: the server's place takes its seat (without an answer the entry just stays). */
function settle(key: string | null, id: number | string, at: string, answer?: ServerPosition) {
  const now = read(key);
  if (now[id]?.at !== at) return; // a newer one was written down meanwhile
  now[id] = answer?.updated_at ? fromServer(answer) : { ...now[id], pending: false };
  write(key, now);
}

const offline = (err: unknown) => err instanceof TypeError || (typeof navigator !== "undefined" && navigator.onLine === false);
const status = (err: unknown): number | null =>
  err && typeof (err as { status?: unknown }).status === "number" ? (err as { status: number }).status : null;

export function localPosition(id: number): LocalPosition | null {
  return read(userKey())[id] ?? null;
}

/** Writes the player's place down on this device, before it is sent. `from`: the server's time stamp of the place it
 *  started from. */
export function keepPosition(id: number, place: AudioPlace, from: string): void {
  const key = userKey();
  const all = read(key);
  all[id] = { ...place, at: new Date().toISOString(), pending: true, from };
  write(key, all);
}

/** The place the server holds: kept for this device when it is newer than its own (listened further elsewhere), so the
 *  stored copy starts there without the server. */
export function rememberPosition(id: number, server: ServerPosition | null): void {
  const key = userKey();
  const all = read(key);
  if (!key || !server || all[id]?.pending || laterStamp(all[id]?.stamp ?? "", server.updated_at) === all[id]?.stamp) return;
  all[id] = fromServer(server);
  write(key, all);
}

function fromServer(p: ServerPosition): LocalPosition {
  return { track: p.track, position: p.position, completed: p.completed, again: p.again, at: p.updated_at, stamp: p.updated_at };
}

/** Sends the place written down with `keepPosition`. null: it cannot go through now and stays queued. Any other failure
 *  is thrown. */
export async function sendPosition(post: Post, id: number, place: AudioPlace, from: string): Promise<ServerPosition | null> {
  const key = userKey();
  const at = read(key)[id]?.at ?? "";
  try {
    const answer = (await post(`/audiobooks/${id}/progress`, { ...place, based_on: from })) as ServerPosition;
    settle(key, id, at, answer); // live: the server's clock decides
    return answer;
  } catch (err) {
    if (offline(err)) return null;
    const code = status(err);
    if (code === null || code === 401 || code === 403 || code >= 500) return null;
    settle(key, id, at); // gone for good
    throw err;
  }
}

/** Sends this user's positions saved without a connection, each with its age. Returns how many went. */
export async function flushPositions(post: Post, now: () => number = Date.now): Promise<number> {
  const key = userKey();
  let sent = 0;
  for (const [id, p] of Object.entries(read(key))) {
    if (!p.pending) continue;
    const age = Math.max(0, (now() - Date.parse(p.at)) / 1000);
    let answer: ServerPosition | undefined;
    try {
      answer = (await post(`/audiobooks/${id}/progress`, { track: p.track, position: p.position, age: Math.round(age),
                                                 ...(p.completed !== undefined ? { completed: p.completed } : {}) })) as ServerPosition;
      sent++;
    } catch (err) {
      if (err instanceof TypeError) break; // still offline
      const code = status(err);
      if (code === null || code === 401 || code === 403 || code >= 500) break;
    }
    settle(key, id, p.at, answer);
  }
  return sent;
}

export function pendingPositions(): number {
  return Object.values(read(userKey())).filter((p) => p.pending).length;
}

/** The server's place with its time stamp; a finished audiobook without one has only the mark. */
export function knownPosition(p: ServerPosition | null): Known<AudioPlace> | null {
  if (!p) return null;
  return { place: p.completed && !p.track && !p.position ? null : { track: p.track, position: p.position }, stamp: p.updated_at };
}

/** The newest place known for the audiobook (`detail`: the server's, or stored with the copy), and where the player
 *  starts: there, or at the beginning of a finished audiobook. */
export function startPosition(detail: { id: number; duration_s?: number; tracks?: { start: number }[]; progress: ServerPosition | null }):
  Known<AudioPlace> & { start: AudioPlace } {
  const local = localPosition(detail.id);
  const server = detail.progress;
  const sent = local && !local.pending && local.stamp ? { place: { ...local, completed: !!local.completed }, stamp: local.stamp } : null;
  const newest = newestPlace<AudioPlace & { completed: boolean; again?: boolean; from?: string }>(
    [server && { place: server, stamp: server.updated_at }, sent],
    local?.pending ? { place: { ...local, completed: local.completed ?? !!server?.completed }, at: local.at, from: local.from } : null,
  );
  // an entry of an older version that was sent: better than nothing when the server's is not known
  const p = newest.place ?? (local && { ...local, completed: !!local.completed });
  if (!p) return { place: null, stamp: "", start: { track: 0, position: 0 } };
  const share = ((detail.tracks?.[p.track]?.start ?? 0) + p.position) / (detail.duration_s || Infinity);
  const place = { track: p.track, position: p.position };
  return { place, stamp: newest.stamp, start: resumes(p, share) ? place : { track: 0, position: 0 } };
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
