// checks src/dumpShown.ts. Run: node scripts/test-dump-shown.mjs
import assert from "node:assert/strict";
import { dumpEdited, shownOf } from "../src/dumpShown.ts";

const items = [{ id: 1, shown: "a" }, { id: 2, shown: null }, { id: 3, shown: "c" }, { id: 4 }];
// the marks of the accepted files only; a file whose edit still waits (no mark) is not compared
assert.deepEqual(shownOf(items, [1, 2, 4]), { 1: "a" });
assert.deepEqual(shownOf(items, []), {});
assert.deepEqual(shownOf(undefined, [1]), {});

// after the user's own edit no mark of the old list is sent, and a new list is asked for
let data = { total: 4, items };
const asked = [];
dumpEdited({
  setQueriesData: (filter, change) => { asked.push(filter.queryKey[0]); data = change(data); },
  invalidateQueries: (filter) => { asked.push(filter.queryKey[0]); return Promise.resolve(); },
});
assert.deepEqual(asked, ["dump", "dump"]);
assert.deepEqual(shownOf(data.items, [1, 2, 3, 4]), {});
assert.equal(data.total, 4);
assert.equal(items[0].shown, "a"); // the old list itself is not written
// a page that is not loaded yet
dumpEdited({ setQueriesData: (_, change) => assert.equal(change(undefined), undefined), invalidateQueries: () => Promise.resolve() });
console.log("dump shown: ok");
