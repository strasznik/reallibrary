// checks src/audiobookMerge.ts (Dump: merge several audiobooks into one). Run: node scripts/test-audiobook-merge.mjs
// (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { canMerge, changedTitles, hintLead, stepPart, stillListed, toggleId } from "../src/audiobookMerge.ts";

// reordering the parts
assert.deepEqual(stepPart(["a", "b", "c"], 1, -1), ["b", "a", "c"]);
assert.deepEqual(stepPart(["a", "b", "c"], 1, 1), ["a", "c", "b"]);
const same = ["a", "b"];
assert.equal(stepPart(same, 0, -1), same); // the first cannot go up
assert.equal(stepPart(same, 1, 1), same); // the last cannot go down
assert.equal(stepPart(same, 5, 1), same);

// tick boxes
assert.deepEqual(toggleId([], 3), [3]);
assert.deepEqual(toggleId([3, 4], 3), [4]);
assert.equal(canMerge([3]), false);
assert.equal(canMerge([3, 3]), false);
assert.equal(canMerge([3, 4]), true);
const ticked = [1, 2];
assert.equal(stillListed(ticked, [{ id: 1 }, { id: 2 }, { id: 9 }]), ticked); // unchanged: the same array
assert.deepEqual(stillListed([1, 2, 7], [{ id: 2 }, { id: 1 }]), [1, 2]); // a merged part left the list

// the hint sits on the first row of its folder only
const group = { parent: "Audiobooks/Book", ids: [5, 6, 7] };
assert.equal(hintLead({ id: 5, suggest: group }), true);
assert.equal(hintLead({ id: 6, suggest: group }), false);
assert.equal(hintLead({ id: 5, suggest: null }), false);

// part titles: only what the user changed, trimmed, never empty
const parts = [{ id: 5, title: "One" }, { id: 6, title: "Two" }, { id: 7, title: "Three" }];
assert.deepEqual(changedTitles(parts, { 5: "One", 6: " Second ", 7: "  " }), { 6: "Second" });
assert.deepEqual(changedTitles(parts, {}), {});

console.log("audiobook merge: ok");
