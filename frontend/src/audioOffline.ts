/**
 * Audiobooks stored in this browser or phone ("Download to device"): every track is fetched
 * once and kept in IndexedDB in 8 MB chunks (a 500 MB M4B never sits in memory); the player plays a track from a
 * Blob composed of its chunks (no copy), so it works without the server and over plain HTTP. Its own database
 * ("rl-audiobooks"), so the comics store (offline.ts) keeps its version.
 *
 * The listening position is kept here too (localStorage, per user and audiobook, audioLocal.ts): always written
 * locally, sent to the server when it answers; a position saved without a connection is queued and sent later with
 * its age, and the server keeps whichever is newer (api/audiobooks.py save_progress).
 */
import { api, type AudiobookDetail } from "./api";
import * as local from "./audioLocal";
import { BrowserStore, CHUNK, done, pieces } from "./browserStore";
import { claimed, isMine, withMe, withoutMe, type Owned } from "./copyOwners";
import { t } from "./i18n";
import type { KeeperOptions, Known } from "./placeKeeper";

export interface StoredTrack {
  idx: number;
  size: number;
  chunks: number;
  mime: string;
}
export interface StoredAudiobook extends Owned {
  id: number;
  detail: AudiobookDetail;
  size: number;
  savedAt: string;
  cover: Blob | null;
  tracks: StoredTrack[];
}
export type AudioDownloadProgress = { done: number; total: number; track: number; tracks: number };

export const supported = typeof indexedDB !== "undefined" && typeof ReadableStream !== "undefined";

const browser = new BrowserStore("rl-audiobooks", "books");
const store = (name: "books" | "chunks", mode?: IDBTransactionMode) => browser.store(name, mode);

const all = async (): Promise<StoredAudiobook[]> => (supported ? done((await store("books")).getAll() as IDBRequest<StoredAudiobook[]>) : []);
const anyones = async (id: number): Promise<StoredAudiobook | undefined> =>
  supported ? done((await store("books")).get(id) as IDBRequest<StoredAudiobook | undefined>) : undefined;

/** What this user downloaded to this browser (copyOwners.ts). */
export async function list(): Promise<StoredAudiobook[]> {
  return (await all()).filter(isMine);
}
/** The sizes of what only other users of this browser downloaded. */
export async function ofOthers(): Promise<number[]> {
  return (await all()).filter((b) => !isMine(b)).map((b) => b.size);
}
export async function get(id: number): Promise<StoredAudiobook | undefined> {
  const copy = await anyones(id);
  return copy && isMine(copy) ? copy : undefined;
}
/** The server showed this user the audiobook: a copy of an older version, which does not say whose it is, is theirs. */
export async function claim(id: number): Promise<void> {
  const copy = await anyones(id);
  const own = copy && claimed(copy);
  if (own && own !== copy) await done((await store("books", "readwrite")).put(own));
}
/** Removes this user's download. The files stay while another user of this browser has them too. */
export async function remove(id: number): Promise<void> {
  const copy = await anyones(id);
  const others = copy && withoutMe(copy);
  if (!others) return wipe(id);
  await done((await store("books", "readwrite")).put(others));
}
async function wipe(id: number): Promise<void> {
  await done((await store("books", "readwrite")).delete(id));
  await done((await store("chunks", "readwrite")).delete(pieces(id)));
  for (const [key, url] of urls) {
    if (key.startsWith(`${id}:`)) {
      URL.revokeObjectURL(url);
      urls.delete(key);
    }
  }
}

/** Frees what a download left behind that was cut off. */
export async function dropCutOff(): Promise<void> {
  if (supported) await browser.dropCutOff();
}

/** Space used by stored audiobooks (their own count) and what the browser lets this site use. */
export async function usage(): Promise<{ audiobooks: number; usage: number | null; quota: number | null }> {
  const books = await list().catch(() => [] as StoredAudiobook[]);
  const est = await navigator.storage?.estimate?.().catch(() => undefined);
  return { audiobooks: books.reduce((n, b) => n + b.size, 0), usage: est?.usage ?? null, quota: est?.quota ?? null };
}

/** Fetches every track into this browser. Resolves once all of it is stored (the record is written last). */
export async function download(detail: AudiobookDetail, onProgress: (p: AudioDownloadProgress) => void,
                               signal?: AbortSignal): Promise<void> {
  if (!supported) throw new Error("This browser cannot store downloads");
  void navigator.storage?.persist?.();
  const there = await anyones(detail.id).catch(() => undefined);
  if (there && !isMine(there) && there.detail.stamp === detail.stamp) {
    // another user of this browser has it already; the place in its details is that user's (kept in audioLocal.ts too)
    await done((await store("books", "readwrite")).put(withMe({ ...there, detail: { ...there.detail, progress: null } })));
    return;
  }
  await browser.downloading(detail.id, (alive) => fetchInto(detail, onProgress, alive, signal, there));
}

