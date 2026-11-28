// checks src/tour.ts (the in-app tour: which element a step points at, where its card goes). Run: node scripts/test-tour.mjs
import assert from "node:assert/strict";
import { doneKey, MARGIN, NARROW, offScreenVertically, pickTarget, placeCard, position, resolve, showable, spotlight, usable } from "../src/tour.ts";
import { readFileSync } from "node:fs";

const desktop = { width: 1280, height: 800 };
const phone = { width: 390, height: 844 };
const rects = (map) => (name) => map[name] ?? null;

// a target is usable with a size and on the screen sideways; above/below the screen is fine (it is scrolled to)
assert.ok(usable({ left: 10, top: 10, width: 100, height: 30 }, desktop));
assert.ok(!usable(null, desktop));
assert.ok(!usable({ left: 10, top: 10, width: 0, height: 0 }, desktop)); // display: none
assert.ok(!usable({ left: -280, top: 10, width: 260, height: 30 }, phone)); // the closed phone menu, off the screen
assert.ok(!usable({ left: 400, top: 10, width: 50, height: 30 }, phone));
assert.ok(usable({ left: 10, top: 2000, width: 100, height: 30 }, desktop));
assert.ok(offScreenVertically({ left: 10, top: 2000, width: 100, height: 30 }, desktop));
assert.ok(!offScreenVertically({ left: 10, top: 20, width: 100, height: 30 }, desktop));

const steps = [
  { id: "welcome", targets: [] },
  { id: "home", targets: ["nav-home", "menu"] },
  { id: "search", targets: ["search"] },
  { id: "item", targets: ["recent"], centeredFallback: true },
  { id: "dump", targets: ["nav-dump", "menu"] },
  { id: "again", targets: ["tour-help", "menu"] },
];
// desktop, an administrator: every target is there
const all = rects({
  "nav-home": { left: 8, top: 100, width: 240, height: 36 }, menu: { left: 8, top: 8, width: 0, height: 0 },
  search: { left: 280, top: 20, width: 800, height: 40 }, recent: { left: 280, top: 300, width: 900, height: 260 },
  "nav-dump": { left: 8, top: 400, width: 240, height: 36 }, "tour-help": { left: 200, top: 760, width: 32, height: 32 },
});
assert.equal(pickTarget(steps[1], all, desktop), "nav-home");
assert.deepEqual(resolve(steps, 0, 1, all, desktop), { index: 0, target: null }); // the welcome card, in the middle
assert.deepEqual(resolve(steps, 1, 1, all, desktop), { index: 1, target: "nav-home" });
assert.equal(resolve(steps, 6, 1, all, desktop), null); // past the end: the tour ends
assert.deepEqual(position(steps, 2, all, desktop), { n: 3, of: 6 });

// a user who is not an administrator (no Dump link), nothing added yet (no shelf): Dump skipped, the item card in
// the middle
const user = rects({ "nav-home": { left: 8, top: 100, width: 240, height: 36 }, search: { left: 280, top: 20, width: 800, height: 40 },
  "tour-help": { left: 200, top: 760, width: 32, height: 32 } });
assert.deepEqual(resolve(steps, 3, 1, user, desktop), { index: 3, target: null });
assert.deepEqual(resolve(steps, 4, 1, user, desktop), { index: 5, target: "tour-help" });
assert.deepEqual(resolve(steps, 4, -1, user, desktop), { index: 3, target: null }); // Back skips it too
assert.ok(!showable(steps[4], user, desktop));
assert.deepEqual(position(steps, 5, user, desktop), { n: 5, of: 5 });

