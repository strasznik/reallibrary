// checks src/libraryMode.ts (in-place libraries: capabilities by library, the remove label, the change detection
// lines). Run: node scripts/test-library-mode.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { capsOf, DETECTION_LABELS, DETECTION_SETTINGS, detectionText, HIDE_NOTE, IN_PLACE_REASON, isInPlace, MANAGED, removeLabel } from "../src/libraryMode.ts";
import { pl } from "../src/locales/pl.ts";

const inPlace = { ...MANAGED, mode: "in_place", can_add_files: false, can_move_files: false, can_rewrite_files: false,
  can_trash_files: false, remove_hides: true, dump_target: false, sidecars: false, extras_in_data: true };
const libs = [{ id: 1, mode: "managed", capabilities: MANAGED }, { id: 2, mode: "in_place", capabilities: inPlace }, { id: 3 }];

// an item's library decides; an unknown library or an older server without capabilities: everything, as before
assert.equal(capsOf(libs, 2), inPlace);
assert.equal(capsOf(libs, 1), MANAGED);
assert.equal(capsOf(libs, 3), MANAGED);
assert.equal(capsOf(undefined, 2), MANAGED);
assert.equal(capsOf(libs, null), MANAGED);
assert.ok(isInPlace(inPlace) && !isInPlace(MANAGED) && !isInPlace(undefined));
assert.equal(removeLabel(inPlace), "Hide");
assert.equal(removeLabel(MANAGED), "Move to trash");

// the detection line: method and reason in words, every text translated
const lines = [
  detectionText({ setting: "auto", method: "events", reason: "local", fstype: "ext4", checked_at: null }),
  detectionText({ setting: "events", method: "events", reason: "chosen", fstype: null, checked_at: null }),
  detectionText({ setting: "auto", method: "scheduled", reason: "network", fstype: "nfs4", checked_at: null, every_hours: 6 }),
  detectionText({ setting: "auto", method: "scheduled", reason: "fuse", fstype: "fuse.mergerfs", checked_at: null, every_hours: 6 }),
  detectionText({ setting: "auto", method: "scheduled", reason: "unknown", fstype: null, checked_at: null, every_hours: 12 }),
  detectionText({ setting: "auto", method: "scheduled", reason: "watch_off", fstype: "ext4", checked_at: null, every_hours: 6 }),
  detectionText({ setting: "scheduled", method: "scheduled", reason: "chosen", fstype: null, checked_at: null, every_hours: 6 }),
  detectionText({ setting: "manual", method: "manual", reason: "chosen", fstype: null, checked_at: null }),
  detectionText({ setting: "events", method: "manual", reason: "watch_off", fstype: null, checked_at: null }),
];
assert.equal(lines[0].params.fs, "ext4");
assert.match(lines[2].text, /network share/);
assert.equal(lines[2].params.fs, "nfs4");
assert.equal(lines[4].params.hours, 12);
assert.equal(lines[4].params.fs, "?");
assert.match(lines[8].text, /folder watching/);
assert.deepEqual(detectionText(undefined), { text: "", params: {} });
for (const { text } of lines) assert.ok(pl[text], `Polish entry missing: ${text}`);
for (const s of DETECTION_SETTINGS) assert.ok(pl[DETECTION_LABELS[s]], `Polish entry missing: ${DETECTION_LABELS[s]}`);
for (const text of [HIDE_NOTE, ...Object.values(IN_PLACE_REASON), "Hide", "Move to trash"]) assert.ok(pl[text], `Polish entry missing: ${text}`);
console.log("library mode: ok");
