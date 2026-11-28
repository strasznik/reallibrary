// 0.53: checks src/tagCleanup.ts (the Tags page's cleanup proposals). Run: node scripts/test-tag-cleanup.mjs
import assert from "node:assert/strict";
import { applyBody, defaultSelection, groupState, RULE_LABELS, selectedRows, toggleGroup, totals } from "../src/tagCleanup.ts";

const row = (name, rule, action, target, comics) => ({ name, kind: "tag", rule, action, target, comics, books: 0, source: "rule", note: null });
const listing = {
  groups: [
    { rule: "same_name", action: "merge", rows: [row("iron-man", "same_name", "merge", "Iron Man", 42), row("night-courier", "same_name", "merge", "Night Courier", 25)] },
    { rule: "marker", action: "delete", rows: [row("NOADS", "marker", "delete", null, 16)] },
    { rule: "keep", action: "rename", rows: [row("transformers", "keep", "rename", "Transformers", 63)] },
  ],
  tags: 10, unreviewed: 1, rejected: 0, jobs: {},
};

let sel = toggleGroup(listing.groups[0], new Set());
assert.equal(groupState(listing.groups[0], sel), "all");
assert.deepEqual(selectedRows(listing, sel).map((r) => r.name), ["iron-man", "night-courier"]);
sel = toggleGroup(listing.groups[0], sel); // all ticked: untick all
assert.equal(sel.size, 0);
sel = new Set(["iron-man", "NOADS", "transformers"]);
assert.equal(groupState(listing.groups[0], sel), "some");
assert.deepEqual(applyBody(selectedRows(listing, sel)), {
  items: [
    { name: "iron-man", action: "merge", target: "Iron Man" },
    { name: "NOADS", action: "delete", target: null },
    { name: "transformers", action: "rename", target: "Transformers" },
  ],
});
assert.deepEqual(totals(selectedRows(listing, sel)), { merge: 2, delete: 1, comics: 121 });
// every rule the server sends has a label
for (const rule of ["same_name", "series_of", "named_after", "polish", "ai_merge", "keep", "ai_keep", "marker", "numbered", "collection", "publisher", "creator", "generic", "ai_delete"])
  assert.ok(RULE_LABELS[rule], rule);
// the list opens with the clear-cut groups ticked, never a judgment row
assert.deepEqual([...defaultSelection(listing)].sort(), ["NOADS", "iron-man", "night-courier"]);
console.log("tag cleanup: ok");
