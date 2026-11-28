// 0.52: checks src/seriesNames.ts (Admin -> Libraries -> "Tidy series names").
// Run: node scripts/test-series-names.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { KEPT_WHY, MERGE_WHY, RENAME_WHY, mergeBody, mergeKey, omnibusBody, openRenames, renameBody, renameTotals, splitBody } from "../src/seriesNames.ts";

const row = (id, name, comics, extra = {}) => ({ id, name, year: 2016, comics, library_id: 1, library: "Comics", ...extra });
const plan = {
  renames: [
    { ...row(1, "Star Wardens Lords of Orbit", 25), to: "Star Wardens: Lords of Orbit", why: "dictionary" },
    { ...row(2, "Night Courier - Glass Roads", 8), to: "Night Courier: Glass Roads", why: "style" },
    { ...row(3, "Nightcourier - The Long Road Home", 1), to: "Night Courier - The Long Road Home", why: "style" },
  ],
  merges: [
    { target: row(10, "Night Courier/Star Wardens", 1), sources: [row(11, "Night Courier-Star Wardens", 1)], why: "same_run", name: "Night Courier/Star Wardens" },
    { target: row(20, "Star Wardens Epic Collection", 4), sources: [row(21, "Star Wardens Epic Collection - The Cold Orbit", 1)], why: "line", name: "Star Wardens Epic Collection", title: "The Cold Orbit" },
    { target: row(30, "Example Masterworks: Night Courier", 2), sources: [row(31, "Night Courier Masterworks", 3)], why: "masterworks", name: "Example Masterworks: Night Courier" },
    { target: row(50, "Star Wardens by Jan Example", 3), sources: [row(51, "Star Wardens by Jan Example Omnibus", 1)], why: "omnibus", name: "Star Wardens by Jan Example" },
  ],
  omnibus: [{ ...row(60, "The Witcher Omnibus", 2), to: "The Witcher" }],
  splits: [
    {
      ...row(40, "Example Masterworks", 3),
      groups: [
        { name: "Night Courier Masterworks", key: "examplemasterworksnightcourier", comic_ids: [71], joins: { id: 56, name: "Night Courier Masterworks" } },
        { name: "Example Masterworks: The Amazing Star Wardens", key: "examplemasterworksamazingstarwardens", comic_ids: [72, 73], joins: null },
      ],
    },
  ],
  kept: [{ key: "webofstarwardens", names: ["W.E.B. of Star Wardens", "Web of Star Wardens"], reason: "other_title" }],
};

// one row, then "Rename all" for what is left
assert.deepEqual(renameBody([plan.renames[1]]), { items: [{ series_id: 2, name: "Night Courier: Glass Roads" }] });
const left = openRenames(plan, new Set([2]));
assert.deepEqual(left.map((r) => r.id), [1, 3]);
assert.deepEqual(renameBody(left), {
  items: [
    { series_id: 1, name: "Star Wardens: Lords of Orbit" },
    { series_id: 3, name: "Night Courier - The Long Road Home" },
  ],
});
assert.deepEqual(renameTotals(left), { series: 2, comics: 26 });
assert.deepEqual(openRenames(plan, new Set([1, 2, 3])), []);

// a merge is always the user's merge of one proposal
assert.deepEqual(mergeBody(plan.merges[0]), { target_id: 10, source_ids: [11], kind: "merge" });
assert.equal(mergeKey(plan.merges[1]), "20:21");

// every reason the server sends has a label
for (const r of plan.renames) assert.ok(RENAME_WHY[r.why]);
for (const why of ["owner", "dictionary", "comicvine", "style", "common"]) assert.ok(RENAME_WHY[why]);
for (const m of plan.merges) assert.ok(MERGE_WHY[m.why]);
for (const k of plan.kept) assert.ok(KEPT_WHY[k.reason]);
assert.ok(KEPT_WHY.owner_names);
assert.ok(KEPT_WHY.line_pinned);

// 0.56: a split sends the groups the user saw
assert.deepEqual(splitBody(plan.splits[0]), { series_id: 40, groups: [[71], [72, 73]] });

// 0.67: "X Omnibus" -> "X": one row at a time, with the name the list showed; a merge into "X" is a plain merge
assert.deepEqual(omnibusBody(plan.omnibus[0]), { series_id: 60, name: "The Witcher" });
assert.deepEqual(mergeBody(plan.merges[3]), { target_id: 50, source_ids: [51], kind: "merge" });
assert.ok(MERGE_WHY.omnibus);

console.log("series names: ok");
