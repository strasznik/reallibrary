// 0.74: checks src/serial.ts. Run: node scripts/test-serial.mjs
import assert from "node:assert/strict";
import { createSerial } from "../src/serial.ts";

// a fake server: a PUT replaces the whole provider list after a delay; each change is built from the stored list
let stored = [{ id: "a", label: "A" }, { id: "b", label: "B" }];
const put = (list, ms) => new Promise((ok) => setTimeout(() => ok((stored = list)), ms));
const run = createSerial();
const change = (edit, ms) => run(() => put(edit(stored), ms));
// a name saved on blur (slow answer), then a click on the switch right after it
const first = change((l) => l.map((p) => (p.id === "a" ? { ...p, label: "Renamed" } : p)), 30);
const second = change((l) => l.map((p) => (p.id === "b" ? { ...p, enabled: false } : p)), 1);
await Promise.all([first, second]);
assert.deepEqual(stored, [{ id: "a", label: "Renamed" }, { id: "b", label: "B", enabled: false }]);

// a failed step does not stop the next one, and the caller sees its own failure
const order = [];
const bad = run(async () => {
  order.push("bad");
  throw new Error("refused");
});
const good = run(async () => (order.push("good"), 7));
await assert.rejects(bad, /refused/);
assert.equal(await good, 7);
assert.deepEqual(order, ["bad", "good"]);
console.log("serial: ok");
