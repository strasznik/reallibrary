// checks src/patience.ts (how long the app waits for the server when it can go on without it).
// Run: node scripts/test-patience.mjs
import assert from "node:assert/strict";
import test from "node:test";
import { answerWithin, serverGone } from "../src/patience.ts";

const after = (ms, value) => new Promise((r) => setTimeout(() => r(value), ms));

test("an answer in time is the answer", async () => {
  const late = [];
  assert.equal(await answerWithin(after(1, "details"), (v) => late.push(v), 50), "details");
  await assert.rejects(answerWithin(Promise.reject(new Error("404")), undefined, 50), /404/);
  await after(70);
  assert.deepEqual(late, []);
});

test("a server that does not answer counts as no connection; its late answer is still heard", async () => {
  const late = [];
  await assert.rejects(answerWithin(after(40, "details"), (v) => late.push(v), 5), TypeError);
  assert.deepEqual(late, []);
  await after(60);
  assert.deepEqual(late, ["details"]);
});

test("a late failure is no news", async () => {
  const failing = after(20).then(() => Promise.reject(new TypeError("Failed to fetch")));
  await assert.rejects(answerWithin(failing, () => assert.fail("nothing came"), 5), TypeError);
  await after(30);
});

test("which failures mean that the server is not there", () => {
  const refused = (status) => Object.assign(new Error("refused"), { status });
  assert.deepEqual([new TypeError("Failed to fetch"), refused(502), refused(503), refused(504)].map(serverGone), [true, true, true, true]);
  assert.deepEqual([refused(401), refused(404), refused(500), null, undefined].map(serverGone), [false, false, false, false, false]);
});
