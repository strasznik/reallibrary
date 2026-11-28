// Checks the size options of a book's format ("High, Medium, Low"): which chips a version
// gets (src/bookVersions.ts qualityChips) and their Polish names. Run: node scripts/test-size-labels.mjs
import assert from "node:assert/strict";
import { qualityChips, qualityName, tone } from "../src/bookVersions.ts";
import { pl } from "../src/locales/pl.ts";

const t = (text) => pl[text] ?? text;

// no label of any kind: the size label is the file's label
assert.deepEqual(qualityChips({ owner: null, auto: null, size: "high" }), [{ label: "high", by: "size" }]);
// an automatic label (retail, scan, ...): shown, with the size label next to it
assert.deepEqual(qualityChips({ owner: null, auto: "retail", size: "low" }), [{ label: "retail", by: "auto" }, { label: "low", by: "size" }]);
// the user's label wins and stands alone
assert.deepEqual(qualityChips({ owner: "medium", auto: "retail", size: "high" }), [{ label: "medium", by: "owner" }]);
// a single file, or versions of equal size: nothing from the size
assert.deepEqual(qualityChips({ owner: null, auto: null, size: null }), []);
assert.deepEqual(qualityChips({ owner: null, auto: "scan" }), [{ label: "scan", by: "auto" }]);
assert.deepEqual(qualityChips(null), []);

// the Polish names
assert.deepEqual(["high", "medium", "low"].map((l) => qualityName(l, t)), ["Wysoka", "Średnia", "Niska"]);
assert.deepEqual(["high", "medium", "low"].map(tone), ["good", "mid", "weak"]);

console.log("size labels: ok");
