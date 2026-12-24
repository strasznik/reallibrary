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
import type { KeeperOptions, Known } from "./placeKeeper";

export interface StoredTrack {
  idx: number;
  size: number;
  chunks: number;
  mime: string;
}
export interface StoredAudiobook {
  id: number;
  detail: AudiobookDetail;
  size: number;
  savedAt: string;
  cover: Blob | null;
  tracks: StoredTrack[];
}
export type AudioDownloadProgress = { done: number; total: number; track: number; tracks: number };

const DB_NAME = "rl-audiobooks";
const CHUNK = 8 * 1024 * 1024;
export const supported = typeof indexedDB !== "undefined" && typeof ReadableStream !== "undefined";

let dbPromise: Promise<IDBDatabase> | null = null;
function db(): Promise<IDBDatabase> {
  dbPromise ??= new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = () => {
      const d = req.result;
      if (!d.objectStoreNames.contains("books")) d.createObjectStore("books", { keyPath: "id" });
      if (!d.objectStoreNames.contains("chunks")) d.createObjectStore("chunks");
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
  return dbPromise;
}
function done<T>(req: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}
async function store(name: "books" | "chunks", mode: IDBTransactionMode = "readonly"): Promise<IDBObjectStore> {
  return (await db()).transaction(name, mode).objectStore(name);
}
const range = (id: number, track?: number) =>
  track === undefined
    ? IDBKeyRange.bound([id, 0, 0], [id, Number.MAX_SAFE_INTEGER, Number.MAX_SAFE_INTEGER])
    : IDBKeyRange.bound([id, track, 0], [id, track, Number.MAX_SAFE_INTEGER]);

export async function list(): Promise<StoredAudiobook[]> {
  if (!supported) return [];
  return done((await store("books")).getAll() as IDBRequest<StoredAudiobook[]>);
}
export async function get(id: number): Promise<StoredAudiobook | undefined> {
  if (!supported) return undefined;
  return done((await store("books")).get(id) as IDBRequest<StoredAudiobook | undefined>);
}
export async function remove(id: number): Promise<void> {
  await done((await store("books", "readwrite")).delete(id));
  await done((await store("chunks", "readwrite")).delete(range(id)));
  for (const [key, url] of urls) {
    if (key.startsWith(`${id}:`)) {
      URL.revokeObjectURL(url);
      urls.delete(key);
    }
  }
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
  await remove(detail.id).catch(() => undefined);
  const total = detail.tracks.reduce((n, t) => n + t.size, 0);
  let received = 0;
  const stored: StoredTrack[] = [];
  for (const track of detail.tracks) {
    const res = await fetch(track.url, { credentials: "same-origin", signal });
    if (!res.ok || !res.body) throw new Error(`Download failed (${res.status})`);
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
      onProgress({ done: received, total, track: track.idx + 1, tracks: detail.tracks.length });
      if (partSize >= CHUNK) await flush();
    }
    await flush();
    if (got !== track.size) throw new Error("The download was incomplete — try again");
    stored.push({ idx: track.idx, size: got, chunks: index, mime: track.mime });
  }
  let cover: Blob | null = null;
  try {
    cover = await (await fetch(detail.cover_url, { credentials: "same-origin", signal })).blob();
  } catch {
    /* the cover is optional */
  }
  const record: StoredAudiobook = { id: detail.id, detail, size: received, savedAt: new Date().toISOString(), cover, tracks: stored };
  await done((await store("books", "readwrite")).put(record));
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
  const blobs = await done((await store("chunks")).getAll(range(id, idx)) as IDBRequest<Blob[]>);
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
