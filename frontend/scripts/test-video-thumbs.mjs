// checks src/videoThumbs.ts (frame covers and lesson thumbnails of video courses).
// Run: node scripts/test-video-thumbs.mjs
import assert from "node:assert/strict";

const v = await import("../src/videoThumbs.ts");

// the course's own choice wins; "as in the settings" follows the admin default; frame when nothing is known
assert.equal(v.effectiveCoverMode("name", "frame"), "name");
assert.equal(v.effectiveCoverMode("frame", "name"), "frame");
assert.equal(v.effectiveCoverMode("", "name"), "name");
assert.equal(v.effectiveCoverMode(null, "frame"), "frame");
assert.equal(v.effectiveCoverMode(undefined, undefined), "frame");

// Save sends cover_mode only when it changed ("" = back to the settings, unlocks)
assert.equal(v.coverModeChanged("", null), false);
assert.equal(v.coverModeChanged("frame", null), true);
assert.equal(v.coverModeChanged("", "name"), true);
assert.equal(v.coverModeChanged("name", "name"), false);

// a folder picture wins over both
assert.match(v.coverHint("folder", "frame"), /always wins/);
assert.match(v.coverHint("folder", "name"), /always wins/);
assert.match(v.coverHint("placeholder", "frame"), /first lesson/);
assert.match(v.coverHint("placeholder", "name"), /title and author/);

console.log("video thumbs: ok");
