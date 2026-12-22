// checks src/progressQueue.ts (reading progress of comics and books that waits to be sent: per user, kept when the
// server is down or signed the user out, sent with its age). Run: node scripts/test-progress-queue.mjs
import assert from "node:assert/strict";

const store = new Map();
globalThis.localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
};

const queue = await import("../src/progressQueue.ts");

class Refused extends Error {
  constructor(status) {
    super(`HTTP ${status}`);
    this.status = status;
  }
}
const sent = [];
const ok = async (path, body) => void sent.push({ path, body });
const offline = async () => {
  throw new TypeError("Failed to fetch");
};
const refuse = (status) => async () => {
  throw new Refused(status);
};
/** a request answered when the test says so */
const held = () => {
  let answer;
  const post = (path, body) => new Promise((resolve, reject) => {
    answer = { ok: () => (sent.push({ path, body }), resolve()), fail: (err) => reject(err) };
  });
  return [post, { ok: () => answer.ok(), fail: (err) => answer.fail(err) }];
};
const as = (user) => () => user;

// a live save carries no time and leaves nothing behind
await queue.save(ok, 1, 7, { page: 3 });
assert.deepEqual(sent.pop(), { path: "/comics/7/progress", body: { page: 3 } });
assert.equal(queue.pending(1), 0);

// without a connection it is kept with everything it said (the percentage too: e-readers get it) and sent with its age
await queue.save(offline, 1, 7, { page: 5, location: "epubcfi(/6/12!/4/2)", percentage: 0.55 });
const readAt = Date.parse(queue.queued(1, 7).at);
assert.equal(await queue.flush(ok, as(1), () => readAt + 90_500), 1);
assert.deepEqual(sent.pop(), {
  path: "/comics/7/progress", body: { page: 5, location: "epubcfi(/6/12!/4/2)", percentage: 0.55, age: 90.5 },
});
assert.equal(queue.pending(1), 0);

// the server down, restarting or paused, signed out, a refused token: kept; any other refusal is an error at once
for (const status of [500, 502, 503, 504, 401, 403]) {
  await queue.save(refuse(status), 1, 8, { page: status });
  assert.equal(queue.queued(1, 8).page, status, `HTTP ${status}`);
  assert.equal(await queue.flush(refuse(status), as(1)), 0);
  assert.equal(queue.pending(1), 1, `still there after HTTP ${status}`);
}
await assert.rejects(queue.save(refuse(404), 1, 9, { page: 1 }), /404/);
assert.equal(queue.queued(1, 9), undefined);
assert.equal(await queue.flush(refuse(404), as(1)), 0); // gone from the library: dropped
assert.equal(queue.pending(1), 0);

// a later save that went through replaces what waited
await queue.save(offline, 1, 8, { page: 1 });
await queue.save(ok, 1, 8, { page: 2 });
assert.equal(queue.pending(1), 0);
sent.length = 0;

// two saves at once: the older one fails last and does not come back
const [slow, slowAnswer] = held();
const older = queue.save(slow, 1, 8, { page: 3 });
await queue.save(ok, 1, 8, { page: 4 });
slowAnswer.fail(new Refused(502));
await older;
assert.equal(queue.pending(1), 0);
sent.length = 0;

// pages turned while the queue is being sent stay in it: another item, and a newer place of the one being sent
await queue.save(offline, 1, 10, { page: 1 });
const [wait, answer] = held();
const flushing = queue.flush(wait, as(1));
await new Promise((r) => setTimeout(r, 5)); // another moment than the first save
await queue.save(offline, 1, 10, { page: 2 });
await queue.save(offline, 1, 11, { page: 9 });
answer.ok();
assert.equal(await flushing, 1);
assert.equal(queue.queued(1, 10).page, 2);
assert.equal(queue.queued(1, 11).page, 9);

// per user: another user of this browser neither sees nor sends it
assert.equal(queue.pending(2), 0);
assert.equal(queue.queued(2, 10), undefined);
sent.length = 0;
assert.equal(await queue.flush(ok, as(2)), 0);
assert.equal(sent.length, 0);
// signed in as someone else in the middle of sending: the rest waits for its reader
let user = 1;
assert.equal(await queue.flush(async (...a) => { await ok(...a); user = 2; }, () => user), 1);
assert.equal(queue.pending(1), 1);
// nobody known: nothing can be kept, the failure is not hidden
await assert.rejects(queue.save(offline, null, 12, { page: 1 }), TypeError);
assert.equal(queue.pending(null), 0);

// the queue of older versions was shared by all users of the browser: never sent as somebody's
store.set("rc-progress-queue", JSON.stringify({ 20: { page: 4, at: new Date().toISOString() } }));
sent.length = 0;
await queue.flush(ok, as(2));
assert.equal(sent.length, 0);
assert.equal(store.has("rc-progress-queue"), false);

// an unreadable time or queue never becomes a live save
store.set("rc-progress-queue:3", JSON.stringify({ 21: { page: 4, at: "?" } }));
assert.equal(await queue.flush(ok, as(3)), 0);
assert.equal(sent.length, 0);
store.set("rc-progress-queue:3", "null");
assert.equal(queue.pending(3), 0);

// one item the server refuses (403) stays and does not hold up the others
store.clear();
await queue.save(offline, 4, 30, { page: 1 });
await queue.save(offline, 4, 31, { page: 2 });
assert.equal(await queue.flush(async (path, body) => { if (path.includes("/30/")) throw new Refused(403); return ok(path, body); }, as(4)), 1);
assert.equal(queue.queued(4, 30).page, 1);
assert.equal(queue.queued(4, 31), undefined);

console.log("progressQueue: ok");
