// checks src/userScroll.ts (which scrolling of the vertical reader is the user's). Run: node scripts/test-user-scroll.mjs
import assert from "node:assert/strict";
import test from "node:test";
import { RUNS_ON_MS, UserScroll } from "../src/userScroll.ts";

test("nobody touched the page: its scrolling is the layout's", () => {
  assert.equal(new UserScroll().scrolled(5), false);
});

test("a flick runs on for as long as it moves", () => {
  const s = new UserScroll();
  s.input(1000);
  for (let at = 1016; at < 4000; at += 16) assert.equal(s.scrolled(at), true);
  assert.equal(s.scrolled(4000 + RUNS_ON_MS + 20), false); // it had stopped
  assert.equal(s.scrolled(4000 + RUNS_ON_MS + 40), false); // and a layout's scroll starts nothing
});

test("a held scrollbar counts through its pauses, until it is let go", () => {
  const s = new UserScroll();
  s.hold(true, 0);
  assert.equal(s.scrolled(10_000), true);
  s.hold(false, 10_100);
  assert.equal(s.scrolled(10_200), true);
  assert.equal(s.scrolled(20_000), false);
  s.hold(false, 20_100); // the mouse only passes over the page
  assert.equal(s.scrolled(20_110), false);
});
