/**
 * "Download to browser": comics, manga and books stored in this browser (IndexedDB) and read without the server.
 *
 * The server sends a ZIP (the CBZ itself, or a page bundle for CBR/PDF) and a manifest saying where every page
 * starts in it; an EPUB book comes as it is (no pages: the EPUB reader opens the whole file, see `fileData`). The ZIP is stored in 8 MB chunks, so a 3 GB omnibus never sits in memory; a page is read by
 * slicing the stored file (stored pages: no copy at all; deflated pages: unpacked with the browser's own
 * DecompressionStream). Reading progress made offline is queued and sent when the server is reachable.
 * IndexedDB works over plain HTTP too; only opening the whole app without a network needs HTTPS.
 */
import { api, type ComicDetail, type Progress } from "./api";
import { browserUser } from "./audioLocal";
import { BrowserStore, CHUNK, done, pieces } from "./browserStore";
import { claimed, isMine, withMe, withoutMe, type Owned } from "./copyOwners";
import { PAGE_DAMAGED } from "./damagedPages";
import { t } from "./i18n";
import { newestPlace, type Known } from "./placeKeeper";
import { answerWithin, serverGone } from "./patience";
import * as queue from "./progressQueue";
import { isEpubBook as epubBook } from "./readerChoice";

export interface PageRef {
  offset: number;
  size: number;
  method: 0 | 8;
  type: string;
}
export interface OfflineComic extends Owned {
  id: number;
  detail: ComicDetail;
  /** where each page starts in the stored file; empty for an EPUB book (stored whole) */
  pages: PageRef[];
  size: number;
  chunks: number;
  savedAt: string;
  cover: Blob | null;
  /** whose progress `detail` carries (not said by downloads of older versions) */
  user?: number | null;
  /** the last place of each user of this browser that the server confirmed (null: none, started over) */
  places?: Record<number, Progress | null>;
}
type Manifest =
  | { state: "ready"; source: "original" | "bundle"; size: number; pages: PageRef[] }
  | { state: "preparing"; done: number; total: number }
  | { state: "error"; error: string };

export const supported = typeof indexedDB !== "undefined" && typeof ReadableStream !== "undefined";

const browser = new BrowserStore("realcomics-offline", "comics"); // legacy name, kept so existing downloads survive
const store = (name: "comics" | "chunks", mode?: IDBTransactionMode) => browser.store(name, mode);

const all = async (): Promise<OfflineComic[]> => (supported ? done((await store("comics")).getAll() as IDBRequest<OfflineComic[]>) : []);
const anyones = async (id: number): Promise<OfflineComic | undefined> =>
  supported ? done((await store("comics")).get(id) as IDBRequest<OfflineComic | undefined>) : undefined;

/** What this user downloaded to this browser (copyOwners.ts). */
export async function list(): Promise<OfflineComic[]> {
  return (await all()).filter(isMine);
}
/** The sizes of what only other users of this browser downloaded. */
export async function ofOthers(): Promise<number[]> {
  return (await all()).filter((c) => !isMine(c)).map((c) => c.size);
}
export async function get(id: number): Promise<OfflineComic | undefined> {
  const copy = await anyones(id);
  return copy && isMine(copy) ? copy : undefined;
}
/** Removes this user's download. The file stays while another user of this browser has it too. */
export async function remove(id: number): Promise<void> {
  const copy = await anyones(id);
  const others = copy && withoutMe(copy);
  if (!others) return wipe(id);
  await done((await store("comics", "readwrite")).put(others));
}
async function wipe(id: number): Promise<void> {
  await done((await store("comics", "readwrite")).delete(id));
  await done((await store("chunks", "readwrite")).delete(pieces(id)));
  openFiles.delete(id);
}

/** Frees what a download left behind that was cut off. */
export async function dropCutOff(): Promise<void> {
  if (supported) await browser.dropCutOff();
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

  const there = await anyones(detail.id).catch(() => undefined);
  if (there && !isMine(there) && there.detail.file_version === detail.file_version) {
    await done((await store("comics", "readwrite")).put(withMe(there))); // another user of this browser has it already
    return;
  }
  await browser.downloading(detail.id, (alive) => fetchInto(detail, manifest, onProgress, alive, signal, there));
}

type Ready = Extract<Manifest, { state: "ready" }>;
async function fetchInto(detail: ComicDetail, manifest: Ready, onProgress: (p: DownloadProgress) => void,
                         alive: () => void, signal?: AbortSignal, before?: Owned): Promise<void> {
  await wipe(detail.id).catch(() => undefined); // a previous, maybe partial download
  const res = await fetch(`/api/comics/${detail.id}/offline/file?source=${manifest.source}&v=${detail.file_version}`, { credentials: "same-origin", signal });
  if (!res.ok || !res.body) throw new Error(t("Download failed ({status})", { status: res.status }));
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
    alive();
    onProgress({ phase: "downloading", done: received, total: manifest.size });
    if (partSize >= CHUNK) await flush();
  }
  await flush();
  if (received !== manifest.size || !(await browser.complete(detail.id, index))) throw new Error("The download was incomplete — try again");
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
    user: browserUser(),
    users: before && (withoutMe(before)?.users ?? []),
  };
  // the record is written last: a comic counts as downloaded only once all of it is stored
  await done((await store("comics", "readwrite")).put(withMe(record)));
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
      const blobs = await done(s.getAll(pieces(id)) as IDBRequest<Blob[]>);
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
  if (!ref.size) throw new Error(PAGE_DAMAGED); // the server could not read it and kept its place
  const raw = f.slice(start, start + ref.size, ref.type);
  if (ref.method === 0) return raw;
  const stream = raw.stream().pipeThrough(new DecompressionStream("deflate-raw"));
  try {
    return new Blob([await new Response(stream).arrayBuffer()], { type: ref.type });
  } catch {
    throw new Error(PAGE_DAMAGED); // its data does not unpack: damaged in the file itself
  }
}

