// the service worker's app page (public/sw.js): the server's when it answers in time, else the cached one
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../public/sw.js", import.meta.url), "utf8");

/** Loads the service worker with `cached` as the stored app page and `answer` as the server; `waits` are its timers. */
function worker(cached, answer) {
  const listeners = {};
  const waits = [];
  const stored = new Map(cached ? [["/", cached]] : []);
  const cache = {
    put: async (key, response) => void stored.set(typeof key === "string" ? key : key.url, response),
    match: async (key) => stored.get(key), keys: async () => [], delete: async () => true, addAll: async () => undefined,
  };
  vm.runInNewContext(source, {
    self: { addEventListener: (type, fn) => (listeners[type] = fn), location: { origin: "https://books.example" } },
    caches: { open: async () => cache, match: async (key) => stored.get(key) },
    fetch: () => answer,
    setTimeout: (fn, ms) => waits.push({ fn, ms }),
    URL, Promise, Set,
  });
  const open = () => {
    let shown;
    const kept = [];
    listeners.fetch({
      request: { url: "https://books.example/read/3", method: "GET", mode: "navigate" },
      respondWith: (p) => (shown = p),
      waitUntil: (p) => kept.push(p),
    });
    return { shown, kept };
  };
  return { open, waits, stored };
}
const page = (text, status = 200) => new Response(text, { status, headers: { "content-type": "text/html" } });
const settle = () => new Promise((resolve) => setImmediate(resolve));

test("a server that answers gives the fresh app, which is kept", async () => {
  const w = worker(page("old"), Promise.resolve(page("fresh")));
  const { shown, kept } = w.open();
  assert.equal(await (await shown).text(), "fresh");
  await settle();
  await Promise.all(kept);
  assert.equal(await w.stored.get("/").text(), "fresh");
});

test("no connection, or only the proxy: the cached app", async () => {
  const failed = Promise.reject(new TypeError("Failed to fetch"));
  for (const answer of [failed, Promise.resolve(page("Bad gateway", 502))]) {
    assert.equal(await (await worker(page("old"), answer).open().shown).text(), "old");
  }
});

test("a server that does not answer: the cached app after a moment; the late answer renews it", async () => {
  let arrive;
  const w = worker(page("old"), new Promise((resolve) => (arrive = resolve)));
  const { shown, kept } = w.open();
  await settle();
  assert.deepEqual(w.waits.map((x) => x.ms), [4000]);
  w.waits[0].fn();
  assert.equal(await (await shown).text(), "old");
  arrive(page("fresh"));
  await settle();
  await Promise.all(kept);
  assert.equal(await w.stored.get("/").text(), "fresh");
});

test("nothing cached: the server is waited for, and its answer shown whatever it is", async () => {
  assert.equal((await worker(null, Promise.resolve(page("Bad gateway", 502))).open().shown).status, 502);
  await assert.rejects(worker(null, Promise.reject(new TypeError("Failed to fetch"))).open().shown, TypeError);
});
