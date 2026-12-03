// Checks src/foldedList.ts (long lists in admin, tool and review panels are folded until opened).
// Run: node scripts/test-folded-list.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { FOLD_AT, folds, keepsFold, rememberedOpen, rememberOpen, startsOpen } from "../src/foldedList.ts";

// one threshold for the whole app, small enough that a phone screen is not a wall of rows
assert.equal(FOLD_AT, 10);

// short lists are shown open, longer ones folded
assert.equal(folds(0), false);
assert.equal(folds(1), false);
assert.equal(folds(FOLD_AT), false);
assert.equal(folds(FOLD_AT + 1), true);
assert.equal(folds(5000), true);
// a caller's own threshold (e.g. the rest of the tag cloud)
assert.equal(folds(3, 2), true);
assert.equal(folds(2, 2), false);
// nonsense counts never fold
assert.equal(folds(Number.NaN), false);

// a fold that was shown stays a fold while the list shrinks (rows applied one by one)
assert.equal(keepsFold(false, FOLD_AT + 1), true);
assert.equal(keepsFold(true, 3), true);
assert.equal(keepsFold(true, 0), true);
// a list that was short from the start stays open, until it grows past the threshold
assert.equal(keepsFold(false, 3), false);
assert.equal(keepsFold(false, FOLD_AT + 5), true);

// a list the user just asked for with a click starts open; otherwise as remembered, else closed
assert.equal(startsOpen(true, false), true);
assert.equal(startsOpen(true, true), true);
assert.equal(startsOpen(false, true), true);
assert.equal(startsOpen(undefined, false), false);
assert.equal(startsOpen(false, false), false);

// remembered per tab: open is stored, closed is the default and forgets
const fake = () => {
  const m = new Map();
  return {
    m,
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => m.set(k, String(v)),
    removeItem: (k) => m.delete(k),
  };
};
const s = fake();
assert.equal(rememberedOpen(s, "convert"), false);
rememberOpen(s, "convert", true);
assert.equal(rememberedOpen(s, "convert"), true);
assert.equal(rememberedOpen(s, "missing"), false); // per panel
rememberOpen(s, "convert", false);
assert.equal(rememberedOpen(s, "convert"), false);
assert.equal(s.m.size, 0);
// no id: nothing stored, always closed
rememberOpen(s, undefined, true);
assert.equal(s.m.size, 0);
assert.equal(rememberedOpen(s, undefined), false);
// no storage, or one that throws (private window, blocked site data): closed, no error
assert.equal(rememberedOpen(null, "x"), false);
rememberOpen(null, "x", true);
const broken = {
  getItem: () => {
    throw new Error("blocked");
  },
  setItem: () => {
    throw new Error("blocked");
  },
  removeItem: () => {
    throw new Error("blocked");
  },
};
assert.equal(rememberedOpen(broken, "x"), false);
rememberOpen(broken, "x", true);
rememberOpen(broken, "x", false);

// the component: rows rendered only while open, actions outside, the summary translated
const component = readFileSync(new URL("../src/components/FoldedList.tsx", import.meta.url), "utf8");
assert.match(component, /\{open && /, "rows must render only while the fold is open");
assert.match(component, /<summary>/, "the summary is the native control (keyboard and screen readers)");
const pl = readFileSync(new URL("../src/locales/pl.ts", import.meta.url), "utf8");
assert.ok(pl.includes('"Show the list ({n})"'), "the default summary needs its Polish entry");

console.log("folded list: ok");
