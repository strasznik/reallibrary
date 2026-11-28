// checks src/dumpSelection.ts. Run: node scripts/test-dump-selection.mjs
import assert from "node:assert/strict";
import { pruneSelection } from "../src/dumpSelection.ts";

// nothing ticked, or every ticked file still shown: no change (null keeps the same state object)
assert.equal(pruneSelection(new Set(), [1, 2]), null);
assert.equal(pruneSelection(new Set([1, 2]), [1, 2, 3]), null);
// a ticked file that left the list is dropped; the others stay
assert.deepEqual([...pruneSelection(new Set([1, 2, 9]), [1, 2, 3])], [1, 2]);
// the whole list went away (an empty page after a poll)
assert.deepEqual([...pruneSelection(new Set([4]), [])], []);
// any iterable of shown ids
assert.deepEqual([...pruneSelection(new Set([5, 6]), new Set([6]).values())], [6]);
console.log("dump selection: ok");
