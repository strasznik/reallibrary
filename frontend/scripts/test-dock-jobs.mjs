// Checks src/dockJobs.ts (what an answer of the jobs dock's poll means). Run: node scripts/test-dock-jobs.mjs
import assert from "node:assert/strict";
import { activeCount, askAgain, NONE_YET, settled, started, step } from "../src/dockJobs.ts";

const job = (id, type = "scan", status = "done") => ({ id, type, status });
const answer = (values) => ({ now: 1, running: [], waiting: [], waiting_count: 0, ended: [], finished: [], ...values });

// a long job goes on, a scan beside it ends: the page is refreshed for the scan at once, and its end is shown
{
  const long = job(1, "fulltext_index", "running");
  let s = step(NONE_YET, answer({ running: [long, job(2, "scan", "running")] }));
  assert.deepEqual([s.show, s.refresh], [[], null]);
  const ended = answer({ running: [long], ended: [[2, "scan"]], finished: [job(2)] });
  s = step(s.followed, ended);
  assert.deepEqual(s.show.map((j) => j.id), [2]);
  assert.deepEqual(s.refresh, ["scan"]);
  // the next answer names it once more: nothing twice
  s = step(s.followed, ended);
  assert.deepEqual([s.show, s.refresh], [[], null]);
  // the last one ends
  s = step(s.followed, answer({ ended: [[1, "fulltext_index"], [2, "scan"]], finished: [job(1, "fulltext_index"), job(2)] }));
  assert.deepEqual(s.show.map((j) => j.id), [1]);
  assert.deepEqual(s.refresh, ["fulltext_index"]);
  assert.equal(s.followed.busy, false);
}

// a long queue: only its next jobs are named, one that was not named is shown and refreshed for when it ends
{
  let s = step(NONE_YET, answer({ running: [job(1, "ai", "running")], waiting: [job(2, "ai", "queued")], waiting_count: 400 }));
  assert.equal(activeCount(answer({ running: [job(1)], waiting_count: 400 })), 401);
  s = step(s.followed, answer({ running: [job(9)], waiting_count: 392, ended: [[7, "ai"], [1, "ai"], [2, "tags"]], finished: [job(7)] }));
  assert.deepEqual(s.show.map((j) => j.id), [7]);
  assert.deepEqual(s.refresh.sort(), ["ai", "tags"]);
}

// nothing was going on: a quick job of the app itself does not open the dock, but the page is refreshed for it
{
  const idle = step(NONE_YET, answer({})).followed;
  const quick = answer({ ended: [[5, "scan_paths"]], finished: [job(5, "scan_paths")] });
  assert.deepEqual(step(idle, quick), { followed: { seen: new Set(), handled: new Set([5]), busy: false }, show: [], refresh: ["scan_paths"] });
  // started here: shown; and once its end was dealt with, not again
  assert.deepEqual(step(started(idle, 5), quick).show.map((j) => j.id), [5]);
  assert.deepEqual(step(settled(started(idle, 5), 5), quick).refresh, null);
}

// the queue is empty and nothing new ended: what was gathered meanwhile goes out now
assert.deepEqual(step({ ...NONE_YET, busy: true }, answer({})).refresh, []);
assert.equal(activeCount(undefined), 0);

// a page's own numbers: asked for often only while a job that changes them runs
{
  const types = ["fill_creators", "apply_proposals"];
  assert.equal(askAgain(answer({ running: [job(1, "scan"), job(2, "fill_creators")] }), types, 10_000), 10_000);
  assert.equal(askAgain(answer({ running: [job(1, "scan")], waiting: [job(2, "fill_creators")], waiting_count: 1 }), types, 10_000), 60_000);
  assert.equal(askAgain(undefined, types, 10_000), 60_000);
}
console.log("dock jobs: ok");
