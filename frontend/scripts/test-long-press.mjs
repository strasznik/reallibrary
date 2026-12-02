// Checks src/longPress.ts (a long press on a cover starts the selection). Run: node scripts/test-long-press.mjs
import assert from "node:assert/strict";
import { begin, blocksMenu, end, fire, move, MOVE_PX, PRESS_MS } from "../src/longPress.ts";

assert.ok(PRESS_MS >= 400 && PRESS_MS <= 700);
assert.ok(MOVE_PX >= 8 && MOVE_PX <= 16);

// held still: it fires, and the click after it must be swallowed
let p = begin(100, 200);
assert.ok(blocksMenu(p)); // the browser's own menu waits while the press is ours
p = move(p, 104, 203); // a trembling finger
assert.equal(p.cancelled, false);
p = fire(p);
assert.equal(p.fired, true);
assert.equal(end(p).fired, true); // the finger goes up after it fired: still fired (the click is swallowed)

// moved further than the limit: a scroll, never a long press
p = begin(100, 200);
p = move(p, 100, 200 + MOVE_PX + 1);
assert.equal(p.cancelled, true);
assert.equal(fire(p).fired, false);
assert.ok(!blocksMenu(p));
// once cancelled, coming back does not bring the press back
assert.equal(move(p, 100, 200).cancelled, true);

// lifted before the time: nothing fires
p = end(begin(5, 5));
assert.equal(p, null);
assert.equal(fire(p), null);
assert.ok(!blocksMenu(null));

// a right or middle mouse button is no press (the browser's menu stays)
assert.equal(begin(1, 1, 2), null);
assert.equal(begin(1, 1, 1), null);

// a fired press is not moved or fired again
p = fire(begin(0, 0));
assert.equal(move(p, 50, 50), p);
assert.equal(fire(p), p);

console.log("longPress: ok");
