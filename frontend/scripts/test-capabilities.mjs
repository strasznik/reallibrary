// checks src/capabilities.ts (actions that need an AI provider, a ComicVine key or a Whisper server).
// Run: node scripts/test-capabilities.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { availability, SETUP_HINT, SETUP_LINK } from "../src/capabilities.ts";

const usable = { show: true, disabled: false, hint: "", to: null };

// set up: everyone sees the action, nothing switched off (an install with every service loses nothing)
const all = { features: { ai: true, comicvine: true, subtitles: true } };
for (const cap of ["ai", "comicvine", "subtitles"]) {
  assert.deepEqual(availability(cap, all, true), usable);
  assert.deepEqual(availability(cap, all, false), usable);
}

// not set up: hidden for users, switched off for admins with the hint and the place to set it up
const none = { features: { ai: false, comicvine: false, subtitles: false } };
for (const cap of ["ai", "comicvine", "subtitles"]) {
  assert.equal(availability(cap, none, false).show, false);
  const admin = availability(cap, none, true);
  assert.equal(admin.show, true);
  assert.equal(admin.disabled, true);
  assert.equal(admin.hint, SETUP_HINT[cap]);
  assert.equal(admin.to, SETUP_LINK[cap]);
}
assert.match(SETUP_HINT.ai, /Metadata and AI/);
assert.match(SETUP_HINT.comicvine, /ComicVine/);
assert.match(SETUP_HINT.subtitles, /Whisper/);
assert.equal(SETUP_LINK.ai, "/admin/metadata#ai");
assert.equal(SETUP_LINK.subtitles, "/admin/libraries#whisper");

// the hint is translated by the caller's t
assert.equal(availability("ai", none, true, (s) => `PL:${s}`).hint, `PL:${SETUP_HINT.ai}`);

// one service missing leaves the others alone
const mixed = { features: { ai: false, comicvine: true, subtitles: true } };
assert.equal(availability("ai", mixed, false).show, false);
assert.deepEqual(availability("comicvine", mixed, false), usable);

// a status not loaded yet, a signed-out status or an older server that does not say: nothing is hidden
for (const status of [undefined, null, {}, { features: {} }, { features: null }, { features: { comicvine: true } }]) {
  assert.deepEqual(availability("ai", status, false), usable);
  assert.deepEqual(availability("ai", status, true), usable);
}

console.log("capabilities: ok");
