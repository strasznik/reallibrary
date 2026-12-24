// checks src/settingsSave.ts. Run: node --test scripts/test-settings-save.mjs
import assert from "node:assert/strict";
import { test } from "node:test";
import { saveEdit, withStamps } from "../src/settingsSave.ts";

class Conflict extends Error {}

/** a server with one list, and a tab that shows what it loaded first */
function world(list) {
  const server = { list, limit: 5, version: 1, puts: [] };
  const state = () => ({ list: server.list, limit: server.limit, stamps: { list: `v${server.version}` } });
  const put = async (body) => {
    server.puts.push(body);
    if ("list" in body && body.stamps && body.stamps.list !== `v${server.version}`) throw new Conflict("changed");
    if ("list" in body) {
      server.list = body.list;
      server.version++;
    }
    if ("limit" in body) server.limit = body.limit;
    return state();
  };
  const tab = () => {
    const loaded = state();
    return { shown: loaded, latest: () => loaded, load: async () => state(), put, changedElsewhere: (e) => e instanceof Conflict };
  };
  return { server, tab };
}

test("only the stamps of what is saved go with a patch", () => {
  const from = { stamps: { list: "a", other: "b" } };
  assert.deepEqual(withStamps({ list: [] }, from), { list: [], stamps: { list: "a" } });
  assert.deepEqual(withStamps({ limit: 3 }, from), { limit: 3 });
  assert.deepEqual(withStamps({ list: [] }, undefined), { list: [] });
  // a form that was opened before the page read the settings again
  assert.deepEqual(withStamps({ list: [], stamps: { list: "older" } }, from), { list: [], stamps: { list: "older" } });
});

test("a whole list typed over an older one is refused and the newer entry stays", async () => {
  const { server, tab } = world(["one"]);
  const old = tab();
  await saveEdit((now) => ({ list: [...now.list, "two"] }), tab());
  await assert.rejects(saveEdit({ list: ["one changed"] }, old), Conflict);
  assert.deepEqual(server.list, ["one", "two"]);
  // a setting that is no list is saved from the same old tab
  assert.equal((await saveEdit({ limit: 7 }, old)).limit, 7);
});

test("a change to one entry is made on the current list, whatever the tab had loaded", async () => {
  const { server, tab } = world(["one", "two"]);
  const old = tab();
  await saveEdit((now) => ({ list: [...now.list, "three"] }), tab());
  const saved = await saveEdit((now) => ({ list: now.list.filter((x) => x !== "one") }), old);
  assert.deepEqual(saved.list, ["two", "three"]);
  assert.deepEqual(server.puts.length, 3); // the first try of the old tab was refused
});

test("any other failure is not tried again", async () => {
  const { server, tab } = world(["one"]);
  const store = { ...tab(), put: async (body) => (server.puts.push(body), Promise.reject(new Error("400"))) };
  await assert.rejects(saveEdit(() => ({ list: [] }), store), /400/);
  assert.equal(server.puts.length, 1);
});
