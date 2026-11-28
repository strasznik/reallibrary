// 0.51: checks src/backgroundPause.ts (the jobs dock's "Background work paused, N min left").
// Run: node scripts/test-background-pause.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { canExtend, minutesLeft } from "../src/backgroundPause.ts";

const status = (until, serverNow) => ({
  paused: true, until, seconds_left: 0, server_now: serverNow, default_minutes: 60, max_minutes: 1440,
});
const t0 = Date.parse("2026-11-04T12:00:00Z");
// the browser's clock is right
assert.equal(minutesLeft(status("2026-11-04T13:00:00Z", "2026-11-04T12:00:00Z"), t0, t0), 60);
assert.equal(minutesLeft(status("2026-11-04T13:00:00Z", "2026-11-04T12:00:00Z"), t0, t0 + 30 * 60000 + 1), 30);
assert.equal(minutesLeft(status("2026-11-04T13:00:00Z", "2026-11-04T12:00:00Z"), t0, t0 + 59 * 60000 + 30000), 1);
assert.equal(minutesLeft(status("2026-11-04T13:00:00Z", "2026-11-04T12:00:00Z"), t0, t0 + 61 * 60000), 0);
// the browser's clock is 2 h behind the server: the server's clock counts
const behind = t0 - 2 * 3600000;
assert.equal(minutesLeft(status("2026-11-04T13:00:00Z", "2026-11-04T12:00:00Z"), behind, behind + 10 * 60000), 50);
// not paused / unknown
assert.equal(minutesLeft(undefined, t0, t0), 0);
assert.equal(minutesLeft({ ...status(null, "2026-11-04T12:00:00Z"), paused: false }, t0, t0), 0);
// "+1 h" while the total stays within the server's cap
assert.equal(canExtend(status("x", "y"), 60, 60), true);
assert.equal(canExtend(status("x", "y"), 60, 1400), false);
assert.equal(canExtend(undefined, 60, 0), false);
console.log("background pause: ok");
