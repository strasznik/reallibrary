// checks src/placeKeeper.ts (the one rule of every reader and player: where to start, what is saved, and what happens
// when another device moved the place). Run: node scripts/test-place-keeper.mjs
import assert from "node:assert/strict";
import test from "node:test";
import { laterStamp, newestPlace, PATIENCE_MS, PlaceKeeper, resumes } from "../src/placeKeeper.ts";

const T = (n) => `2030-05-01T12:00:${String(n).padStart(2, "0")}Z`;
const tick = (ms = 0) => new Promise((r) => setTimeout(r, ms));

/** a server that follows services/reading_places.py, and a reader at it */
function reader({ delayMs = 0, stored = null } = {}) {
  const server = { page: stored?.page ?? null, stamp: stored?.stamp ?? "", clock: 10, posts: [], down: false, hold: null };
  const kept = [];
  const asked = [];
  const finished = [];
  const save = (page) => Object.assign(server, { page, stamp: T(++server.clock) });
  const keeper = new PlaceKeeper({
    same: (a, b) => a.page === b.page,
    keep: (p, from) => kept.push([p.page, from]),
    onElsewhere: (p) => asked.push(p?.page ?? null),
    delayMs,
    send: async (p, from) => {
      server.posts.push(p.page);
      finished.push(p.completed);
      if (server.down) return null;
      const taken = !server.stamp || laterStamp(from, server.stamp) === from;
      if (taken) save(p.page);
      const answer = { place: { page: server.page }, stamp: server.stamp, elsewhere: !taken };
      if (server.hold) await server.hold;
      if (server.lose) throw new Error("no answer");
      return answer;
    },
  });
  const open = () => {
    keeper.open({ place: stored ? { page: stored.page } : null, stamp: stored?.stamp ?? "" });
    keeper.reached();
  };
  const turn = (page, when) => (keeper.touch(), keeper.at({ page }, when));
  return { server, kept, asked, finished, keeper, open, turn, phone: save };
}

test("time stamps compare to the microsecond, also without a fraction", () => {
  assert.equal(laterStamp("", T(1)), T(1));
  assert.equal(laterStamp("2030-05-01T12:00:00Z", "2030-05-01T12:00:00.5Z"), "2030-05-01T12:00:00.5Z");
  assert.equal(laterStamp("2030-05-01T12:00:00.000002Z", "2030-05-01T12:00:00.000001Z"), "2030-05-01T12:00:00.000002Z");
});

test("a reader starts from the newest place known", () => {
  const at = (place, stamp) => ({ place, stamp });
  assert.deepEqual(newestPlace([null, undefined, at(null, "")]), { place: null, stamp: "", unsent: false });
  assert.deepEqual(newestPlace([at(5, T(1)), at(20, T(9)), at(7, T(3))]), { place: 20, stamp: T(9), unsent: false });
  // read here and not sent yet: newer than the place it started from, also when this device's clock is an hour behind
  const unsent = { place: 30, at: "2030-05-01T11:00:30.000Z", from: T(9) };
  assert.deepEqual(newestPlace([at(20, T(9))], unsent), { place: 30, stamp: T(9), unsent: true });
  // another device saved since then: the times decide, as on the server
  assert.deepEqual(newestPlace([at(50, T(20))], unsent), { place: 50, stamp: T(20), unsent: false });
  assert.deepEqual(newestPlace([at(50, T(20))], { ...unsent, at: "2030-05-01T12:00:40.000Z" }),
                   { place: 30, stamp: T(20), unsent: true });
  // an entry of an older version does not say what it started from
  assert.equal(newestPlace([at(20, T(9))], { place: 30, at: "2030-05-01T11:00:00.000Z" }).place, 20);
  assert.deepEqual(newestPlace([], { place: 30, at: T(1) }), { place: 30, stamp: "", unsent: true });
});