async function fetchInto(detail: AudiobookDetail, onProgress: (p: AudioDownloadProgress) => void, alive: () => void,
                         signal?: AbortSignal, before?: Owned): Promise<void> {
  await wipe(detail.id).catch(() => undefined);
  const total = detail.tracks.reduce((n, t) => n + t.size, 0);
  let received = 0;
  const stored: StoredTrack[] = [];
  for (const track of detail.tracks) {
    const res = await fetch(track.url, { credentials: "same-origin", signal });
    if (!res.ok || !res.body) throw new Error(t("Download failed ({status})", { status: res.status }));
    const reader = res.body.getReader();
    let index = 0;
    let got = 0;
    let parts: Uint8Array[] = [];
    let partSize = 0;
    const flush = async () => {
      if (!partSize) return;
      const blob = new Blob(parts as BlobPart[]);
      parts = [];
      partSize = 0;
      await done((await store("chunks", "readwrite")).put(blob, [detail.id, track.idx, index++]));
    };
    for (;;) {
      const { done: end, value } = await reader.read();
      if (end) break;
      parts.push(value);
      partSize += value.byteLength;
      got += value.byteLength;
      received += value.byteLength;
      alive();
      onProgress({ done: received, total, track: track.idx + 1, tracks: detail.tracks.length });
      if (partSize >= CHUNK) await flush();
    }
    await flush();
    if (got !== track.size) throw new Error("The download was incomplete — try again");
    stored.push({ idx: track.idx, size: got, chunks: index, mime: track.mime });
  }
  if (!(await browser.complete(detail.id, stored.reduce((n, s) => n + s.chunks, 0)))) {
    throw new Error("The download was incomplete — try again");
  }
  let cover: Blob | null = null;
  try {
    cover = await (await fetch(detail.cover_url, { credentials: "same-origin", signal })).blob();
  } catch {
    /* the cover is optional */
  }
  const record: StoredAudiobook = { id: detail.id, detail, size: received, savedAt: new Date().toISOString(), cover, tracks: stored,
                                    users: before && (withoutMe(before)?.users ?? []) };
  await done((await store("books", "readwrite")).put(withMe(record)));
}

// --- playing stored tracks ------------------------------------------------------------------------------------

const urls = new Map<string, string>();

/** An object URL for a stored track (a Blob composed of its chunks), or null when it is not stored here. */
export async function trackUrl(id: number, idx: number): Promise<string | null> {
  const key = `${id}:${idx}`;
  const hit = urls.get(key);
  if (hit) return hit;
  const rec = await get(id);
  const track = rec?.tracks.find((t) => t.idx === idx);
  if (!rec || !track) return null;
  const blobs = await done((await store("chunks")).getAll(pieces(id, idx)) as IDBRequest<Blob[]>);
  if (blobs.length !== track.chunks) return null;
  const url = URL.createObjectURL(new Blob(blobs, { type: track.mime }));
  urls.set(key, url);
  return url;
}

export async function coverUrl(id: number): Promise<string | null> {
  const key = `${id}:cover`;
  const hit = urls.get(key);
  if (hit) return hit;
  const rec = await get(id);
  if (!rec?.cover) return null;
  const url = URL.createObjectURL(rec.cover);
  urls.set(key, url);
  return url;
}

// --- listening position (audioLocal.ts: per user, server-stamped live saves, queued saves sent with their age) ---

const post: local.Post = (path, body) => api.post(path, body);
export type { AudioPlace, LocalPosition, ServerPosition } from "./audioLocal";
export const { knownPosition, pendingPositions, rememberPosition, startPosition, setPositionsUser, copyState } = local;

/** what the player needs to know of the place in what it plays (an audiobook, a podcast's episode) */
export interface AudioPlaces extends Known<local.AudioPlace>, Pick<KeeperOptions<local.AudioPlace>, "keep" | "send"> {
  /** names the item: another name is another place */
  item: string;
  start: local.AudioPlace;
}

/** The place an audiobook is played at: where to start, and where the next ones go (this browser at once, and the
 *  server). `onSaved` gets the server's answer. */
export function audiobookPlaces(detail: AudiobookDetail, onSaved: (answer: local.ServerPosition) => void): AudioPlaces {
  return {
    item: `audiobook:${detail.id}`,
    ...local.startPosition(detail),
    keep: (place, from) => local.keepPosition(detail.id, place, from),
    send: async (place, from) => {
      const p = await local.sendPosition(api.save, detail.id, place, from);
      if (!p) return null;
      onSaved(p);
      return { ...local.knownPosition(p)!, elsewhere: p.elsewhere };
    },
  };
}

/** Sends this user's positions saved without a connection. Returns how many went. */
export function flushPositions(): Promise<number> {
  return local.flushPositions(post);
}
