/**
 * "Download to browser": comics, manga and books stored in this browser (IndexedDB) and read without the server.
 *
 * The server sends a ZIP (the CBZ itself, or a page bundle for CBR/PDF) and a manifest saying where every page
 * starts in it; an EPUB book comes as it is (no pages: the EPUB reader opens the whole file, see `fileData`). The ZIP is stored in 8 MB chunks, so a 3 GB omnibus never sits in memory; a page is read by
 * slicing the stored file (stored pages: no copy at all; deflated pages: unpacked with the browser's own
 * DecompressionStream). Reading progress made offline is queued and sent when the server is reachable.
 * IndexedDB works over plain HTTP too; only opening the whole app without a network needs HTTPS.
 */
import { api, ApiError, type ComicDetail } from "./api";
import { isEpubBook as epubBook } from "./readerChoice";

export interface PageRef {
  offset: number;
  size: number;
  method: 0 | 8;
  type: string;
}
export interface OfflineComic {
  id: number;
  detail: ComicDetail;
  /** where each page starts in the stored file; empty for an EPUB book (stored whole) */
  pages: PageRef[];
  size: number;
  chunks: number;
  savedAt: string;
  cover: Blob | null;
}
type Manifest =
  | { state: "ready"; source: "original" | "bundle"; size: number; pages: PageRef[] }
  | { state: "preparing"; done: number; total: number }
  | { state: "error"; error: string };

const DB_NAME = "realcomics-offline"; // legacy name, kept so existing downloads survive
const CHUNK = 8 * 1024 * 1024;
export const supported = typeof indexedDB !== "undefined" && typeof ReadableStream !== "undefined";

