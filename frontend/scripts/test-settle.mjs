// checks src/settle.ts (a slider being dragged asks for the page it stops at, not for those it passes).
// Run: node scripts/test-settle.mjs
import assert from "node:assert/strict";
import test from "node:test";
import { Settle } from "../src/settle.ts";

test("only the value it stops at counts, once", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const shown = [];
  const settle = new Settle((n) => shown.push(n), 150);
  for (let n = 2; n <= 140; n += 2) {
    settle.at(n);
    t.mock.timers.tick(20);
  }
  assert.deepEqual(shown, []);
  t.mock.timers.tick(150);
  assert.deepEqual(shown, [140]);
  settle.at(7);
  t.mock.timers.tick(1000);
  assert.deepEqual(shown, [140, 7]);
});

test("dropped: nothing happens after the page was left", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const shown = [];
  const settle = new Settle((n) => shown.push(n), 150);
  settle.at(3);
  settle.drop();
  t.mock.timers.tick(1000);
  assert.deepEqual(shown, []);
});
