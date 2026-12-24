// Checks src/mixedRuns.ts (following the AI checks of "Series with mixed runs"). Run: node scripts/test-mixed-runs.mjs
import assert from "node:assert/strict";
import { answered, loadAll, withRows } from "../src/mixedRuns.ts";

const row = (id, status) => ({ id, name: `Series ${id}`, check: status && { id: id * 10, status } });
const page = { series: [row(1, "pending"), row(2, null), row(3, "pending"), row(4, "ready"), row(5, "pending")], pending: 3 };

// nothing answered yet: no row is asked for
assert.deepEqual(answered(page, [1, 3, 5, 9]), []);
// one answered: its row only, the others stay as they are
assert.deepEqual(answered(page, [1, 5]), [3]);
assert.equal(loadAll(page, [3]), false);
const next = withRows(page, [3], { series: [row(3, "ready")], pending: 0 });
assert.deepEqual(next.series.map((r) => r.check?.status ?? null), ["pending", null, "ready", "ready", "pending"]);
assert.equal(next.pending, 2);
assert.equal(next.series[0], page.series[0]);
// split into its runs: not mixed any more
assert.deepEqual(withRows(page, [3], { series: [], pending: 0 }).series.map((r) => r.id), [1, 2, 4, 5]);
// the last ones: the whole list once; and when very many were answered while nobody looked
assert.equal(loadAll(page, [1, 3, 5]), true);
assert.equal(loadAll({ series: [], pending: 500 }, Array.from({ length: 51 }, (_, i) => i)), true);
console.log("mixed runs: ok");
