// checks src/bookLocations.ts (the kept layouts of books) and that reading progress not sent yet finds room in a full
// browser storage (src/progressQueue.ts). Run: node scripts/test-book-locations.mjs
import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

const QUOTA = 2_000_000;
let store = new Map();
let broken = false;
const size = () => [...store].reduce((sum, [k, v]) => sum + k.length + v.length, 0);
globalThis.localStorage = {
  get length() {
    return store.size;
  },
  key: (i) => [...store.keys()][i] ?? null,
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => {
    if (broken || size() - (store.get(k)?.length ?? -k.length) + v.length > QUOTA) throw new DOMException("full", "QuotaExceededError");
    store.set(k, String(v));
  },
  removeItem: (k) => store.delete(k),
};
beforeEach(() => {
  store = new Map();
  broken = false;
});

await import("./ts-imports.mjs");
const queue = await import("../src/progressQueue.ts");
const layouts = () => [...store.keys()].filter((k) => k.startsWith("rc-book-locs-"));

test("a place read without a connection is kept in a storage full of layouts", async () => {
  // what versions before this one left: one layout per book ever opened, nothing that says when
  for (let id = 1; size() < QUOTA - 120_000; id++) store.set(`rc-book-locs-${id}-999`, "x".repeat(100_000));
  store.set("rc-lang", "x".repeat(QUOTA - size() - 30));
  queue.keep(7, 12, { page: 3 }, "");
  assert.equal(queue.queued(7, 12)?.page, 3);
  assert.equal(layouts().length, 0);
  assert.ok(store.has("rc-lang")); // nothing else went
});

test("the layouts of the books read last stay", async () => {
  const { KEPT_BOOKS, loadLocations, saveLocations } = await import("../src/bookLocations.ts");
  store.set("rc-book-locs-900-1", "older version");
  for (let id = 1; id <= KEPT_BOOKS; id++) saveLocations(id, 5, `[${id}]`);
  assert.equal(loadLocations(900, 1), null); // the one nobody knows the time of went first
  assert.equal(loadLocations(1, 5), "[1]"); // read again: now the last one used
  saveLocations(50, 5, "[50]");
  assert.equal(loadLocations(1, 5), "[1]");
  assert.equal(loadLocations(2, 5), null);
  assert.equal(layouts().length, KEPT_BOOKS);
});

test("all layouts together have a limit, and a replaced file leaves none behind", async () => {
  const { ALL_LIMIT, ONE_LIMIT, loadLocations, saveLocations } = await import("../src/bookLocations.ts");
  for (let id = 1; id <= 8; id++) saveLocations(id, 5, "x".repeat(400_000));
  assert.ok(size() <= ALL_LIMIT + 1000);
  assert.ok(loadLocations(8, 5) && loadLocations(7, 5) && !loadLocations(1, 5));
  saveLocations(8, 6, "[new]");
  assert.equal(loadLocations(8, 5), null);
  saveLocations(9, 5, "x".repeat(ONE_LIMIT + 1));
  assert.equal(loadLocations(9, 5), null);
});

test("a browser without storage changes nothing", async () => {
  const { loadLocations, putFirst, saveLocations } = await import("../src/bookLocations.ts");
  broken = true;
  saveLocations(1, 5, "[1]");
  assert.equal(loadLocations(1, 5), null);
  queue.keep(7, 12, { page: 3 }, "");
  assert.equal(queue.queued(7, 12), undefined);
  assert.throws(() => putFirst("a", "b"));
});
