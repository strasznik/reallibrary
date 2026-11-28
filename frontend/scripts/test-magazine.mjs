// checks src/magazine.ts (magazine proposals on the Dump page).
// Run: node scripts/test-magazine.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import * as magazine from "../src/magazine.ts";
import { booksLibraryId, coverDate, sortIssues } from "../src/magazine.ts";

// 0.79: no confirm on accept any more, so no helper picks the hinted files out of an accept
assert.equal("hintedIds" in magazine, false);

assert.equal(booksLibraryId([{ id: 9, kind: "magazine" }, { id: 3, kind: "book", enabled: false }, { id: 5, kind: "book" }]), 5);
assert.equal(booksLibraryId([{ id: 1, kind: "comic" }]), null);
assert.equal(booksLibraryId([{ id: 7, kind: "book", is_dump: true }]), null);

assert.equal(coverDate(2024, 5), "05/2024");
assert.equal(coverDate(2024, null), "2024");
assert.equal(coverDate(null, 5), "");

// the series page: by number ("10" after "9"), then by cover date; undated and unnumbered last
const issues = [
  { id: 1, number: "250", year: 2024, month: 6 },
  { id: 2, number: "9", year: 2002, month: 1 },
  { id: 3, number: null, year: 2024, month: 5 },
  { id: 4, number: "10", year: 2002, month: 2 },
  { id: 5, number: null, year: 2023, month: null },
];
assert.deepEqual(sortIssues(issues).map((i) => i.id), [2, 4, 1, 5, 3]);
// 0.90: dated weeklies ("2024-11-16") by their day, never as issue 2024; a double issue "7-8" at 7
assert.deepEqual(
  sortIssues([
    { id: 1, number: "2024-11-23", year: 2024, month: 11 },
    { id: 2, number: "2024-11-16", year: 2024, month: 11 },
    { id: 3, number: "2024-10-30", year: 2024, month: 10 },
  ]).map((i) => i.id),
  [3, 2, 1],
);
assert.deepEqual(
  sortIssues([
    { id: 1, number: "9", year: 2024, month: 9 },
    { id: 2, number: "7-8", year: 2024, month: 7 },
    { id: 3, number: "6", year: 2024, month: 6 },
  ]).map((i) => i.id),
  [3, 2, 1],
);

// 0.77: the series page groups issues by year (oldest first, unknown last, order kept); coverage folded for magazines
{
  const { byYear, coverageOpenByDefault } = await import("../src/magazine.ts");
  const g = byYear([{ id: 1, year: 2023 }, { id: 2, year: null }, { id: 3, year: 2024 }, { id: 4, year: 2023 }]);
  assert.deepEqual(g.map((x) => [x.year, x.items.map((i) => i.id)]), [[2023, [1, 4]], [2024, [3]], [null, [2]]]);
  assert.deepEqual(byYear([]), []);
  assert.equal(coverageOpenByDefault("magazine"), false);
  assert.equal(coverageOpenByDefault("comic"), true);
}
{
  const { missingInGroup } = await import("../src/magazine.ts");
  const groups = [["236"], ["248", "249", "251"]]; // 2023, 2024
  assert.equal(missingInGroup(groups, 237, 0), true);
  assert.equal(missingInGroup(groups, 237, 1), false);
  assert.equal(missingInGroup(groups, 250, 1), true);
  assert.equal(missingInGroup(groups, 250, 0), false);
  assert.equal(missingInGroup(groups, 5, 0), true); // before every owned issue: the first group
  assert.equal(missingInGroup([[null], ["3"]], 4, 1), true);
}
console.log("magazine: ok");
