// checks src/spreads.ts (the double page mode: the cover and wide pages stand alone; no page is passed over when a
// pair splits because one of its pages turns out to be wide).
// Run: node scripts/test-spreads.mjs
import assert from "node:assert/strict";
import test from "node:test";
import { pageOf, spreadsOf } from "../src/spreads.ts";

test("pairs, the cover alone, wide pages alone", () => {
  assert.deepEqual(spreadsOf(6, false, () => false), [[0], [1], [2], [3], [4], [5]]);
  assert.deepEqual(spreadsOf(6, true, () => false), [[0], [1, 2], [3, 4], [5]]);
  assert.deepEqual(spreadsOf(8, true, (n) => n === 4), [[0], [1, 2], [3], [4], [5, 6], [7]]);
  assert.deepEqual(spreadsOf(1, true, () => false), [[0]]);
  assert.deepEqual(spreadsOf(0, true, () => false), []);
});

/** reads from `start` to the other end; a page is known to be wide only once it was on the screen */
function walk(count, wides, start, delta) {
  const known = new Set();
  const seen = [];
  let page = start;
  for (let i = 0; i < 2 * count; i++) {
    let spreads;
    let at;
    for (;;) {
      spreads = spreadsOf(count, true, (n) => known.has(n));
      at = spreads.findIndex((s) => s.includes(page));
      const learnt = spreads[at].filter((n) => wides.includes(n) && !known.has(n));
      if (!learnt.length) break;
      for (const n of learnt) known.add(n);
    }
    seen.push(...spreads[at]);
    const to = spreads[at + delta];
    if (!to) break;
    page = pageOf(to, delta);
  }
  return [...new Set(seen)].sort((a, b) => a - b);
}

test("every page stands on the screen, forward and back, whichever are wide", () => {
  const all = Array.from({ length: 12 }, (_, n) => n);
  for (let mask = 0; mask < 1 << 11; mask += 3) {
    const wides = all.filter((n) => n && mask & (1 << (n - 1)));
    assert.deepEqual(walk(12, wides, 11, -1), all, `back, wide: ${wides}`);
    assert.deepEqual(walk(12, wides, 0, 1), all, `forward, wide: ${wides}`);
  }
});
