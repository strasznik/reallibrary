// 0.79: checks src/bookUniverses.ts (universes of books). Run: node scripts/test-book-universes.mjs
// (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { inCycle, universeChange, universeGroups, universePath, universeShown } from "../src/bookUniverses.ts";

// the page address keeps any name
assert.equal(universePath("Uniwersum Tunele 2033"), "/universe/Uniwersum%20Tunele%202033");
assert.equal(universePath("A/B?"), "/universe/A%2FB%3F");

// the Dump edit: one line, "" = no universe set by the user
assert.deepEqual(universeChange("  Uniwersum   Tunele "), { universe: "Uniwersum Tunele" });
assert.deepEqual(universeChange("   "), { universe: "" });
assert.equal(universeShown({ universe: "X" }), "X");
assert.equal(universeShown({ universe: null }), null);
assert.equal(universeShown({}), null);

// a cycle: a series name that is more than the title, or a volume number
assert.equal(inCycle({ id: 1, series_id: 1, series_name: "Tunele", title: "Tunele II", number: "2" }), true);
assert.equal(inCycle({ id: 2, series_id: 2, series_name: "Wyspa", title: "Wyspa", number: null }), false);
assert.equal(inCycle({ id: 3, series_id: 3, series_name: "Ślepa wieża", title: "Slepa Wieza!", number: null }), false);

// grouped by cycle (by name), books without a cycle last, by title
const books = [
  { id: 1, series_id: 10, series_name: "Tunele", title: "Tunele I", number: "1" },
  { id: 5, series_id: 30, series_name: "Wyspa", title: "Wyspa", number: null },
  { id: 2, series_id: 10, series_name: "Tunele", title: "Tunele II", number: "2" },
  { id: 3, series_id: 20, series_name: "Ciche niebo", title: "Ciche niebo", number: "1" },
  { id: 4, series_id: 40, series_name: "Ku brzegom", title: "Ku brzegom", number: null },
];
const groups = universeGroups(books);
assert.deepEqual(groups.map((g) => g.name), ["Ciche niebo", "Tunele", null]);
assert.deepEqual(groups[1].books.map((b) => b.id), [1, 2]);
assert.deepEqual(groups[2].books.map((b) => b.id), [4, 5]);
assert.equal(groups[1].series_id, 10);
assert.deepEqual(universeGroups([]), []);
// 0.90: every group has its own key (cycles without a series row had series_id null, like the books outside a cycle)
assert.deepEqual(groups.map((g) => g.key), ["id:20", "id:10", "alone"]);
const nameOnly = universeGroups([
  { id: 6, series_id: null, series_name: "Tunnel Universe", title: "Wyspa", number: "1" },
  { id: 7, series_id: null, series_name: "Wasteland", title: "Ostatnia", number: "2" },
  { id: 8, series_id: null, series_name: "Single", title: "Single", number: null },
]);
assert.deepEqual(nameOnly.map((g) => g.key), ["name:tunneluniverse", "name:wasteland", "alone"]);
assert.equal(new Set(nameOnly.map((g) => g.key)).size, nameOnly.length);

console.log("book universes: ok");
