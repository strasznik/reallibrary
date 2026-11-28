// 0.63: checks src/runCheckSummary.ts (the series page's applied AI split: summary line, Edit list, skipped runs).
// Run: node scripts/test-run-check-summary.mjs (Node 24 runs the TypeScript modules directly: types are stripped.)
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { appliedLine, bookLabel, fieldChange, moveLine, seriesChange, seriesLabel, skippedLine } from "../src/runCheckSummary.ts";
import { pickForm } from "../src/plural.ts";

// the Polish entries as pl.ts holds them (one line each), so a wording change there is checked here too
const source = readFileSync(new URL("../src/locales/pl.ts", import.meta.url), "utf8");
const PL = {};
for (const m of source.matchAll(/^\s*(?:"((?:[^"\\]|\\.)*)"|([A-Za-z_]\w*))\s*:\s*\n?\s*"((?:[^"\\]|\\.)*)",?$/gm)) PL[m[1] ?? m[2]] = m[3];
const fill = (text, params) => text.replace(/\{(\w+)\}/g, (m, k) => (params?.[k] != null ? String(params[k]) : m));
const tr = (dict) => (text, params) => fill(dict[text] ?? text, params);
const tnOf = (t) => (n, one, other) => (n === 1 ? t(one, { n }) : pickForm(t(other, { n }), n));
const en = tr({});
const pl = tr(PL);

const applied = {
  check_id: 7,
  auto: true,
  by: "owner",
  at: null,
  undone: false,
  undone_at: null,
  stays: { id: 3, name: "Clix", year: 2016, count: 2 },
  made: [{ id: 9, name: "Clix", year: 2019, count: 1 }],
  moves: [{ id: 41, number: "3", title: "Third", year: 2019, format: "tpb", from: { id: 3, name: "Clix", year: 2016 }, to: { id: 9, name: "Clix", year: 2019 }, here: true }],
  series: [
    { id: 9, name: "Clix", year: 2019, created: true, year_locked_by: "owner", fields: [] },
    { id: 12, name: "Clix", year: 2021, created: false, year_locked_by: "owner", fields: [
      { field: "year", before: null, after: 2021 },
      { field: "year_locked_by", before: "rule", after: "owner" },
    ] },
  ],
  skipped: [],
  not_back: [],
};

// an example: "AI: podzielono na 2 runy: X (2016), X (2019)"
assert.equal(appliedLine(applied, en, tnOf(en)), "AI: split into 2 runs: Clix (2016), Clix (2019)");
assert.equal(appliedLine(applied, pl, tnOf(pl)), "AI: podzielono na 2 runy: Clix (2016), Clix (2019)");
const five = { ...applied, made: [1, 2, 3, 4].map((n) => ({ id: 20 + n, name: "Clix", year: 2016 + n, count: 1 })) };
assert.match(appliedLine(five, pl, tnOf(pl)), /^AI: podzielono na 5 runów: Clix \(2016\), Clix \(2017\)/);
assert.equal(appliedLine({ ...applied, undone: true }, pl, tnOf(pl)), "Zmiana AI cofnięta");

assert.equal(seriesLabel({ id: 5, name: null, year: null }), "#5");
assert.equal(seriesLabel(null), "—");
assert.equal(bookLabel({ number: "3", title: "Third", year: 2019, format: "tpb" }), "v3 Third (2019)");
assert.equal(bookLabel({ number: "12", title: null, year: 2019, format: "issue" }), "#12 (2019)");
assert.equal(moveLine(applied.moves[0]), "v3 Third (2019): Clix (2016) → Clix (2019)");

assert.equal(seriesChange(applied.series[0], en), "Clix (2019): new series, start year set by you");
assert.equal(seriesChange(applied.series[1], en), "Clix (2021): Start year: — → 2021; Start year set by: the run rule → you");
assert.equal(seriesChange(applied.series[1], pl), "Clix (2021): Rok startu serii: — → 2021; Rok startu ustawił(a): reguła runów → Ty");
assert.equal(seriesChange({ ...applied.series[1], fields: [] }, en), "Clix (2021): joined, nothing else changed");
assert.equal(fieldChange({ field: "year_locked", before: false, after: true }, pl), "Rok startu zablokowany: Nie → Tak");

const skipped = { name: "Clix Again", year: null, comic_ids: [5, 6], reason: "The AI gave this run no start year" };
assert.equal(skippedLine(skipped, tnOf(en), en(skipped.reason)), "Clix Again: 2 books not moved — The AI gave this run no start year");
assert.equal(skippedLine({ ...skipped, comic_ids: [5] }, tnOf(pl), pl(skipped.reason)), "Clix Again: 1 tom nieprzeniesiony — AI nie podało roku startu tego runu");
console.log("run check summary: ok");
