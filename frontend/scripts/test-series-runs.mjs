// The run picker's rows (src/seriesRuns.ts). Run: node scripts/test-series-runs.mjs
import assert from "node:assert/strict";
import { runLabel, runOptions, runYears, runsNamed } from "../src/seriesRuns.ts";

const t = (text, params = {}) => text.replace(/\{(\w+)\}/g, (_, k) => String(params[k]));
const a = { id: 1, name: "Example Hero", year: 2011, end_year: 2014, ongoing: false, count: 43, issues: 36, editions: 7 };
const b = { id: 2, name: "Example Hero", year: 2019, end_year: null, ongoing: true, count: 5, issues: 5, editions: 0 };
const c = { id: 3, name: "Other Title", year: null, count: 2, issues: 0, editions: 2 };

assert.equal(runYears(a, t), "2011–2014");
assert.equal(runYears(b, t), "2019–ongoing");
assert.equal(runYears(c, t), "");
assert.equal(runLabel(a, t), "Example Hero (2011–2014) · issues: 36, editions: 7");
assert.equal(runLabel(b, t), "Example Hero (2019–ongoing) · issues: 5");
assert.equal(runLabel(c, t), "Other Title · editions: 2");
// two runs of one name are two options with the same value and their own key
const options = runOptions([a, b, c], t);
assert.deepEqual(options.map((o) => [o.value, o.key]), [["Example Hero", "1"], ["Example Hero", "2"], ["Other Title", "3"]]);
assert.notEqual(options[0].label, options[1].label);
assert.deepEqual(runsNamed([a, b, c], " example hero "), [1, 2]);
assert.deepEqual(runsNamed([a, b, c], ""), []);
console.log("series runs: ok");
