// checks src/audioLocal.ts (audiobook positions per user, server-stamped live saves, queued saves
// sent with their age, the stored copy's state). Run: node scripts/test-audio-local.mjs
import assert from "node:assert/strict";

const store = new Map();
globalThis.localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
};

await import("./ts-imports.mjs");
const local = await import("../src/audioLocal.ts");

// a server that stamps what it takes: the stamps count up
const sent = [];
let clock = 0;
const stamp = (n) => `2030-05-01T12:00:${String(n).padStart(2, "0")}Z`;
const answer = (body) => ({ track: body.track, position: body.position, completed: !!body.completed, updated_at: stamp(++clock) });
const ok = async (path, body) => (sent.push({ path, body }), answer(body));
const offline = async () => {
  throw new TypeError("Failed to fetch");
};
const save = (post, id, place, from = "") => (local.keepPosition(id, place, from), local.sendPosition(post, id, place, from));
const server = (track, position, updated_at, more = {}) => ({ track, position, completed: false, updated_at, ...more });

// a live save carries no time (the server's clock stamps it) and says which place it started from
local.setPositionsUser(1);
await save(ok, 7, { track: 2, position: 30.5 }, "s0");
assert.deepEqual(sent.pop(), { path: "/audiobooks/7/progress", body: { track: 2, position: 30.5, based_on: "s0" } });
assert.equal(local.pendingPositions(), 0);
assert.equal(local.localPosition(7).stamp, stamp(1));

// a save without a connection is queued and sent later with its age, never a clock time
assert.equal(await save(offline, 7, { track: 3, position: 12 }, stamp(1)), null);
assert.equal(local.pendingPositions(), 1);
const queuedAt = Date.parse(local.localPosition(7).at);
assert.equal(await local.flushPositions(ok, () => queuedAt + 90_000), 1);
const replay = sent.pop();
assert.equal(replay.body.age, 90);
assert.equal(replay.body.at, undefined);
assert.equal(replay.body.based_on, undefined);
assert.equal(local.pendingPositions(), 0);

// a refusal that passes keeps it; a final one does not, and is told
const refuse = (status) => async () => {
  throw Object.assign(new Error("refused"), { status });
};
assert.equal(await save(refuse(503), 8, { track: 0, position: 5 }), null);
assert.equal(local.pendingPositions(), 1);
await assert.rejects(save(refuse(404), 8, { track: 0, position: 6 }), /refused/);
assert.equal(local.pendingPositions(), 0);

// positions are per user; user B never starts from A's position and never sends A's queue
await save(offline, 9, { track: 4, position: 100 });
local.setPositionsUser(2);
assert.equal(local.localPosition(9), null);
assert.deepEqual(local.startPosition({ id: 9, progress: null }), { place: null, stamp: "", start: { track: 0, position: 0 } });
assert.equal(await local.flushPositions(ok), 0);
assert.equal(sent.length, 0);
local.setPositionsUser(1);
assert.equal(await local.flushPositions(ok), 1);
assert.equal(sent.pop().path, "/audiobooks/9/progress");

// the offline shell (no user) uses the last signed-in user of this browser
local.setPositionsUser(null);
assert.equal(local.localPosition(9).track, 4);

// where to start: the newest place known
local.setPositionsUser(1);
const start = (id, progress, more = {}) => local.startPosition({ id, progress, ...more });
await save(offline, 11, { track: 5, position: 1 }, stamp(9)); // waits here, listened to from the place the server had
assert.deepEqual(start(11, server(1, 2, stamp(9))), { place: { track: 5, position: 1 }, stamp: stamp(9), start: { track: 5, position: 1 } });
assert.deepEqual(start(11, server(1, 2, "2099-01-01T00:00:00Z")).start, { track: 1, position: 2 }); // another device since
await save(ok, 12, { track: 5, position: 1 }); // sent: newer than the details stored with the copy, older than a later one
assert.deepEqual(start(12, server(6, 3, "2000-01-01T00:00:00Z")).start, { track: 5, position: 1 });
assert.deepEqual(start(12, server(6, 3, "2099-01-01T00:00:00Z")).start, { track: 6, position: 3 });
local.rememberPosition(12, server(7, 8, stamp(50))); // told by the server while it answered: known without it too
local.rememberPosition(12, server(1, 1, stamp(20)));
assert.deepEqual(start(12, server(6, 3, "2000-01-01T00:00:00Z")).start, { track: 7, position: 8 });

// a finished audiobook starts at its beginning, unless it is being listened to again
const book = { duration_s: 100, tracks: [{ start: 0 }, { start: 50 }] };
const done = (position, more) => start(20, server(1, position, stamp(1), { completed: true, ...more }), book).start;
assert.deepEqual(done(50), { track: 0, position: 0 });
assert.deepEqual(done(10, { again: true }), { track: 1, position: 10 });
assert.deepEqual(done(50, { again: true }), { track: 0, position: 0 });
assert.deepEqual(local.knownPosition(server(0, 0, "s", { completed: true })), { place: null, stamp: "s" }); // only ticked

// the stored copy plays only while it is the server's audiobook
assert.equal(local.copyState(null, { stamp: "a" }), "none");
assert.equal(local.copyState({ detail: { stamp: "a" } }, { stamp: "a" }), "current");
assert.equal(local.copyState({ detail: { stamp: "a" } }, { stamp: "b" }), "outdated");
assert.equal(local.copyState({ detail: { stamp: "a" } }, undefined), "offline");

console.log("audioLocal: ok");
