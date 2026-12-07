// 1.7: checks src/dataVersion.ts (open pages refresh after an AI client's change). Run: node scripts/test-data-version.mjs
import assert from "node:assert/strict";
import { DATA_QUERIES, noteDataVersion, refreshAfterDataChange, resetDataVersion } from "../src/dataVersion.ts";

resetDataVersion();
// the first value a tab sees is only remembered; the same value again is no change; a new one is
assert.equal(noteDataVersion("abc-0"), false);
assert.equal(noteDataVersion("abc-0"), false);
assert.equal(noteDataVersion(null), false);
assert.equal(noteDataVersion(""), false);
assert.equal(noteDataVersion("abc-1"), true);
assert.equal(noteDataVersion("abc-1"), false);
// a restarted server starts a new value: one refresh, then quiet again
assert.equal(noteDataVersion("abd-0"), true);
assert.equal(noteDataVersion("abd-0"), false);

// the refresh asks for the item, list and Home queries, never the sign-in state or the admin panels
const calls = [];
refreshAfterDataChange({ invalidateQueries: (opts) => calls.push(opts) });
assert.equal(calls.length, 1);
const match = (key) => calls[0].predicate({ queryKey: key });
for (const root of ["comic", "comics", "series-detail", "home", "tags", "lists", "list-marks", "shelves", "book-shelves"]) {
  assert.ok(match([root, 1]), root);
}
for (const root of ["auth", "settings", "jobs-active", "logs", "dump"]) assert.ok(!match([root]), root);
assert.ok(!DATA_QUERIES.includes("auth"));

console.log("data version: ok");
