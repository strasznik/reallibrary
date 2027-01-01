// checks src/duplicatePicks.ts. Run: node scripts/test-duplicate-picks.mjs
import "./ts-imports.mjs";
import assert from "node:assert/strict";
const { bestTicked, otherLength, smallerFiles, smallerPicks } = await import("../src/duplicatePicks.ts");

const m = (id, file_size, page_count = 24, more = {}) => ({ id, file_size, page_count, est_pages: null, file_ext: ".cbz", protected: null, ...more });
const g = (id, reason, members, best_id = members[0].id) => ({ id, reason, best_id, members });

// the largest stays, also when three copies wait and in any order
assert.deepEqual(smallerFiles(g(1, "same_issue", [m(1, 10), m(2, 50), m(3, 20)], 2)), { ids: [1, 3], left: [] });
// the best copy is a smaller file: it is never ticked, the user compares the two
assert.deepEqual(smallerFiles(g(1, "same_issue", [m(1, 10), m(2, 50), m(3, 20)], 3)), { ids: [1], left: [3] });
// equal files: the best copy stays, wherever it stands
assert.deepEqual(smallerFiles(g(1, "identical", [m(1, 10), m(2, 10)], 2)).ids, [1]);
assert.deepEqual(smallerFiles(g(1, "identical", [m(1, 10), m(2, 10)], 1)).ids, [2]);
// two series: every copy but the best is marked there, the smaller one is ticked all the same
const shown = { protected: "Filed under another series: compare the two first" };
assert.deepEqual(smallerFiles(g(1, "other_series", [m(1, 50), m(2, 10, 24, shown)])).ids, [2]);
assert.deepEqual(smallerFiles(g(1, "other_series", [m(1, 10), m(2, 50, 24, shown)])), { ids: [], left: [1] });
// but not one the server refuses there as well: it is not counted either
const foreign = { ...shown, refused: "Another language" };
const series = g(1, "other_series", [m(1, 50), m(2, 10, 24, foreign), m(3, 20, 24, shown)]);
assert.deepEqual(smallerFiles(series), { ids: [3], left: [] });
assert.equal(smallerPicks([series, g(2, "other_series", [m(4, 50), m(5, 10, 24, foreign)])], {}).files, 1);
assert.deepEqual(smallerFiles(g(1, "other_series", [m(1, 10), m(2, 50, 24, foreign)])), { ids: [], left: [] });
// a protected file is never ticked, and the smaller file next to it does not go for it either
assert.deepEqual(smallerFiles(g(1, "same_issue", [m(1, 10), m(2, 50, 24, { protected: "Another language" })])).ids, []);
assert.deepEqual(smallerFiles(g(1, "book_edition", [m(1, 50), m(2, 10, 300, { protected: "Another edition" })])).ids, []);
// a few pages more or less are the same comic; a clearly other length is left to the user
assert.equal(otherLength(m(1, 1, 22), m(2, 1, 26)), false);
assert.equal(otherLength(m(1, 1, 22), m(2, 1, 27)), true);
assert.equal(otherLength(m(1, 1, 400), m(2, 1, 420)), false);
assert.deepEqual(smallerFiles(g(1, "same_issue", [m(1, 50, 1000), m(2, 10, 1140)])), { ids: [], left: [2] });
// chapters of an e-book are no pages
assert.equal(otherLength(m(1, 1, 5, { file_ext: ".epub" }), m(2, 1, 40, { file_ext: ".epub" })), false);

// over the page: a group ticked by hand stays, an emptied one counts as not decided
const groups = [g(1, "same_issue", [m(1, 50), m(2, 10)]), g(2, "other_series", [m(3, 10), m(4, 50)], 4), g(3, "same_issue", [m(5, 9, 100), m(6, 8, 200)])];
const all = smallerPicks(groups, { 1: new Set([1]), 2: new Set() });
assert.deepEqual([Object.keys(all.picks), [...all.picks[2]], all.files, all.left], [["2"], [3], 1, 1]);
// the best copy is ticked: said, unless every copy goes (that has its own question)
assert.equal(bestTicked(groups, { 1: new Set([1]), 2: new Set([3]) }), 1);
assert.equal(bestTicked(groups, { 1: new Set([1, 2]) }), 0);
console.log("duplicate picks: ok");
