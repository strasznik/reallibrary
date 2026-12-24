// Checks src/restoreWatch.ts (following a database restore). Run: node scripts/test-restore-watch.mjs
import assert from "node:assert/strict";

const kept = new Map();
globalThis.window = {
  sessionStorage: {
    getItem: (k) => kept.get(k) ?? null,
    setItem: (k, v) => void kept.set(k, v),
    removeItem: (k) => void kept.delete(k),
  },
};
const { follow, followed, keep, onFollowed, outcome } = await import("../src/restoreWatch.ts");

// what the job says: waiting and running are asked again, the reason of a failure is kept
assert.equal(outcome(7, { type: "restore", status: "queued", message: null }), null);
assert.equal(outcome(7, { type: "restore", status: "running", message: "42 %" }), null);
assert.deepEqual(outcome(7, { type: "restore", status: "failed", message: "Backup verification failed" }),
  { id: 7, state: "failed", message: "Backup verification failed" });
assert.deepEqual(outcome(7, { type: "restore", status: "done", message: "Restored a.zip" }), { id: 7, state: "done" });
// the restored database has its own jobs: the id is unknown there, or another job
assert.deepEqual(outcome(7, undefined), { id: 7, state: "done" });
assert.deepEqual(outcome(7, { type: "scan", status: "failed", message: "x" }), { id: 7, state: "done" });

// kept for the page after the reload; the same object until something changes
assert.equal(followed(), null);
let told = 0;
const off = onFollowed(() => told++);
follow({ id: 7, state: "running" });
assert.equal(followed(), followed());
assert.deepEqual(JSON.parse([...kept.values()][0]), { id: 7, state: "running" });
follow(null);
assert.equal(followed(), null);
assert.equal(kept.size, 0);
off();
follow({ id: 8, state: "running" });
assert.equal(told, 2);

// "done" is for the page after the reload, this one goes on as it is until then
keep({ id: 8, state: "done" });
assert.deepEqual(followed(), { id: 8, state: "running" });
assert.equal(told, 2);
const later = await import("../src/restoreWatch.ts?reloaded");
assert.deepEqual(later.followed(), { id: 8, state: "done" });
kept.set([...kept.keys()][0], "{");
assert.equal((await import("../src/restoreWatch.ts?broken")).followed(), null);
console.log("restore watch: ok");
