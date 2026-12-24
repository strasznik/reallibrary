// Checks src/jobsDock.ts (the folded jobs dock's line). Run: node scripts/test-jobs-dock.mjs
import assert from "node:assert/strict";
import { dockHead } from "../src/jobsDock.ts";

const job = (status) => ({ status });
assert.deepEqual(dockHead(0, [job("done")], false), { say: "done", n: 0, failed: 0 });
// a failed job is never "Done", not next to finished ones and not while background work is paused
assert.deepEqual(dockHead(0, [job("failed")], false), { say: "failed", n: 1, failed: 1 });
assert.deepEqual(dockHead(0, [job("done"), job("failed"), job("failed")], true), { say: "failed", n: 2, failed: 2 });
assert.deepEqual(dockHead(0, [job("done"), job("stopped")], false), { say: "stopped", n: 1, failed: 0 });
// the work that goes on stays first, with a mark for the failed one
assert.deepEqual(dockHead(3, [job("failed")], false), { say: "working", n: 3, failed: 1 });
assert.deepEqual(dockHead(0, [], true), { say: "paused", n: 0, failed: 0 });
console.log("jobs dock: ok");
