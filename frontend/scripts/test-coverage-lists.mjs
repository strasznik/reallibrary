// Checks src/coverageLists.ts (the "Edit coverage" dialog). Run: node scripts/test-coverage-lists.mjs
import assert from "node:assert/strict";
import { changedCoverage, coverageLists } from "../src/coverageLists.ts";

const opened = coverageLists([
  { comic_id: 4, ranges: ["Saga #1–6"], other_ranges: ["Saga Special #1"] },
  { comic_id: 5, ranges: ["Saga #7–12"], other_ranges: [] },
  { comic_id: 6, ranges: [], other_ranges: [] },
]);
assert.deepEqual(opened, { 4: "Saga #1–6\nSaga Special #1", 5: "Saga #7–12", 6: "" });
assert.deepEqual(changedCoverage(opened, opened), []);
// only the box that was written in goes out, whatever the server says about the others by now
assert.deepEqual(changedCoverage(opened, { ...opened, 6: " Saga #13–18 \n\n" }), [{ comic_id: 6, collected: ["Saga #13–18"] }]);
// a list made empty is a change
assert.deepEqual(changedCoverage(opened, { ...opened, 5: "" }), [{ comic_id: 5, collected: [] }]);
console.log("coverage lists: ok");
