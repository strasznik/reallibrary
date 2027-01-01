// checks src/lockScreen.ts (the audiobook player's title and keys on the lock screen). The player renders several times
// a second while it plays. Run: node scripts/test-lock-screen.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { LockScreen } from "../src/lockScreen.ts";

function browser(refused = []) {
  const seen = { metadata: [], handlers: new Map(), registrations: 0 };
  globalThis.MediaMetadata = class {
    constructor(init) {
      Object.assign(this, init);
    }
  };
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: { mediaSession: {
    set metadata(m) {
      seen.metadata.push(m.title);
    },
    setActionHandler(name, run) {
      if (refused.includes(name)) throw new TypeError(name);
      seen.registrations++;
      seen.handlers.set(name, run);
    },
  } } });
  return seen;
}
const info = (title) => ({ title, artist: "Ann Author", album: "Moon Tales", artwork: [{ src: "/cover/1" }] });

test("the title and the picture are handed over once, and again when they change", () => {
  const seen = browser();
  const lock = new LockScreen();
  for (let i = 0; i < 50; i++) lock.update(info("Chapter 1"), { play: () => undefined, pause: () => undefined });
  assert.deepEqual(seen.metadata, ["Chapter 1"]);
  assert.equal(seen.registrations, 2);
  lock.update(info("Chapter 2"), {});
  assert.deepEqual(seen.metadata, ["Chapter 1", "Chapter 2"]);
});

test("a key does what the newest render says", () => {
  const seen = browser();
  const lock = new LockScreen();
  const places = [];
  for (const at of [10, 20, 30]) lock.update(info("Chapter 1"), { seekforward: () => places.push(at + 30) });
  seen.handlers.get("seekforward")();
  assert.deepEqual(places, [60]);
});

test("a browser without an action, or without any of it, breaks nothing", () => {
  const seen = browser(["seekbackward"]);
  new LockScreen().update(info("Chapter 1"), { play: () => undefined, seekbackward: () => undefined });
  assert.deepEqual([...seen.handlers.keys()], ["play"]);
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: {} });
  new LockScreen().update(info("Chapter 1"), {});
});

test("the audiobook player leaves the session to it", () => {
  const source = readFileSync(new URL("../src/components/AudiobookPlayer.tsx", import.meta.url), "utf8");
  assert.ok(source.includes("lockScreen.current.update(") && !source.includes("mediaSession"));
});