// a phone: the sidebar is off the screen, the menu button stands in for its links; the search stays itself
const mobile = rects({
  "nav-home": { left: -280, top: 100, width: 240, height: 36 }, "nav-dump": { left: -280, top: 400, width: 240, height: 36 },
  "tour-help": { left: -100, top: 760, width: 32, height: 32 }, menu: { left: 8, top: 8, width: 40, height: 40 },
  search: { left: 16, top: 70, width: 358, height: 40 },
});
assert.equal(pickTarget(steps[1], mobile, phone), "menu");
assert.equal(pickTarget(steps[4], mobile, phone), "menu");
assert.equal(pickTarget(steps[2], mobile, phone), "search");
assert.deepEqual(resolve(steps, 5, 1, mobile, phone), { index: 5, target: "menu" });
// a user who is not an administrator on a phone: no Dump link at all, so the menu button does not stand in for it
const mobileUser = rects({
  "nav-home": { left: -280, top: 100, width: 240, height: 36 }, "tour-help": { left: -100, top: 760, width: 32, height: 32 },
  menu: { left: 8, top: 8, width: 40, height: 40 }, search: { left: 16, top: 70, width: 358, height: 40 },
});
assert.equal(pickTarget(steps[4], mobileUser, phone), null);
assert.deepEqual(resolve(steps, 4, 1, mobileUser, phone), { index: 5, target: "menu" });
assert.equal(position(steps, 5, mobileUser, phone).of, 5);
// nothing usable and no middle fallback: skipped; none left at all: null (Back stays)
assert.equal(resolve([{ id: "x", targets: ["nope"] }], 0, 1, rects({}), desktop), null);
assert.equal(resolve(steps, -1, -1, all, desktop), null);

// the card always inside the screen with a margin
const inside = (p, card, vp) => p.left >= MARGIN - 0.01 && p.top >= MARGIN - 0.01 && p.left + p.width <= vp.width - MARGIN + 0.01
  && p.top + card.height <= vp.height - MARGIN + 0.01;
const card = { width: 360, height: 180 };
for (const [target, vp] of [
  [null, desktop], [{ left: 8, top: 100, width: 240, height: 36 }, desktop], [{ left: 280, top: 20, width: 800, height: 40 }, desktop],
  [{ left: 280, top: 700, width: 800, height: 60 }, desktop], [{ left: 8, top: 8, width: 40, height: 40 }, phone],
  [{ left: 16, top: 780, width: 358, height: 40 }, phone], [{ left: 200, top: 760, width: 32, height: 32 }, desktop], [null, phone],
]) {
  const p = placeCard(target, card, vp);
  assert.ok(inside(p, card, vp), JSON.stringify({ target, vp, p }));
}
assert.equal(placeCard(null, card, desktop).mode, "center");
assert.equal(placeCard({ left: 8, top: 100, width: 240, height: 36 }, card, desktop).mode, "right"); // next to the sidebar
assert.equal(placeCard({ left: 280, top: 20, width: 800, height: 40 }, card, desktop).mode, "below");
assert.equal(placeCard({ left: 280, top: 700, width: 800, height: 60 }, card, desktop).mode, "above"); // no room below
assert.ok(phone.width < NARROW);
const docked = placeCard({ left: 8, top: 8, width: 40, height: 40 }, card, phone);
assert.equal(docked.mode, "dock");
assert.equal(docked.width, phone.width - 2 * MARGIN); // full width on a phone
assert.ok(docked.top > phone.height / 2); // the target is high: the card at the bottom
assert.ok(placeCard({ left: 16, top: 780, width: 358, height: 40 }, card, phone).top < phone.height / 2); // and the other way

// the highlight is cut to the screen
assert.deepEqual(spotlight({ left: 2, top: 2, width: 40, height: 40 }, desktop), { left: 0, top: 0, width: 48, height: 48 });
assert.deepEqual(spotlight({ left: 1250, top: 780, width: 40, height: 40 }, desktop), { left: 1244, top: 774, width: 36, height: 26 });
assert.equal(doneKey(7), "rl-tour:7");

// the steps of the component point at elements that exist in the UI (data-tour, never classes or texts)
const src = (p) => readFileSync(new URL(`../src/${p}`, import.meta.url), "utf8");
const tour = src("components/Tour.tsx");
const names = new Set([...tour.matchAll(/targets: \[([^\]]*)\]/g)].flatMap((m) => [...m[1].matchAll(/"([^"]+)"/g)].map((x) => x[1])));
const ui = ["components/Layout.tsx", "components/ExternalSearch.tsx", "pages/HomePage.tsx"].map(src).join("\n");
for (const name of names) assert.ok(ui.includes(`data-tour="${name}"`) || ui.includes(`"${name}"`), name);
assert.ok(names.size >= 6);
const stepCount = [...tour.matchAll(/\{ id: "/g)].length;
assert.ok(stepCount >= 5 && stepCount <= 8, String(stepCount));
console.log("tour: ok");
