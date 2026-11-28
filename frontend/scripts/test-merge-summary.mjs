// 0.46: checks src/mergeSummary.ts (the two-step Merge series dialog) and src/plural.ts.
// Run: node scripts/test-merge-summary.mjs (Node 24 runs the TypeScript modules directly: types are stripped.)
import assert from "node:assert/strict";
import { defaultSources, defaultTarget, mergeSentence, mostComics, selectionPreset } from "../src/mergeSummary.ts";
import { pickForm } from "../src/plural.ts";

const fill = (text, params) => text.replace(/\{(\w+)\}/g, (m, k) => (params?.[k] != null ? String(params[k]) : m));
const PL = {
  "Joining “{target}”: {sources}": "Do „{target}” dołączą: {sources}",
  "1 comic": "1 komiks",
  "{n} comics in all": "{n} komiksy|{n} komiksów",
  "Nothing joins “{target}” yet: tick at least one series.": "Do „{target}” nic jeszcze nie dołącza: zaznacz co najmniej jedną serię.",
};
const tr = (dict) => (text, params) => fill(dict[text] ?? text, params);
const tnOf = (t) => (n, one, other) => (n === 1 ? t(one, { n }) : pickForm(t(other, { n }), n));
const en = tr({});
const pl = tr(PL);

// a typical case: "Invincible Iron Man (2023)" #31 (this series) into "Invincible Iron Man by Gerry Duggan" #27
const self = { id: 31, name: "Invincible Iron Man", year: 2023, comics: 3, same_name: true };
const run2 = { id: 45, name: "Invincible Iron Man", year: 2015, comics: 5, same_name: true };
const duggan = { id: 27, name: "Invincible Iron Man by Gerry Duggan", year: 2023, comics: 4, same_name: false };
assert.equal(defaultTarget([self, run2, duggan]), 45); // the run of this name with the most comics, never a search hit
assert.equal(defaultTarget([self]), 31);
assert.equal(defaultTarget([duggan]), null);
assert.equal(defaultTarget([self, { ...run2, comics: 3 }]), 31); // a tie: the first listed
assert.deepEqual(defaultSources([self, run2], 31, 45), [31]); // this series joins
assert.deepEqual(defaultSources([self, run2], 31, 31), [45]); // this series stays: the other runs join

assert.equal(mergeSentence(duggan, [self], pl, tnOf(pl)),
  "Do „Invincible Iron Man by Gerry Duggan (2023) · #27” dołączą: Invincible Iron Man (2023, #31) — 3 komiksy");
assert.equal(mergeSentence(duggan, [self, run2, { id: 12, name: "Iron Man", year: null, comics: 0, same_name: false }], pl, tnOf(pl)),
  "Do „Invincible Iron Man by Gerry Duggan (2023) · #27” dołączą: Invincible Iron Man (2023, #31), Invincible Iron Man (2015, #45), Iron Man (#12) — 8 komiksów");
assert.equal(mergeSentence(duggan, [{ ...self, comics: 1 }], pl, tnOf(pl)).endsWith("— 1 komiks"), true);
assert.equal(mergeSentence(duggan, [self], en, tnOf(en)),
  "Joining “Invincible Iron Man by Gerry Duggan (2023) · #27”: Invincible Iron Man (2023, #31) — 3 comics in all");
assert.equal(mergeSentence(duggan, [], pl, tnOf(pl)),
  "Do „Invincible Iron Man by Gerry Duggan (2023) · #27” nic jeszcze nie dołącza: zaznacz co najmniej jedną serię.");

// Polish forms: 2-4 (not 12-14) "komiksy", the rest "komiksów"; English has one text
for (const [n, want] of [[2, "few"], [4, "few"], [5, "many"], [11, "many"], [12, "many"], [14, "many"], [22, "few"], [25, "many"], [104, "few"], [112, "many"]])
  assert.equal(pickForm("few|many", n), want, `n=${n}`);
assert.equal(pickForm("{n} comics in all", 5), "{n} comics in all");

// 0.49: "Merge (N)" on a library's series grid: the selected series with the most comics stays, the rest join
const sel = (id, comics, library_id = 1) => ({ id, comics, library_id });
assert.deepEqual(selectionPreset([sel(5, 2), sel(9, 7), sel(3, 4)]), { targetId: 9, sourceIds: [5, 3] });
assert.deepEqual(selectionPreset([sel(5, 4), sel(9, 4)]), { targetId: 5, sourceIds: [9] }); // a tie: the first in the grid
assert.deepEqual(selectionPreset([sel(5, 0), sel(9, 0), sel(2, 0)]), { targetId: 5, sourceIds: [9, 2] });
assert.equal(selectionPreset([sel(5, 4)]), null); // one series: nothing to merge
assert.equal(selectionPreset([]), null);
assert.equal(selectionPreset([sel(5, 4, 1), sel(9, 7, 2)]), null); // different libraries are never merged
assert.equal(mostComics([]), null);
assert.equal(mostComics([sel(1, 1), sel(2, 3), sel(4, 3)]), 2);
console.log("merge summary: ok");
