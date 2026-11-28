// checks src/audioLocal.ts (audiobook positions per user, server-stamped live saves, queued saves
// sent with their age, the stored copy's state). Run: node scripts/test-audio-local.mjs
import assert from "node:assert/strict";

const store = new Map();
globalThis.localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
};

const local = await import("../src/audioLocal.ts");

const sent = [];
const ok = async (path, body) => sent.push({ path, body });
const offline = async () => {
  throw new TypeError("Failed to fetch");
};

// a live save carries no time; the server's clock stamps it
local.setPositionsUser(1);
await local.savePosition(ok, 7, 2, 30.5);
assert.deepEqual(sent.pop(), { path: "/audiobooks/7/progress", body: { track: 2, position: 30.5 } });
assert.equal(local.localPosition(7).pending, false);

// a save without a connection is queued and sent later with its age, never a clock time
await local.savePosition(offline, 7, 3, 12);
assert.equal(local.pendingPositions(), 1);
const queuedAt = Date.parse(local.localPosition(7).at);
assert.equal(await local.flushPositions(ok, () => queuedAt + 90_000), 1);
const replay = sent.pop();
assert.equal(replay.body.age, 90);
assert.equal(replay.body.at, undefined);
assert.equal(local.pendingPositions(), 0);

// positions are per user; user B never starts from A's position and never sends A's queue
await local.savePosition(offline, 9, 4, 100);
local.setPositionsUser(2);
assert.equal(local.localPosition(9), null);
assert.deepEqual(local.startPosition({ id: 9, progress: null }), { track: 0, position: 0 });
assert.equal(await local.flushPositions(ok), 0);
assert.equal(sent.length, 0);
local.setPositionsUser(1);
assert.equal(await local.flushPositions(ok), 1);
assert.equal(sent.pop().path, "/audiobooks/9/progress");

// the offline shell (no user) uses the last signed-in user of this browser
local.setPositionsUser(null);
assert.equal(local.localPosition(9).track, 4);

// a pending local position wins over the server's; a sent one gives way to the server's
local.setPositionsUser(1);
await local.savePosition(offline, 11, 5, 1);
assert.deepEqual(local.startPosition({ id: 11, progress: { track: 1, position: 2, updated_at: "2099-01-01T00:00:00Z" } }),
                 { track: 5, position: 1 });
await local.savePosition(ok, 12, 5, 1);
assert.deepEqual(local.startPosition({ id: 12, progress: { track: 6, position: 3, updated_at: "2000-01-01T00:00:00Z" } }),
                 { track: 6, position: 3 });

// the stored copy plays only while it is the server's audiobook
assert.equal(local.copyState(null, { stamp: "a" }), "none");
assert.equal(local.copyState({ detail: { stamp: "a" } }, { stamp: "a" }), "current");
assert.equal(local.copyState({ detail: { stamp: "a" } }, { stamp: "b" }), "outdated");
assert.equal(local.copyState({ detail: { stamp: "a" } }, undefined), "offline");

console.log("audioLocal: ok");