test("a finished item starts at its beginning, unless it is being read again", () => {
  assert.equal(resumes(null, 0), false);
  assert.equal(resumes({ completed: false }, 1), true);
  assert.equal(resumes({ completed: true }, 0.4), false); // finished, or marked as read
  assert.equal(resumes({ completed: true, again: true }, 0.4), true);
  assert.equal(resumes({ completed: true, again: true }, 0.99), false); // turned back a page at the end
  assert.equal(resumes({ completed: true, from: "" }, 0.4), true); // read again here, not sent yet
});

test("a page that only stands open saves nothing", async () => {
  const r = reader({ stored: { page: 5, stamp: T(5) } });
  r.turn(9, "now"); // before anything was loaded
  r.keeper.leave();
  r.open();
  r.keeper.at({ page: 6 }); // the layout moved, not the user
  r.keeper.leave();
  await tick(5);
  assert.deepEqual(r.server.posts, []);
});

test("moving saves once the user stops, each save from the one before", async () => {
  const r = reader({ delayMs: 20, stored: { page: 5, stamp: T(5) } });
  r.open();
  for (const page of [6, 7, 8]) r.turn(page);
  assert.deepEqual(r.kept, []);
  await tick(40);
  assert.deepEqual(r.server.posts, [8]);
  assert.deepEqual(r.kept, [[8, T(5)]]);
  r.turn(9);
  r.keeper.leave(); // at once
  await tick();
  assert.deepEqual(r.server.posts, [8, 9]);
  assert.equal(r.kept[1][1], T(11)); // started from the answer to the save before
  r.keeper.leave();
  r.turn(9); // the place that is saved already
  await tick(40);
  assert.deepEqual(r.server.posts, [8, 9]);
  assert.deepEqual(r.asked, []);
});

test("the end of an item is saved although the page is the same", async () => {
  const r = reader();
  r.open();
  r.turn(3, "now");
  await tick();
  r.keeper.touch();
  r.keeper.at({ page: 3, completed: true }, "now");
  await tick();
  r.keeper.touch();
  r.keeper.at({ page: 3, completed: true }, "now");
  await tick();
  assert.deepEqual(r.server.posts, [3, 3]);
});

test("finished and turned back before it was sent: it stays finished", async () => {
  const r = reader();
  r.open();
  let answer;
  r.server.hold = new Promise((resolve) => (answer = resolve));
  r.turn(8, "now");
  r.keeper.at({ page: 9, completed: true }, "now");
  r.turn(8, "now");
  r.server.hold = null;
  answer();
  await tick(5);
  assert.deepEqual(r.finished, [undefined, true]);
});

test("another device read on: nothing is saved until the user answers", async () => {
  const r = reader({ stored: { page: 11, stamp: T(5) } });
  r.open();
  r.phone(500);
  r.turn(12, "now");
  await tick();
  assert.equal(r.server.page, 500);
  assert.deepEqual(r.asked, [500]);
  r.turn(13, "now"); // read on without an answer
  r.keeper.leave();
  await tick();
  assert.deepEqual(r.server.posts, [12]);
  r.keeper.stay(); // the page the user is at now
  await tick();
  assert.deepEqual([r.server.page, r.asked], [13, [500, null]]);
});

test("go there: the reader takes the place over and saves from it", async () => {
  const r = reader({ stored: { page: 11, stamp: T(5) } });
  r.open();
  r.phone(500);
  r.turn(12, "now");
  await tick();
  assert.deepEqual(r.keeper.goThere(), { page: 500 });
  r.keeper.at({ page: 500 }, "now"); // the jump itself is no reading
  r.keeper.leave();
  await tick();
  assert.deepEqual(r.server.posts, [12]);
  r.turn(501, "now");
  await tick();
  assert.deepEqual([r.server.page, r.asked], [501, [500, null]]);
});

