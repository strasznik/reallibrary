// 0.51: checks src/keepBest.ts (the "Keep the best, trash the rest" preview on the Duplicates page).
// Run: node scripts/test-keep-best.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { chosenPlans, keepBestBody, keepBestToast, keepBestTotals, setAllGroups, toggleGroup } from "../src/keepBest.ts";

const t = (text, params) => text.replace(/\{(\w+)\}/g, (m, k) => (params?.[k] != null ? String(params[k]) : m));
const entry = (comic_id, file_size, reason = null) => ({ comic_id, file_size, reason });
const plans = [
  // two copies go
  { group_id: 1, reason: "same_issue", best_id: 10, tie: false, keep: [entry(10, 500)], trash: [entry(11, 300), entry(12, 200)], size: 500 },
  // one goes, one stays protected (another language)
  { group_id: 2, reason: "similar_cover", best_id: 20, tie: false, keep: [entry(20, 900), entry(22, 800, "Another language")], trash: [entry(21, 700)], size: 700 },
  // nothing to move: every other copy protected
  { group_id: 3, reason: "same_issue", best_id: 30, tie: false, keep: [entry(30, 100), entry(31, 90, "Another format of a book")], trash: [], size: 0 },
  // a full tie: the first copy stays, the other goes
  { group_id: 4, reason: "identical", best_id: 40, tie: true, keep: [entry(40, 50)], trash: [entry(41, 50)], size: 50 },
];

// everything ticked: groups with something to move only
assert.deepEqual(chosenPlans(plans, new Set()).map((p) => p.group_id), [1, 2, 4]);
assert.deepEqual(keepBestTotals(plans, new Set()), { groups: 3, files: 4, size: 1250, protectedKept: 1 });
assert.deepEqual(keepBestBody(plans, new Set()), {
  groups: [
    { group_id: 1, comic_ids: [11, 12] },
    { group_id: 2, comic_ids: [21] },
    { group_id: 4, comic_ids: [41] },
  ],
});

// unticking a group takes it out of the totals and the body; ticking it again brings it back
let unticked = toggleGroup(new Set(), 2);
assert.deepEqual(keepBestTotals(plans, unticked), { groups: 2, files: 3, size: 550, protectedKept: 0 });
assert.deepEqual(keepBestBody(plans, unticked).groups.map((g) => g.group_id), [1, 4]);
unticked = toggleGroup(unticked, 2);
assert.equal(unticked.size, 0);
// unticking a group with nothing to move changes nothing
assert.deepEqual(keepBestTotals(plans, toggleGroup(new Set(), 3)), keepBestTotals(plans, new Set()));

// "Untick all" / "Tick all"
const none = setAllGroups(plans, false);
assert.deepEqual([...none].sort(), [1, 2, 4]);
assert.deepEqual(keepBestTotals(plans, none), { groups: 0, files: 0, size: 0, protectedKept: 0 });
assert.deepEqual(keepBestBody(plans, none), { groups: [] });
assert.equal(setAllGroups(plans, true).size, 0);

// the best copy is never sent, even when a stale plan lists it among the ones going
const odd = [{ ...plans[0], trash: [entry(10, 500), entry(11, 300)] }];
assert.deepEqual(keepBestBody(odd, new Set()).groups, [{ group_id: 1, comic_ids: [11] }]);

// the toast
assert.equal(keepBestToast({ queued: 4, dropped: [] }, t), "Moving 4 file(s) to the trash — progress in the jobs panel");
assert.equal(keepBestToast({ queued: 3, dropped: [{}] }, t),
  "Moving 3 file(s) to the trash — progress in the jobs panel. 1 file(s) changed since the preview and stay");
console.log("keep best: ok");
