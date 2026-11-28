// 0.56: checks src/authorMerge.ts ("Authors to merge").
// Run: node scripts/test-author-merge.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { MERGE_WHY, afterMerge, mergeBody, openRows } from "../src/authorMerge.ts";

const card = (id, name) => ({ id, name, books: 1, spellings: [name] });
const anna = { key: "1-3", target: card(1, "Anna Lem"), source: card(3, "A. Lem"), why: "initials", ambiguous: true };
const adam = { key: "2-3", target: card(2, "Adam Lem"), source: card(3, "A. Lem"), why: "initials", ambiguous: true };
const sap = { key: "4-5", target: card(4, "Andrzej Sapkowski"), source: card(5, "Sapkowski"), why: "surname", ambiguous: false };

assert.ok(MERGE_WHY.initials && MERGE_WHY.surname && MERGE_WHY.same);
// clear rows first, done rows out
assert.deepEqual(openRows([anna, sap, adam], new Set()).map((r) => r.key), ["4-5", "1-3", "2-3"]);
assert.deepEqual(openRows([anna, sap, adam], new Set(["4-5"])).map((r) => r.key), ["1-3", "2-3"]);
// merging "A. Lem" into Anna also closes its row with Adam (the source is gone)
assert.deepEqual([...afterMerge([anna, adam, sap], anna)].sort(), ["1-3", "2-3"]);
// the body: suggested target stays; swapped: the other way round
assert.deepEqual(mergeBody(sap, false), { target_id: 4, source_id: 5 });
assert.deepEqual(mergeBody(sap, true), { target_id: 5, source_id: 4 });

console.log("author merge: ok");
