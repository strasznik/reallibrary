// 0.56: checks src/reading.ts (shelves picker, goal bar, search hit links, chart bars).
// Run: node scripts/test-reading.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { barHeights, goalProgress, hitLink, shelfParam, shelfPlaces, statusClick } from "../src/reading.ts";

// clicking a status: picks it; clicking the picked one again takes it away; a status from progress stays
assert.deepEqual(statusClick(undefined, "want"), { status: "want" });
assert.deepEqual(statusClick({ comic_id: 1, status: "want", picked: true, shelf_ids: [] }, "want"), { status: "" });
assert.equal(statusClick({ comic_id: 1, status: "reading", picked: false, shelf_ids: [] }, "reading"), null);
assert.deepEqual(statusClick({ comic_id: 1, status: "reading", picked: false, shelf_ids: [] }, "dropped"), { status: "dropped" });

// the goal: 24 books in 2027, mid-year: about 12 expected
const mid = goalProgress(10, 24, 2027, "2027-07-02");
assert.equal(mid.expected, 12);
assert.equal(mid.ahead, -2);
assert.equal(mid.left, 14);
assert.equal(mid.done, false);
assert.ok(Math.abs(mid.fraction - 10 / 24) < 1e-9);
assert.equal(goalProgress(30, 24, 2027, "2027-12-31").fraction, 1);
assert.equal(goalProgress(30, 24, 2027, "2027-12-31").done, true);
assert.equal(goalProgress(3, null, 2027, "2027-01-05"), null);
assert.equal(goalProgress(0, 12, 2027, "2026-12-01").expected, 0); // a year that has not begun

// search hits open the reader where the text is
assert.equal(hitLink(7, "pdf", { unit: 4, label: null, snippet: [], match: "x" }), "/read/7?page=5&from=search");
assert.equal(hitLink(7, "epub", { unit: 2, label: "Rozdział 3", snippet: [], match: "Żółw" }), "/read/7?section=2&find=%C5%BB%C3%B3%C5%82w");
assert.equal(hitLink(7, "epub", { unit: 0, label: null, snippet: [], match: null }), "/read/7?section=0");

assert.deepEqual(barHeights([0, 5, 10]), [0, 50, 100]);
assert.deepEqual(barHeights([0, 0]), [0, 0]);

assert.equal(shelfParam("want", []), "want");
assert.equal(shelfParam("12", [{ id: 12, name: "Lato", count: 1 }]), "12");
assert.equal(shelfParam("13", [{ id: 12, name: "Lato", count: 1 }]), ""); // a shelf that is gone
console.log("reading.ts: all checks passed");

// a shelf with books of two libraries leads to both lists, the fuller one first; a library this user has not is left out
const mine = [{ id: 3, name: "Books" }, { id: 9, name: "Children" }, { id: 12, name: "Empty" }];
assert.deepEqual(shelfPlaces({ 3: 1, 9: 4, 40: 2 }, mine), [{ id: 9, name: "Children", count: 4 }, { id: 3, name: "Books", count: 1 }]);
assert.deepEqual(shelfPlaces({}, mine), []);
assert.deepEqual(shelfPlaces(undefined, mine), []);
