// Checks src/watchStyles.ts (the Watch later list's style registry, the remembered pick, the small formatters).
// Run: node scripts/test-watch-styles.mjs
import assert from "node:assert/strict";
import {
  chosenStyle, DEFAULT_STYLE, duration, readStyle, shortAddress, styleById, styleKey, WATCH_STYLES, watchedShare,
  writeStyle,
} from "../src/watchStyles.ts";

// the registry: unique ids, the two styles of the first version, the server's names (services/watch_later.STYLES)
const ids = WATCH_STYLES.map((s) => s.id);
assert.equal(new Set(ids).size, ids.length);
assert.deepEqual(ids, ["study", "video"]);
assert.equal(DEFAULT_STYLE, "study");
assert.equal(styleById("video")?.grid, true);
assert.equal(styleById("study")?.grid, false);
assert.equal(styleById("cinema"), undefined);
for (const s of WATCH_STYLES) assert.ok(s.label && s.hint && s.icon, s.id);

// the choice: the user's pick, else the install's default, else the first
assert.equal(chosenStyle(null, "video").id, "video");
assert.equal(chosenStyle("study", "video").id, "study");
assert.equal(chosenStyle("gone-style", "video").id, "video");
assert.equal(chosenStyle(null, "unknown").id, "study");
assert.equal(chosenStyle(undefined, undefined).id, "study");

// remembered per user in this browser; picking the install's default forgets the pick
class Mem {
  constructor() { this.m = new Map(); }
  getItem(k) { return this.m.has(k) ? this.m.get(k) : null; }
  setItem(k, v) { this.m.set(k, String(v)); }
  removeItem(k) { this.m.delete(k); }
}
const mem = new Mem();
const key = styleKey(7);
assert.equal(key, "rl-watch-style:7");
assert.equal(readStyle(mem, key), null);
writeStyle(mem, key, "video", "study");
assert.equal(readStyle(mem, key), "video");
assert.equal(chosenStyle(readStyle(mem, key), "study").id, "video");
writeStyle(mem, key, "study", "study"); // back to the default: the setting decides again
assert.equal(readStyle(mem, key), null);
writeStyle(mem, key, "nonsense", "study");
assert.equal(readStyle(mem, key), null);
mem.setItem(key, "removed-style"); // a style that no longer exists
assert.equal(readStyle(mem, key), null);
// storage that throws (a private window): nothing breaks
const broken = { getItem() { throw new Error("x"); }, setItem() { throw new Error("x"); }, removeItem() { throw new Error("x"); } };
assert.equal(readStyle(broken, key), null);
writeStyle(broken, key, "video", "study");
assert.equal(readStyle(undefined, key), null);

// formatters
assert.equal(duration(0), "");
assert.equal(duration(65), "1:05");
assert.equal(duration(3723), "1:02:03");
assert.equal(duration(600.4), "10:00");
assert.equal(shortAddress("https://www.youtube.com/watch?v=Aa1Bb2Cc3Dd", "Aa1Bb2Cc3Dd"), "youtube.com · Aa1Bb2Cc3Dd");
assert.equal(shortAddress("not a url", "Aa1Bb2Cc3Dd"), "youtube.com · Aa1Bb2Cc3Dd");
assert.equal(watchedShare(30, 60), 0.5);
assert.equal(watchedShare(90, 60), 1);
assert.equal(watchedShare(30, 0), 0);

console.log("watchStyles: ok");
