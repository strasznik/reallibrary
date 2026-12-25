// The corrections review (src/corrections.ts): how old and new values read, which rows a click means, and that every
// field name and reason has Polish words. Run: node scripts/test-corrections.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  ALL, applied, AS_PROPOSED, changes, dropped, FIELD_LABELS, fieldLabel, isTicked, NONE, onNewList, PAGE_OF, readable,
  selection, ticked, toggle, VALUE_LABELS,
} from "../src/corrections.ts";
import { pl } from "../src/locales/pl.ts";

const words = {
  t: (x) => x,
  role: (k) => ({ writer: "Writer", artist: "Artist" })[k] ?? k,
  format: (k) => ({ tpb: "TPB", issue: "Issue" })[k] ?? k,
  language: (k) => ({ pl: "Polish", en: "English" })[k] ?? k,
};
const one = (old, now) => changes({ old, new: now }, words);

// plain values, an emptied one, a field that stays is not shown
assert.deepEqual(one({ title: "Old", year: 1999, number: "1" }, { title: "New", year: null, number: "1" }),
  [{ field: "title", old: "Old", new: "New", same: 0 }, { field: "year", old: "1999", new: "", same: 0 }]);
assert.deepEqual(one({ format: "issue" }, { format: "tpb" })[0], { field: "format", old: "Issue", new: "TPB", same: 0 });
assert.deepEqual(one({ language: null }, { language: "pl" })[0], { field: "language", old: "", new: "Polish", same: 0 });
assert.deepEqual(one({ number_kind: "none", reading_direction: "rtl" }, { number_kind: "chapter", reading_direction: "ltr" }),
  [{ field: "number_kind", old: "", new: "Chapter", same: 0 }, { field: "reading_direction", old: "Right to left", new: "Left to right", same: 0 }]);
// a list: what goes and what comes; the rest is only counted
assert.deepEqual(one({ tags: ["a", "b", "c"] }, { tags: ["a", "c", "d", "e"] })[0],
  { field: "tags", old: "b", new: "d, e", same: 2 });
assert.deepEqual(one({ tags: ["a"] }, { tags: [] })[0], { field: "tags", old: "a", new: "", same: 0 });
assert.deepEqual(one({ tracks: ["One", "Two"] }, { tracks: ["Two", "One"] })[0], // the order is the change
  { field: "tracks", old: "One, Two", new: "Two, One", same: 0 });
// a dict: only the keys that differ; creators as people, also from the column that holds them as text
assert.deepEqual(one({ creators: { writer: ["Ann Writer"], artist: ["Bob"] } }, { creators: { writer: ["Ann Writer"], artist: ["Bob", "Cy"] } })[0],
  { field: "creators", old: "Artist: Bob", new: "Artist: Bob, Cy", same: 0 });
assert.deepEqual(one({ creators_json: "{}" }, { creators_json: '{"writer": ["Ann Writer"]}' })[0],
  { field: "creators_json", old: "", new: "Writer: Ann Writer", same: 0 });
assert.equal(readable("creators_json", "not json", words), "not json");
assert.equal(readable("collected_json", [{ title: "Saga", start: "1", end: 6 }], words), "title: Saga; start: 1; end: 6");
assert.equal(readable("special", true, words), "yes");
assert.equal(readable("extra", { a: [], b: 0 }, words), "b: 0");

// names of fields: known ones have Polish words, another one is shown as its column is called
for (const label of [...Object.values(FIELD_LABELS), ...Object.values(VALUE_LABELS).flatMap((v) => Object.values(v)).filter(Boolean)])
  assert.ok(label in pl, `no Polish for ${label}`);
assert.equal(fieldLabel("creators_json", (x) => x), "Creators");
assert.equal(fieldLabel("some_new_json", (x) => x), "some new");
assert.deepEqual(Object.keys(PAGE_OF).sort(), ["audiobook", "comic", "course", "series"]);

// the ticks: as proposed, but these; thousands of rows need not be loaded
const kind = { key: "k", count: 5, sure: 3, newest: 90 };
const sure = { id: 1, sure: true };
const doubtful = { id: 2, sure: false };
assert.ok(isTicked(AS_PROPOSED, sure) && !isTicked(AS_PROPOSED, doubtful));
assert.equal(ticked(AS_PROPOSED, kind), 3);
let x = toggle(toggle(AS_PROPOSED, sure), doubtful);
assert.ok(!isTicked(x, sure) && isTicked(x, doubtful));
assert.equal(ticked(x, kind), 3);
assert.deepEqual(selection(x, kind), { kind: "k", ids: [2], ticked: true, every: false, without: [1], up_to: 90 });
assert.deepEqual(toggle(toggle(x, sure), doubtful), AS_PROPOSED);
assert.equal(ticked(NONE, kind), 0);
x = toggle(NONE, sure);
assert.ok(isTicked(x, sure));
assert.deepEqual(selection(x, kind), { kind: "k", ids: [1], ticked: false, every: false, without: [], up_to: 90 });
assert.deepEqual(toggle(x, sure), NONE);
// a row unticked by hand is not ticked again by applying the others, nor by a new list
x = applied(toggle(toggle(AS_PROPOSED, sure), doubtful));
assert.deepEqual(x, { base: "sure", on: [], off: [1] });
assert.deepEqual(onNewList(x), NONE);
assert.deepEqual(onNewList(AS_PROPOSED), AS_PROPOSED);
assert.deepEqual(dropped(x, 1), AS_PROPOSED);
// every row, the doubtful ones too, but the ones unticked by hand; "every" is the list it was said of
assert.ok(isTicked(ALL, sure) && isTicked(ALL, doubtful));
assert.equal(ticked(ALL, kind), 5);
x = toggle(ALL, doubtful);
assert.ok(!isTicked(x, doubtful) && isTicked(x, sure));
assert.equal(ticked(x, kind), 4);
assert.deepEqual(selection(x, kind), { kind: "k", ids: [], ticked: false, every: true, without: [2], up_to: 90 });
assert.deepEqual(toggle(x, doubtful), ALL);
assert.deepEqual(onNewList(ALL), AS_PROPOSED);
assert.deepEqual(onNewList(x), NONE);
assert.deepEqual([applied(ALL), applied(x)], [AS_PROPOSED, NONE]); // what comes back to the list is not "all" any more

// every sentence the server can answer with has Polish words
const read = (f) => readFileSync(new URL(`../../backend/app/${f}`, import.meta.url), "utf8");
for (const [file, names] of [["services/corrections.py", ["CHANGED", "ALREADY", "CHANGED_SINCE", "LOCKED", "LOCKED_SINCE", "GONE", "DECIDED", "NO_KIND", "NOT_KEPT", "FAILED", "NOT_FOUND", "NOTHING", "NOTHING_BACK"]],
  ["services/correction_writes.py", ["KEY_TAKEN", "NEEDS_NAME"]]]) {
  const code = read(file);
  for (const name of names) {
    const text = code.match(new RegExp(`^${name} = "(.+)"$`, "m"))?.[1];
    assert.ok(text && text in pl, `${name}: ${text}`);
  }
}
console.log("corrections: ok");