let dbPromise: Promise<IDBDatabase> | null = null;
function db(): Promise<IDBDatabase> {
  dbPromise ??= new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = () => {
      const d = req.result;
      if (!d.objectStoreNames.contains("comics")) d.createObjectStore("comics", { keyPath: "id" });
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
async function store(name: "comics" | "chunks", mode: IDBTransactionMode = "readonly"): Promise<IDBObjectStore> {
  return (await db()).transaction(name, mode).objectStore(name);
}

export async function list(): Promise<OfflineComic[]> {
  if (!supported) return [];
  return done((await store("comics")).getAll() as IDBRequest<OfflineComic[]>);
}
export async function get(id: number): Promise<OfflineComic | undefined> {
  if (!supported) return undefined;
  return done((await store("comics")).get(id) as IDBRequest<OfflineComic | undefined>);
}
export async function remove(id: number): Promise<void> {
  await done((await store("comics", "readwrite")).delete(id));
  await done((await store("chunks", "readwrite")).delete(IDBKeyRange.bound([id, 0], [id, Number.MAX_SAFE_INTEGER])));
  openFiles.delete(id);
}

/** Space the browser lets this site use, when it tells. */
export async function quota(): Promise<{ usage: number; quota: number } | null> {
  const est = await navigator.storage?.estimate?.();
  return est?.quota ? { usage: est.usage ?? 0, quota: est.quota } : null;
}

/** An EPUB book: stored whole and read by the EPUB reader (Books, Magazines and e-books waiting in the Dump; the
 *  rule is readerChoice.isEpubBook, shared with ReadRoute). */
export function isEpubBook(c: Pick<ComicDetail, "library_kind" | "format" | "file_ext" | "is_dump">): boolean {
  return epubBook(c);
}

/**
 * Whether "Download to browser" is offered: comics, manga and the books the browser reads (EPUB/KEPUB in the
 * EPUB reader, PDF in the page reader). Not download-only e-books (MOBI, FB2, ...) or a book's attachments:
 * they open in other apps anyway (the server refuses them too, services/offline.mode).
 */
export function canStore(c: Pick<ComicDetail, "library_kind" | "format" | "file_ext" | "is_dump">): boolean {
  if (c.format === "attachment") return false;
  // an artbook's format is "book" since 0.28: it is stored page by page like a comic
  if (c.library_kind !== "book" && (c.format !== "book" || c.library_kind === "artbook")) return true;
  // 0.51: a book in a comic archive (CBZ, CBR, CB7, CBT) is read page by page, stored like a comic
  return c.file_ext === ".pdf" || isEpubBook(c) || [".cbz", ".cbr", ".cb7", ".cbt"].includes(c.file_ext);
}

export type DownloadProgress = { phase: "preparing" | "downloading"; done: number; total: number };

/** Downloads a comic into this browser. Resolves when it is stored; the progress callback follows it. */
export async function download(detail: ComicDetail, onProgress: (p: DownloadProgress) => void, signal?: AbortSignal): Promise<void> {
  if (!supported) throw new Error("This browser cannot store downloads");
  let manifest: Manifest = await api.get<Manifest>(`/comics/${detail.id}/offline`);
  while (manifest.state === "preparing") {  // CBR / PDF: the server builds a page bundle first (an EPUB is ready at once)
    onProgress({ phase: "preparing", done: manifest.done, total: manifest.total });
    await new Promise((r) => setTimeout(r, 800));
    if (signal?.aborted) throw new DOMException("Cancelled", "AbortError");
    manifest = await api.get<Manifest>(`/comics/${detail.id}/offline`);
  }
  if (manifest.state === "error") throw new Error(manifest.error);
  void navigator.storage?.persist?.(); // ask the browser not to evict downloads under storage pressure

  await remove(detail.id).catch(() => undefined); // a previous, maybe partial download
  const res = await fetch(`/api/comics/${detail.id}/offline/file?source=${manifest.source}`, { credentials: "same-origin", signal });
  if (!res.ok || !res.body) throw new Error(`Download failed (${res.status})`);
  const reader = res.body.getReader();
  let index = 0;
  let received = 0;
  let parts: Uint8Array[] = [];
  let partSize = 0;
  const flush = async () => {
    if (!partSize) return;
    const blob = new Blob(parts as BlobPart[]);
    parts = [];
    partSize = 0;
    await done((await store("chunks", "readwrite")).put(blob, [detail.id, index++]));
  };
  for (;;) {
    const { done: end, value } = await reader.read();
    if (end) break;
    parts.push(value);
    partSize += value.byteLength;
    received += value.byteLength;
    onProgress({ phase: "downloading", done: received, total: manifest.size });
    if (partSize >= CHUNK) await flush();
  }
  await flush();
  if (received !== manifest.size) throw new Error("The download was incomplete — try again");
  let cover: Blob | null = null;
  try {
    cover = await (await fetch(detail.cover_url, { credentials: "same-origin" })).blob();
  } catch {
    /* the cover is optional */
  }
  const record: OfflineComic = {
    id: detail.id,
    detail,
    pages: manifest.pages,
    size: manifest.size,
    chunks: index,
    savedAt: new Date().toISOString(),
    cover,
  };
  // the record is written last: a comic counts as downloaded only once all of it is stored
  await done((await store("comics", "readwrite")).put(record));
}

// --- reading pages out of the stored ZIP ---------------------------------------------------------

const openFiles = new Map<number, Promise<{ file: Blob; rec: OfflineComic }>>();

async function file(id: number) {
  let p = openFiles.get(id);
  if (!p) {
    p = (async () => {
      const rec = await get(id);
      if (!rec) throw new Error("Not downloaded");
      const s = await store("chunks");
      const blobs = await done(s.getAll(IDBKeyRange.bound([id, 0], [id, Number.MAX_SAFE_INTEGER])) as IDBRequest<Blob[]>);
      return { file: new Blob(blobs), rec }; // a composite blob: no copy of the data
    })();
    openFiles.set(id, p);
    // a failed open is not kept: "Retry" in the reader tries IndexedDB again
    p.catch(() => openFiles.get(id) === p && openFiles.delete(id));
  }
  return p;
}

/** The whole stored file (an EPUB book for the EPUB reader), composed from its chunks. */
export async function fileData(id: number): Promise<ArrayBuffer> {
  const { file: f } = await file(id);
  return f.arrayBuffer();
}

/** One page as a Blob (stored pages are a slice of the stored file; deflated ones are unpacked). */
export async function pageBlob(id: number, index: number): Promise<Blob> {
  const { file: f, rec } = await file(id);
  const ref = rec.pages[index];
  if (!ref) throw new Error("No such page");
  const header = new DataView(await f.slice(ref.offset, ref.offset + 30).arrayBuffer());
  if (header.getUint32(0, true) !== 0x04034b50) throw new Error("Damaged download — download it again");
  const start = ref.offset + 30 + header.getUint16(26, true) + header.getUint16(28, true);
  const raw = f.slice(start, start + ref.size, ref.type);
  if (ref.method === 0) return raw;
  const stream = raw.stream().pipeThrough(new DecompressionStream("deflate-raw"));
  return new Blob([await new Response(stream).arrayBuffer()], { type: ref.type });
}

// --- reading progress made offline ----------------------------------------------------------------

const QUEUE_KEY = "rc-progress-queue";
// `location` (an EPUB CFI) came with books; entries queued before it have none
type Queued = Record<string, { page: number; completed?: boolean; at: string; location?: string }>;

function readQueue(): Queued {
  try {
    return JSON.parse(localStorage.getItem(QUEUE_KEY) || "{}") as Queued;
  } catch {
    return {};
  }
}
function writeQueue(q: Queued) {
  try {
    localStorage.setItem(QUEUE_KEY, JSON.stringify(q));
  } catch {
    /* storage unavailable: progress is simply not kept offline */
  }
}

/**
 * Saves reading progress (for a book also the position inside the chapter, an EPUB CFI); without a connection
 * it is queued (the latest position per item) and sent later.
 */
export async function saveProgress(comicId: number, page: number, completed?: boolean, location?: string,
                                   percentage?: number | null): Promise<void> {
  const at = new Date().toISOString();
  const body: { page: number; completed?: boolean; location?: string; percentage?: number } = { page };
  if (completed !== undefined) body.completed = completed;
  if (location) body.location = location;
  if (percentage != null) body.percentage = percentage; // shared with e-paper readers (KOSync)
  try {
    await api.post(`/comics/${comicId}/progress`, body);
  } catch (err) {
    if (err instanceof TypeError || !navigator.onLine) {  // network error, not a server answer
      const q = readQueue();
      q[comicId] = location ? { page, completed, at, location } : { page, completed, at };
      writeQueue(q);
      return;
    }
    throw err;
  }
}

/**
 * `detail` with the progress queued offline when that is newer than the one it carries. Offline, the details
 * come from the download (progress as it was then), so without this a downloaded comic reopens where it was
 * when it was downloaded instead of where it was left.
 */
export function withQueuedProgress(detail: ComicDetail): ComicDetail {
  const q = readQueue()[detail.id];
  if (!q) return detail;
  const p = detail.progress;
  if (p && Date.parse(p.updated_at) >= Date.parse(q.at)) return detail; // the server already has newer progress
  // `completed` as the server will work it out when the queue is sent (api/comics.py save_progress)
  const completed = q.completed ?? ((!q.location && q.page >= detail.page_count - 1) || !!p?.completed);
  // a book reopens at the queued position inside the chapter (entries from before books keep the old one)
  const location = q.location !== undefined ? q.location : (p?.location ?? null);
  return { ...detail, progress: { page: q.page, completed, updated_at: q.at, location } };
}

/** Sends progress saved while offline. The server keeps whatever is newer, so another device is not undone. */
export async function flushProgress(): Promise<number> {
  const q = readQueue();
  let sent = 0;
  for (const [id, item] of Object.entries(q)) {
    try {
      await api.post(`/comics/${id}/progress`, {
        page: item.page,
        completed: item.completed,
        at: item.at,
        ...(item.location ? { location: item.location } : {}),
      });
      delete q[id];
      sent++;
    } catch (err) {
      if (err instanceof TypeError) break; // still offline
      // signed out, CSRF refused or the server failing: keep it and try again later
      if (!(err instanceof ApiError) || err.status === 401 || err.status === 403 || err.status >= 500) break;
      delete q[id]; // the server refused this one (comic gone, bad request): drop it
    }
  }
  writeQueue(q);
  return sent;
}

export function pendingProgress(): number {
  return Object.keys(readQueue()).length;
}
