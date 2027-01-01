// checks src/offline.ts, src/audioOffline.ts and src/copyOwners.ts (what is downloaded to a shared browser opens only for
// the user who downloaded it, and only when the server does not answer; what the server refuses stays closed).
// Run: node scripts/test-offline-copies.mjs
import "./ts-imports.mjs";
import assert from "node:assert/strict";
import test, { beforeEach } from "node:test";

const answer = (run) => {
  const req = {};
  queueMicrotask(() => {
    req.result = run();
    req.onsuccess?.();
  });
  return req;
};
const databases = {}; // {database: {store: Map(key -> value)}}
const keyOf = (key) => JSON.stringify(key);
const within = (key, query) => (query.of ? keyOf(JSON.parse(key).slice(0, query.of.length)) === keyOf(query.of) : key === keyOf(query));
globalThis.IDBKeyRange = { bound: (of) => ({ of }) };
globalThis.indexedDB = {
  open: (name) =>
    answer(() => {
      const stores = (databases[name] ??= {});
      const objectStore = (at) => {
        const map = (stores[at] ??= new Map());
        const found = (q) => [...map].filter(([k]) => q === undefined || within(k, q));
        return {
          put: (value, key) => answer(() => void map.set(keyOf(key ?? value.id), structuredClone(value))),
          get: (key) => answer(() => map.get(keyOf(key))),
          getAll: (q) => answer(() => found(q).map(([, v]) => v)),
          count: (q) => answer(() => found(q).length),
          delete: (q) => answer(() => found(q).forEach(([k]) => map.delete(k))),
        };
      };
      return { transaction: () => ({ objectStore }) };
    }),
};
const kept = new Map();
globalThis.localStorage = {
  getItem: (k) => kept.get(k) ?? null,
  setItem: (k, v) => void kept.set(k, String(v)),
  removeItem: (k) => void kept.delete(k),
};
globalThis.window = Object.assign(new EventTarget(), { location: { origin: "http://localhost" } });
globalThis.document = { documentElement: {} };

/** what the server says to a path: a status, a body, or "gone" (no connection) */
let server = () => "gone";
let asked = [];
globalThis.fetch = async (url) => {
  asked.push(String(url));
  const said = server(String(url));
  if (said === "gone") throw new TypeError("Failed to fetch");
  if (typeof said === "number") return Response.json({ detail: "refused" }, { status: said });
  return said instanceof Uint8Array ? new Response(said) : Response.json(said);
};

const { setPositionsUser } = await import("../src/audioLocal.ts");
const comics = await import("../src/offline.ts");
const audio = await import("../src/audioOffline.ts");

const [ANN, BEN] = [1, 2];
const PLACE = { page: 3, completed: false, updated_at: "2026-05-01T10:00:00Z" };
const comic = (id, version = "1") => ({ id, file_version: version, page_count: 9, cover_url: `/cover/${id}`, progress: PLACE, book_files: null });
const audiobook = (id) => ({ id, stamp: "s1", cover_url: "/cover", progress: { track: 1, position: 5, completed: false, updated_at: "2026-05-01T10:00:00Z" },
                             tracks: [{ idx: 0, size: 3, url: `/api/track/${id}`, mime: "audio/mpeg" }] });
const online = (url) => (/offline\/file|track/.test(url) ? new Uint8Array([1, 2, 3])
  : url.endsWith("/offline") ? { state: "ready", source: "original", size: 3, pages: [] } : comic(Number(url.split("/").at(-1))));
const ids = async (store) => (await store.list()).map((c) => c.id);
const as = (user) => setPositionsUser(user);

beforeEach(() => {
  for (const stores of Object.values(databases)) for (const map of Object.values(stores)) map.clear();
  kept.clear();
  asked = [];
  server = online;
  as(ANN);
});

test("a copy is listed and opened only for the user who downloaded it", async () => {
  await comics.download(comic(7), () => undefined);
  await audio.download(audiobook(8), () => undefined);
  assert.deepEqual([await ids(comics), await ids(audio)], [[7], [8]]);
  as(BEN);
  assert.deepEqual([await ids(comics), await ids(audio)], [[], []]);
  assert.deepEqual([await comics.get(7), await audio.get(8), await audio.trackUrl(8, 0)], [undefined, undefined, null]);
  assert.deepEqual([await comics.ofOthers(), await audio.ofOthers()], [[3], [3]]);
  server = () => "gone";
  await assert.rejects(comics.openComic(7), TypeError);
  as(null); // the offline shell knows nobody: the last signed-in user of this browser
  assert.deepEqual(await ids(comics), []);
  as(ANN);
  as(null);
  assert.deepEqual([await ids(comics), (await comics.openComic(7)).progress.page], [[7], 3]);
});

test("the copy is for a server that does not answer, never for one that refuses", async () => {
  await comics.download(comic(7), () => undefined);
  for (const status of [401, 403, 404, 500]) {
    server = () => status;
    await assert.rejects(comics.openComic(7), (err) => err.status === status);
  }
  for (const nothing of ["gone", 502, 503, 504]) {
    server = () => nothing;
    assert.equal((await comics.openComic(7)).id, 7);
  }
});

test("two users who downloaded the same item share the copy until the last one removes it", async () => {
  await comics.download(comic(7), () => undefined);
  await audio.download(audiobook(8), () => undefined);
  as(BEN);
  asked = [];
  await comics.download(comic(7), () => undefined);
  await audio.download(audiobook(8), () => undefined);
  assert.deepEqual(asked, ["/api/comics/7/offline"]); // the server was asked whether he may, nothing was fetched again
  assert.deepEqual([await ids(comics), await ids(audio)], [[7], [8]]);
  server = () => "gone";
  assert.equal((await comics.openComic(7)).progress, null); // not at her place
  assert.equal((await audio.get(8)).detail.progress, null);
  await comics.remove(7);
  await audio.remove(8);
  assert.deepEqual([await ids(comics), await ids(audio)], [[], []]);
  as(ANN);
  assert.deepEqual([await ids(comics), await ids(audio)], [[7], [8]]);
  assert.equal((await comics.fileData(7)).byteLength, 3);
  await comics.remove(7);
  assert.equal(databases["realcomics-offline"].chunks.size, 0);
  // the file changed meanwhile: the new one takes the old one's place, for both
  server = online;
  await comics.download(comic(7), () => undefined);
  as(BEN);
  await comics.download(comic(7, "2"), () => undefined);
  as(ANN);
  assert.equal((await comics.get(7)).detail.file_version, "2");
});

test("a copy of an older version opens as before, and is the user's once the server showed the item", async () => {
  await comics.download(comic(7), () => undefined);
  await audio.download(audiobook(8), () => undefined);
  for (const [name, at] of [["realcomics-offline", "comics"], ["rl-audiobooks", "books"]])
    for (const rec of databases[name][at].values()) {
      delete rec.user;
      delete rec.users;
    }
  server = () => "gone";
  assert.equal((await comics.openComic(7)).id, 7);
  server = online;
  await comics.openComic(7);
  await audio.claim(8);
  await new Promise((r) => setTimeout(r, 20));
  as(BEN);
  assert.deepEqual([await ids(comics), await ids(audio)], [[], []]);
});