// --- where the reader is: this device's part of it (the rules: placeKeeper.ts) ---------------------

/** places the server confirmed in this tab (user:item) and when: details asked for earlier may not know them yet */
const confirmed = new Map<string, { progress: Progress; at: number }>();
const placeKey = (id: number) => `${browserUser()}:${id}`;

/** A place read here, written down before it is sent (progressQueue.ts). */
export function keepProgress(id: number, progress: queue.SavedProgress, from: string): void {
  queue.keep(browserUser(), id, progress, from);
}

/** Sends it. null: no connection (or the server is down): it stays queued for this user and goes later. */
export async function sendProgress(id: number, progress: queue.SavedProgress, from: string): Promise<queue.SaveAnswer | null> {
  const answer = await queue.send(api.save, browserUser(), id, progress, from);
  if (answer) placeConfirmed(id, answer);
  return answer;
}

/** Sends the progress that waits. The server keeps whatever is newer, so another device is not undone. */
export function flushProgress(): Promise<number> {
  return queue.flush(api.post, browserUser, Date.now, placeConfirmed);
}

export function pendingProgress(): number {
  return queue.pending(browserUser());
}

/** The server holds this place now: kept for this tab and with the downloaded copy. */
function placeConfirmed(id: number, a: queue.SaveAnswer): void {
  const progress: Progress = { page: a.page, completed: a.completed, location: a.location, percentage: a.percentage,
                               updated_at: a.updated_at, again: a.again };
  confirmed.set(placeKey(id), { progress, at: performance.now() });
  void keepWithCopy(id, progress);
}

/** The place goes with the downloaded copy, so the item opens there without the server. Nothing without a copy. */
async function keepWithCopy(id: number, progress: Progress | null): Promise<void> {
  const user = browserUser();
  if (!supported || !user) return;
  try {
    const s = await store("comics", "readwrite");
    const rec = await done(s.get(id) as IDBRequest<OfflineComic | undefined>);
    if (rec) await done(s.put({ ...claimed(rec), places: { ...rec.places, [user]: progress } }));
  } catch {
    /* storage unavailable: the copy opens at the place it was downloaded with */
  }
}

/** The progress was reset by hand ("Start over", "Mark as unread"): nothing of this device brings the old place back. */
export function forgetPlace(id: number): void {
  queue.forget(browserUser(), id);
  confirmed.delete(placeKey(id));
  void keepWithCopy(id, null);
}

const known = (p: Progress | null | undefined): Known<Progress> | null => (p ? { place: p, stamp: p.from ?? p.updated_at } : null);

/** `detail` with the newest place this device knows; `askedAt` (performance.now): when the server was asked for it. */
export function withNewestPlace(detail: ComicDetail, askedAt = 0): ComicDetail {
  const here = confirmed.get(placeKey(detail.id));
  const q = queue.queued(browserUser(), detail.id);
  const p = detail.progress;
  const newest = newestPlace<Progress>([known(p), here && here.at >= askedAt ? known(here.progress) : null], q && {
    at: q.at,
    from: q.from,
    place: {
      page: q.page,
      // as the server will work it out when the queue is sent (api/comics.py save_progress)
      completed: q.completed ?? ((!q.location && q.page >= detail.page_count - 1) || !!p?.completed),
      updated_at: q.at,
      // a book reopens at the queued position inside the chapter (entries from before books keep the old one)
      location: q.location !== undefined ? q.location : (p?.location ?? null),
      percentage: q.percentage ?? null,
    },
  });
  if (newest.unsent) return { ...detail, progress: { ...newest.place!, from: newest.stamp } };
  return newest.place === p ? detail : { ...detail, progress: newest.place };
}

/** An item's details from the server, never with a place older than the one just read here. */
export async function comicDetail(id: number): Promise<ComicDetail> {
  const askedAt = performance.now();
  return withNewestPlace(await api.get<ComicDetail>(`/comics/${id}`), askedAt);
}

/** An item's details for its reader: the server's. With a copy in this browser it does not wait for a server that does
 *  not answer: the details stored with the copy, at the newest place this device knows (an answer that comes after all
 *  goes to `late`). What the server refuses stays closed, with a copy or without. */
export async function openComic(id: number, late?: (detail: ComicDetail) => void): Promise<ComicDetail> {
  const asked = comicDetail(id).then((detail) => {
    // read further on another device: the copy opens there too when the server is gone
    if (detail.progress?.from === undefined) void keepWithCopy(id, detail.progress);
    return detail;
  });
  asked.catch(() => undefined); // looked at below
  const rec = await get(id).catch(() => undefined);
  if (!rec) return asked;
  try {
    return await answerWithin(asked, late);
  } catch (err) {
    if (!serverGone(err)) throw err;
    const book = rec.detail.book_files;
    return withNewestPlace({ ...rec.detail, progress: storedPlace(rec),
                             book_files: book && { ...book, read_id: id, place: null } }); // this file, not another one of its book
  }
}

function storedPlace(rec: OfflineComic): Progress | null {
  const user = browserUser();
  const own = user ? rec.places?.[user] : undefined;
  if (own !== undefined) return own;
  return rec.user === undefined || rec.user === user ? rec.detail.progress : null; // another user's place is not mine
}
