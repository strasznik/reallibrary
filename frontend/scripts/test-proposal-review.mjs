// checks src/proposalReview.ts. Run: node --test scripts/test-proposal-review.mjs
import assert from "node:assert/strict";
import { test } from "node:test";
import { afterSent, newWork, ticked, toggled } from "../src/proposalReview.ts";

const rows = [1, 2, 3, 4].map((id) => ({ id }));

test("everything found is ticked until the user unticks it", () => {
  let work = newWork();
  assert.deepEqual(ticked(rows, work), [1, 2, 3, 4]);
  work = toggled(toggled(work, 2), 4);
  assert.deepEqual(ticked(rows, work), [1, 3]);
  assert.deepEqual(ticked(rows, toggled(work, 2)), [1, 2, 3]);
});

test("applying the ticked rows keeps the unticked ones unticked, with their texts", () => {
  const work = { unticked: [2, 4], drafts: { 1: "written over 1", 2: "written over 2" }, instructions: { 2: "longer", 3: "shorter" } };
  const after = afterSent(work, ticked(rows, work));
  assert.deepEqual(after, { unticked: [2, 4], drafts: { 2: "written over 2" }, instructions: { 2: "longer" } });
  // the list is read again: only the two that were left out are there, still left out
  assert.deepEqual(ticked([{ id: 2 }, { id: 4 }], after), []);
});
