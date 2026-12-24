// checks src/magazine.ts (magazine proposals on the Dump page).
// Run: node scripts/test-magazine.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import * as magazine from "../src/magazine.ts";
import { coverDate, firstLibraryId, magazineMaybe } from "../src/magazine.ts";

// 0.79: no confirm on accept any more, so no helper picks the hinted files out of an accept
assert.equal("hintedIds" in magazine, false);

const libraries = [{ id: 9, kind: "magazine" }, { id: 3, kind: "book", enabled: false }, { id: 5, kind: "book" }];
assert.equal(firstLibraryId(libraries, "book"), 5);
assert.equal(firstLibraryId(libraries, "magazine"), 9);
assert.equal(firstLibraryId([{ id: 1, kind: "comic" }], "book"), null);
assert.equal(firstLibraryId([{ id: 7, kind: "book", is_dump: true }], "book"), null);

// a name that only looks like an issue's: the chip and the question, never on a card that goes to Magazines already
assert.equal(magazineMaybe({ edited: ["magazine_maybe"], magazine: null }), true);
assert.equal(magazineMaybe({ edited: ["magazine_maybe"], magazine: { hint: false, special: false, month: null } }), false);
assert.equal(magazineMaybe({ edited: ["title"], magazine: null }), false);

assert.equal(coverDate(2024, 5), "05/2024");
assert.equal(coverDate(2024, null), "2024");
assert.equal(coverDate(null, 5), "");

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
  const issues = (run, ...numbers) => numbers.map((number) => ({ number, run }));
  const one = (n) => ({ number_value: n, run: "None" });
  const groups = [issues("None", "236"), issues("None", "248", "249", "251")]; // 2023, 2024
  assert.equal(missingInGroup(groups, one(237), 0), true);
  assert.equal(missingInGroup(groups, one(237), 1), false);
  assert.equal(missingInGroup(groups, one(250), 1), true);
  assert.equal(missingInGroup(groups, one(250), 0), false);
  assert.equal(missingInGroup(groups, one(5), 0), true); // before every owned issue: the first group
  assert.equal(missingInGroup([issues("None", null), issues("None", "3")], one(4), 1), true);
  // numbers that start again every year: a gap belongs to its own year, whatever the other years have
  const years = [issues("2012", "1", "4", "12"), issues("2013", "1", "7-8", "2013-11-16")];
  assert.equal(missingInGroup(years, { number_value: 9, run: "2013" }, 1), true);
  assert.equal(missingInGroup(years, { number_value: 9, run: "2013" }, 0), false);
  assert.equal(missingInGroup(years, { number_value: 5, run: "2012" }, 0), true);
}
{
  const { coverMonth, issueFacts, issueNumber } = magazine;
  // "01" and "1" are one number; a double issue and a dated weekly keep their meaning
  assert.deepEqual(["01", "1", "187", "007-008", "2024-11-16", "12a", "", null].map(issueNumber), ["1", "1", "187", "7-8", "2024-11-16", "12a", "", ""]);
  assert.equal(coverMonth({ number: "5", year: 2024, month: 5 }, "en-GB"), "May 2024");
  assert.equal(coverMonth({ number: "5", year: 2024, month: 5 }, "pl-PL"), "maj 2024");
  assert.equal(coverMonth({ number: "2024-11-16", year: 2024, month: 11 }, "en-GB"), "16 November 2024");
  assert.equal(coverMonth({ number: "5", year: 2024, month: null }, "en-GB"), "2024");
  assert.equal(coverMonth({ number: "5", year: null, month: 5 }, "en-GB"), "");
  const mark = { hint: true, special: false, month: null };
  assert.deepEqual(issueFacts({ number: "0187", year: 2018, title: null, magazine: mark }), { special: false, number: "187", date: "2018", topic: "" });
  assert.deepEqual(issueFacts({ number: null, year: 2023, title: " The Joystick Years ", magazine: { ...mark, special: true, month: 8 } }),
    { special: true, number: "", date: "08/2023", topic: "The Joystick Years" });
  assert.equal(issueFacts({ number: "2024-11-16", year: 2024, title: null, magazine: { ...mark, month: 11 } }).date, "");
  assert.equal(issueFacts({ number: "1", year: 2023, title: null, magazine: null }), null);
}
console.log("magazine: ok");
