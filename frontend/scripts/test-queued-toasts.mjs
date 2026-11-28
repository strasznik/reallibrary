// 0.77: checks src/queuedToasts.ts (one toast for jobs started in a row). Run: node scripts/test-queued-toasts.mjs
import assert from "node:assert/strict";
import { createBatcher, queuedText } from "../src/queuedToasts.ts";
import { pl } from "../src/locales/pl.ts";
import { pickForm } from "../src/plural.ts";

const tPl = (text, p) => {
  let out = pl[text] ?? text;
  if (typeof p?.n === "number" && out.includes("|")) out = pickForm(out, p.n);
  return out.replace(/\{(\w+)\}/g, (m, k) => (p?.[k] != null ? String(p[k]) : m));
};
assert.ok("Job queued: {name}" in pl && "{n} jobs added to the queue: {names}" in pl);
assert.equal(queuedText(["Scan"], (s, p) => s.replace("{name}", p.name)), "Job queued: Scan");
assert.equal(queuedText(["A", "B", "C", "D", "E"], tPl), "Dodano 5 zadań do kolejki: A, B, C, D, E");
assert.equal(queuedText(["A", "B"], tPl), "Dodano 2 zadania do kolejki: A, B");

// the batcher: names within the delay go out together, once
const pending = [];
const timers = { set: (fn) => (pending.push(fn), pending.length), clear: (id) => (pending[id - 1] = null) };
const out = [];
const add = createBatcher(1000, (names) => out.push(names), timers);
add("a"); add("b"); add("c");
pending.filter(Boolean).forEach((fn) => fn());
assert.deepEqual(out, [["a", "b", "c"]]);
add("d");
pending.slice(3).filter(Boolean).forEach((fn) => fn());
assert.deepEqual(out, [["a", "b", "c"], ["d"]]);
// the default timers work when called as methods (a browser's setTimeout needs its own this)
await new Promise((resolve) => {
  const addReal = createBatcher(5, (names) => { assert.deepEqual(names, ["x", "y"]); resolve(); });
  addReal("x"); addReal("y");
});
console.log("queued toasts: ok");