test("a tab opened after a while hears of the newer place before anything is saved", async () => {
  const r = reader({ stored: { page: 11, stamp: T(5) } });
  r.keeper.heard({ place: { page: 11 }, stamp: T(5) }); // still loading
  r.open();
  r.keeper.heard({ place: { page: 11 }, stamp: T(5) });
  r.keeper.heard({ place: { page: 4 }, stamp: T(2) }); // an old answer
  assert.deepEqual(r.asked, []);
  r.phone(500);
  r.keeper.heard({ place: { page: 500 }, stamp: r.server.stamp });
  r.keeper.heard({ place: { page: 500 }, stamp: r.server.stamp });
  assert.deepEqual(r.asked, [500]);
  r.keeper.stay();
  await tick();
  assert.deepEqual(r.server.posts, []); // stay: the next save wins, there is none yet
  r.turn(12, "now");
  await tick();
  assert.equal(r.server.page, 12);
});

test("marked as read elsewhere: no question", async () => {
  const r = reader({ stored: { page: 11, stamp: T(5) } });
  r.open();
  r.keeper.heard({ place: null, stamp: T(8) });
  r.server.stamp = T(8);
  r.turn(12, "now");
  await tick();
  assert.deepEqual([r.server.page, r.asked], [12, []]);
});

test("its own save whose answer was lost is not another device", async () => {
  const r = reader({ stored: { page: 11, stamp: T(5) } });
  r.open();
  r.server.lose = true;
  r.turn(12, "now"); // taken by the server, the answer never came
  await tick();
  r.server.lose = false;
  r.turn(13, "now");
  await tick(5);
  assert.deepEqual([r.server.page, r.asked], [13, []]);
});

test("one save at a time, the newest place next", async () => {
  const r = reader();
  r.open();
  let answer;
  r.server.hold = new Promise((resolve) => (answer = resolve));
  for (const page of [1, 2, 3, 4]) r.turn(page, "now");
  await tick();
  assert.deepEqual(r.server.posts, [1]);
  assert.deepEqual(r.kept.map((k) => k[0]), [1, 2, 3, 4]); // this device keeps each at once
  r.server.hold = null;
  answer();
  await tick(5);
  assert.deepEqual(r.server.posts, [1, 4]);
  assert.deepEqual(r.kept.at(-1), [4, T(11)]); // written down again with what it now starts from
  assert.deepEqual(r.asked, []);
});

test("leaving does not wait for an answer", async () => {
  const r = reader();
  r.open();
  let answer;
  r.server.hold = new Promise((resolve) => (answer = resolve));
  r.turn(1, "now");
  r.turn(2);
  r.keeper.leave();
  assert.deepEqual(r.server.posts, [1, 2]);
  r.server.hold = null;
  answer();
  await tick(5); // the second one started from the same place as the first: sent again from the answer
  assert.deepEqual([r.server.page, r.asked], [2, []]);
});

test("a save that never gets an answer does not hold the next ones for ever", async (t) => {
  const r = reader();
  r.open();
  r.server.hold = new Promise(() => {});
  r.turn(1, "now");
  t.mock.timers.enable({ apis: ["Date"], now: Date.now() + PATIENCE_MS + 1 });
  r.turn(2, "now");
  assert.deepEqual(r.server.posts, [1, 2]);
});

test("without a connection the places wait on this device, the reader goes on", async () => {
  const r = reader({ stored: { page: 11, stamp: T(5) } });
  r.open();
  r.server.down = true;
  r.turn(12, "now");
  await tick();
  r.turn(13, "now");
  await tick();
  assert.deepEqual(r.kept, [[12, T(5)], [13, T(5)]]);
  // sent by the queue meanwhile, then the reader saves again itself
  r.server.down = false;
  r.phone(13);
  r.turn(14, "now");
  await tick(5);
  assert.deepEqual([r.server.page, r.asked], [14, []]);
});

test("a position noted for leaving is sent only then", async () => {
  const r = reader();
  r.open();
  for (const s of [1, 2, 3]) r.turn(s, "leave"); // playing
  await tick(5);
  assert.deepEqual(r.server.posts, []);
  r.turn(4, "now"); // the regular save
  r.turn(5, "leave");
  await tick(5);
  assert.deepEqual(r.server.posts, [4]);
  r.keeper.leave();
  await tick();
  assert.deepEqual(r.server.posts, [4, 5]);
});
