// checks src/bookLayout.ts (elements a chapter's CSS puts outside the pages of the e-book reader).
// Run: node scripts/test-book-layout.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { KEPT_HIDDEN, offPageBoxes } from "../src/bookLayout.ts";

const text = (left, right) => ({ left, right, positioned: false });
const abs = (left, right) => ({ left, right, positioned: true });

// a heading hidden with "position: absolute; left: -999em" (the imprint of many e-books): off the pages
assert.deepEqual(offPageBoxes([text(132, 1276), abs(-23976, -23893), text(132, 1276)]), [1]);
// the same far to the right, past the end of the text
assert.deepEqual(offPageBoxes([text(0, 2800), abs(30000, 30080)]), [1]);
// a positioned element on the pages stays (a drop cap, a caption over a picture, a page-number marker)
assert.deepEqual(offPageBoxes([text(0, 2800), abs(10, 60), abs(1500, 1600), abs(2700, 2900)]), []);
// a chapter of several columns: an element at the start of the third column stays
assert.deepEqual(offPageBoxes([text(0, 4200), abs(2816, 2900)]), []);
// touching the first column's left edge from outside counts as outside; overlapping it does not
assert.deepEqual(offPageBoxes([text(0, 1000), abs(-50, 0), abs(-50, 5)]), [1]);
// text that itself starts left of 0 (a negative margin) widens what counts as the pages
assert.deepEqual(offPageBoxes([text(-40, 1000), abs(-30, -10)]), []);
// in-flow elements are never moved, however far they reach; no flowing text: nothing is moved
assert.deepEqual(offPageBoxes([text(-5000, -4000), text(0, 1000)]), []);
assert.deepEqual(offPageBoxes([abs(-23976, -23893)]), []);
assert.deepEqual(offPageBoxes([]), []);
// zero-size flowing boxes do not define the pages
assert.deepEqual(offPageBoxes([text(5000, 5000), text(0, 800), abs(900, 950)]), [2]);

// the kept element takes no room and stays readable by screen readers (never display: none)
assert.equal(KEPT_HIDDEN.position, "absolute");
assert.equal(KEPT_HIDDEN.left, "auto"); // its own place in the text, never a new edge of the pages
assert.equal(KEPT_HIDDEN.width, "1px");
assert.ok(!("display" in KEPT_HIDDEN));
console.log("book layout: ok");
