// Checks how often finished jobs refresh the page (src/jobRefresh.ts refreshAfterJobs). Run:
// node scripts/test-job-refresh-spacing.mjs
import assert from "node:assert/strict";
import { mock } from "node:test";
import { refreshAfterJobs } from "../src/jobRefresh.ts";

mock.timers.enable({ apis: ["setTimeout", "Date"], now: 1_000_000 });
const calls = [];
const qc = { invalidateQueries: (opts) => calls.push({ at: Date.now() - 1_000_000, hit: (root) => opts.predicate({ queryKey: [root] }) }) };

// a scan ends while a long job goes on: at once, not when the long one is over
refreshAfterJobs(qc, ["scan"], true);
mock.timers.tick(500);
assert.equal(calls.length, 1);
assert.ok(calls[0].hit("comics") && !calls[0].hit("trash"));

// a queue of short jobs, one a second: not a refresh for each, but nothing is forgotten
for (let i = 0; i < 40; i++) {
  refreshAfterJobs(qc, [i === 3 ? "trash_purge" : "scan"], true);
  mock.timers.tick(1000);
}
assert.deepEqual(calls.map((c) => c.at), [500, 15_500, 30_500]);
assert.ok(calls[1].hit("trash") && calls[1].hit("comics") && !calls[2].hit("trash"));

// the queue is empty: what was gathered goes out now, not after the rest of the 15 seconds
refreshAfterJobs(qc, ["duplicates"], true);
const before = Date.now() - 1_000_000;
refreshAfterJobs(qc, []);
mock.timers.tick(500);
assert.equal(calls.length, 4);
assert.equal(calls[3].at, before + 500);
assert.ok(calls[3].hit("duplicates") && calls[3].hit("comics"));
mock.timers.tick(60_000);
assert.equal(calls.length, 4);
console.log("job refresh spacing: ok");
