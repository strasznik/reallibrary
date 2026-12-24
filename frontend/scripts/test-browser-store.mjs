// checks src/browserStore.ts (what is downloaded to this browser: pieces nobody lists are freed, not those of a
// download in another tab; the database is opened again when the browser closed it).
// Run: node scripts/test-browser-store.mjs
import assert from "node:assert/strict";
import test from "node:test";

/** as much of IndexedDB as the store uses, in memory: two object stores, keys compared as the browser does */
class Closed extends Error {}
const order = (a, b) => {
  if (Array.isArray(a) !== Array.isArray(b)) return Array.isArray(a) ? 1 : -1;
  if (!Array.isArray(a)) return a - b;
  for (let i = 0; i < Math.min(a.length, b.length); i++) if (order(a[i], b[i])) return order(a[i], b[i]);
  return a.length - b.length;
};
const answer = (run) => {
  const req = {};
  queueMicrotask(() => {
    try {
      req.result = run();
      req.onsuccess?.();
    } catch (err) {
      req.error = err;
      req.onerror?.();
    }
  });
  return req;
};
const data = { books: [], chunks: [] }; // [key, value]
let live = null;
let opened = 0;
let failing = 0;
const within = (key, range) => order(key, range.lower) >= 0 && order(key, range.upper) <= 0;
const objectStore = (name) => ({
  put: (value, key) => answer(() => data[name].push([key ?? value.id, value])),
  count: (range) => answer(() => data[name].filter(([key]) => within(key, range)).length),
  getAllKeys: () => answer(() => data[name].map(([key]) => key)),
  delete: (range) => answer(() => void (data[name] = data[name].filter(([key]) => !within(key, range)))),
});
globalThis.IDBKeyRange = { bound: (lower, upper) => ({ lower, upper }) };
globalThis.indexedDB = {
  open: () =>
    answer(() => {
      opened++;
      if (failing-- > 0) throw new Error("not now");
      const db = {};
      db.transaction = (name) => {
        if (live !== db) throw new Closed("The database connection is closing.");
        return { objectStore: () => objectStore(name) };
      };
      return (live = db);
    }),
};
const kept = new Map();
globalThis.localStorage = {
  getItem: (k) => kept.get(k) ?? null,
  setItem: (k, v) => void kept.set(k, v),
  removeItem: (k) => void kept.delete(k),
};
const leaving = new Set();
globalThis.window = {
  addEventListener: (_, fn) => leaving.add(fn),
  removeEventListener: (_, fn) => leaving.delete(fn),
};
const { BrowserStore, cutOff, done, pieces } = await import("../src/browserStore.ts");

const fresh = () => {
  Object.assign(data, { books: [], chunks: [] });
  kept.clear();
  return new BrowserStore("test", "books");
};
const put = async (s, name, ...args) => done((await s.store(name, "readwrite")).put(...args));
const ids = () => [...new Set(data.chunks.map(([key]) => key[0]))];

test("pieces of one item, or of one of its files", () => {
  assert.ok(within([7, 0], pieces(7)) && within([7, 12, 3], pieces(7)));
  assert.ok(!within([6, 9], pieces(7)) && !within([8, 0], pieces(7)));
  assert.ok(within([7, 2, 5], pieces(7, 2)) && !within([7, 3, 0], pieces(7, 2)));
});

test("only pieces without a record and without a running download are cut off", () => {
  const keys = [[1, 0], [1, 1], [2, 0], [3, 0, 0], [3, 0, 1]];
  assert.deepEqual(cutOff(keys, [2], () => false), [1, 3]);
  assert.deepEqual(cutOff(keys, [2], (id) => id === 3), [1]);
  assert.deepEqual(cutOff([], [2], () => false), []);
});

test("a closed tab leaves pieces: freed at the next start, what is downloaded stays", async () => {
  const s = fresh();
  await put(s, "chunks", "piece", [1, 0]);
  await put(s, "books", { id: 1 });
  void s.downloading(2, () => new Promise(() => undefined)); // the tab ends in the middle
  await put(s, "chunks", "piece", [2, 0]);
  await s.dropCutOff();
  assert.deepEqual(ids(), [1, 2], "another tab does not touch a download under way");
  for (const fn of leaving) fn();
  await s.dropCutOff();
  assert.deepEqual(ids(), [1]);
});

test("a tab that ended without a word counts as cut off after a while", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: 1_000_000 });
  const s = fresh();
  let alive;
  void s.downloading(2, (say) => new Promise(() => (alive = say)));
  await put(s, "chunks", "piece", [2, 0]);
  t.mock.timers.setTime(1_000_000 + 9 * 60_000);
  alive();
  t.mock.timers.setTime(1_000_000 + 18 * 60_000);
  await s.dropCutOff();
  assert.deepEqual(ids(), [2], "it still said that it goes on 9 minutes ago");
  t.mock.timers.setTime(1_000_000 + 20 * 60_000);
  await s.dropCutOff();
  assert.deepEqual(ids(), []);
  leaving.clear();
});

test("a download is not taken for complete when pieces are missing, and leaves no mark behind", async () => {
  const s = fresh();
  const result = await s.downloading(5, async () => {
    await put(s, "chunks", "a", [5, 0]);
    await put(s, "chunks", "b", [5, 1]);
    return [await s.complete(5, 2), await s.complete(5, 3)];
  });
  assert.deepEqual(result, [true, false]);
  await assert.rejects(s.downloading(5, async () => Promise.reject(new Error("no connection"))));
  assert.equal(kept.size, 0);
  assert.equal(leaving.size, 0);
});

test("closed by the browser, or not opened the first time: opened again", async () => {
  const s = fresh();
  await put(s, "chunks", "a", [1, 0]);
  live = null; // the browser closes it under the page
  opened = 0;
  await put(s, "chunks", "b", [1, 1]);
  assert.equal(data.chunks.length, 2);
  assert.equal(opened, 1);
  failing = 1;
  const other = new BrowserStore("test", "books");
  assert.equal(await other.complete(1, 2), true);
  failing = 2;
  const third = new BrowserStore("test", "books");
  await assert.rejects(third.complete(1, 2));
  assert.equal(await third.complete(1, 2), true, "a failed opening is not kept");
});
