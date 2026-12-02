// Checks src/backToDump.ts. Run: node scripts/test-back-to-dump.mjs
import assert from "node:assert/strict";
import { backToDumpToast, canGoBackToDump } from "../src/backToDump.ts";
import { pl } from "../src/locales/pl.ts";

const fill = (text, params) => (params ? text.replace(/\{(\w+)\}/g, (m, k) => (params[k] != null ? String(params[k]) : m)) : text);
const en = (text, params) => fill(text, params);
const tPl = (text, params) => fill(pl[text] ?? text, params);

assert.deepEqual(backToDumpToast({ job_id: 3, queued: 2, skipped: [] }, en), { text: "Going back to the Dump: 2", kind: "success" });
const mixed = { job_id: 4, queued: 1, skipped: [
  { comic_id: 1, reason: "This item is in the trash; restore it first" },
  { comic_id: 2, reason: "This item is in the trash; restore it first" },
] };
assert.deepEqual(backToDumpToast(mixed, en), {
  text: "Going back to the Dump: 1; not possible for 2: This item is in the trash; restore it first", kind: "error" });
// Polish: the sentence and the server's reason are both translated
const polish = backToDumpToast(mixed, tPl).text;
assert.ok(polish.startsWith(pl["Going back to the Dump: {n}; not possible for {m}: {reasons}"].split("{n}")[0]), polish);
assert.ok(polish.includes(pl["This item is in the trash; restore it first"]), polish);

// only items of the kinds the Dump takes, outside the Dump, where files may move
assert.equal(canGoBackToDump({ is_dump: false, library_kind: "comic" }, true), true);
assert.equal(canGoBackToDump({ is_dump: false, library_kind: "book" }, true), true);
assert.equal(canGoBackToDump({ is_dump: true, library_kind: "comic" }, true), false);
assert.equal(canGoBackToDump({ is_dump: false, library_kind: "comic" }, false), false); // an in-place library
assert.equal(canGoBackToDump({ is_dump: false, library_kind: "audiobook" }, true), false);
console.log("back-to-dump ok");
