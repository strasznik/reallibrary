// Checks src/libraryMove.ts (Admin -> Libraries -> Move: progress, headline, waiting time, problem counts).
// Run: node scripts/test-library-move.mjs (Node 24 runs the TypeScript modules directly: types are stripped.)
import assert from "node:assert/strict";
import { contentWarning, etaLabel, guardAsk, moveHeadline, moveProgress, offersGuardList, otherOpenMove, problemCount, startBlocked, stateFiles, vanishedLines } from "../src/libraryMove.ts";

const fill = (text, params) => text.replace(/\{(\w+)\}/g, (m, k) => (params?.[k] != null ? String(params[k]) : m));
const en = (text, params) => fill(text, params);

// live numbers of a running copy win; the fraction follows bytes, not files
const live = { files_done: 3, files_total: 10, bytes_done: 750, bytes_total: 1000, current: "a/b.cbz", speed: 50, eta_s: 5 };
const p = moveProgress({ live, counts: {} });
assert.equal(p.fraction, 0.75);
assert.equal(p.filesDone, 3);
assert.equal(p.current, "a/b.cbz");
assert.equal(p.etaS, 5);

// without a job: the stored counts, entries that left the library ("gone", "kept") left out
const stored = moveProgress({
  live: null,
  counts: { done: { files: 2, bytes: 200 }, pending: { files: 2, bytes: 600 }, gone: { files: 5, bytes: 9999 }, kept: { files: 3, bytes: 7777 } },
});
assert.equal(stored.filesTotal, 4);
assert.equal(stored.bytesTotal, 800);
assert.equal(stored.fraction, 0.25);
assert.equal(moveProgress({ live: null, counts: {} }).fraction, null);
// an empty library: no division by zero
assert.equal(moveProgress({ live: { ...live, bytes_total: 0, files_total: 0, files_done: 0 }, counts: {} }).fraction, null);

assert.equal(moveHeadline({ status: "copying", busy: true, mode: "copy", message: null }, en), "Copying…");
// the removal of the partial copy reads every original again: the page says so while it runs
assert.match(moveHeadline({ status: "copying", busy: true, mode: "copy", message: null, live: { step: "cancel", files_done: 1, files_total: 3, bytes_done: 5, bytes_total: 9, current: "a", speed: 0, eta_s: null } }, en), /read again/);
assert.equal(
  moveHeadline({ status: "copying", busy: false, mode: "copy", message: "Stopped by you" }, en),
  "Unfinished copy: Stopped by you",
);
assert.equal(moveHeadline({ status: "switched", busy: false, mode: "copy", message: null }, en), "Moved. The old copy is still in the old folder");
assert.equal(moveHeadline({ status: "measuring", busy: false, mode: "copy", message: null }, en), "The measurement was cut off: measure again");

assert.equal(etaLabel(null, en), "");
assert.equal(etaLabel(42, en), "42 s");
assert.equal(etaLabel(600, en), "10 min");
assert.equal(etaLabel(2 * 3600 + 5 * 60, en), "2 h 05 min");

const counts = { failed: { files: 2, bytes: 1 }, missing: { files: 3, bytes: 0 }, different: { files: 1, bytes: 0 } };
assert.equal(stateFiles(counts, "missing", "different"), 4);
assert.equal(stateFiles(counts, "nothing"), 0);
assert.equal(problemCount({ mode: "copy", counts }), 2);
assert.equal(problemCount({ mode: "manual", counts }), 4);

// the final headline says what happened to the old copy
const done = { status: "done", busy: false, mode: "copy", message: null };
assert.equal(moveHeadline({ ...done, result: { removed: 7, left_files: 0 } }, en), "Moved. The old copy was removed");
assert.match(moveHeadline({ ...done, result: { removed: 7, left_files: 2 } }, en), /were not part of the move/);
assert.match(moveHeadline({ ...done, result: { kept_old: true } }, en), /You kept the old copy/);
assert.equal(moveHeadline({ ...done, mode: "manual", result: null }, en), "Moved: the library uses the new folder");
assert.equal(moveHeadline({ ...done, result: null }, en), "Moved: the library uses the new folder");

// one move at a time: another library's open move blocks Move; a switched one (old copy waiting) does not
const moves = [
  { library_id: 1, library: "Comics", status: "copying" },
  { library_id: 2, library: "Manga", status: "switched" },
];
assert.equal(otherOpenMove(moves, 2), "Comics");
assert.equal(otherOpenMove(moves, 1), null);
assert.equal(otherOpenMove([{ library_id: 2, library: "Manga", status: "switched" }], 1), null);

// a planned copy without "start" is blocked by its problems; a busy one is only measuring
assert.equal(startBlocked({ status: "planned", busy: false, actions: ["measure", "cancel"] }), true);
assert.equal(startBlocked({ status: "planned", busy: false, actions: ["start", "measure", "cancel"] }), false);
assert.equal(startBlocked({ status: "planned", busy: true, actions: [] }), false);
assert.equal(startBlocked({ status: "copying", busy: false, actions: ["continue"] }), false);

// a stop message with numbers inside goes through the server translator, a plain one through t
const server = (m) => (m.startsWith("Stopped: 3 of") ? "PL " + m : m);
assert.equal(
  moveHeadline({ status: "copying", busy: false, mode: "copy", message: "Stopped: 3 of 40 files are gone" }, en, server),
  "Unfinished copy: PL Stopped: 3 of 40 files are gone",
);

// the confirmation a stop asks for names the numbers the stop showed
const vanish = guardAsk({ kind: "vanish", count: 30, files: 200, first: "Bulk/a.bin", empty: false }, en);
assert.equal(vanish.label, "These files were removed on purpose");
assert.match(vanish.text, /^30 of 200 files are no longer in the library's folder \(first: Bulk\/a\.bin\)/);
const empty = guardAsk({ kind: "vanish", count: 7, files: 7, first: "a", empty: true }, en);
assert.match(empty.text, /^The library's folder is empty, but 7 files were measured in it/);
const known = guardAsk({ kind: "known", count: 2, files: null, first: "Hero 002.cbz", empty: null }, en);
assert.match(known.text, /^2 files the library lists are no longer in its folder \(first: Hero 002\.cbz\)/);
assert.match(known.text, /become missing files/);
const identity = guardAsk({ kind: "identity", count: null, files: null, first: null, empty: null }, en);
assert.equal(identity.label, "The folder is right");
assert.equal(identity.title, "Is this the right folder?");

// a vanish confirmation never says the copies go: they stay in the new folder
assert.match(vanish.text, /copies already made stay in the new folder/);
assert.doesNotMatch(vanish.text + empty.text, /removed too/);

// the report names files that left the library during the move
assert.deepEqual(vanishedLines(null, en), []);
assert.deepEqual(vanishedLines({ vanished: { kept: 0, gone: 0 } }, en), []);
assert.deepEqual(vanishedLines({ vanished: { kept: 19, gone: 2 } }, en), [
  { text: "19 files were no longer in the old folder during the move; their copies stay in the new folder", loud: false },
  { text: "2 files were no longer in the old folder during the move and are not in the new one", loud: false },
]);
// copies that may hold an older version, and kept copies that changed in the new folder, are their own loud lines
const mixed = vanishedLines({ vanished: { kept: 3, unsure: 1, damaged: 2, gone: 0 } }, en);
assert.deepEqual(
  mixed.map((l) => l.loud),
  [false, true, true],
);
assert.match(mixed[1].text, /^1 files left the old folder before their copies were verified against their last version: the new folder may hold an older version/);
assert.match(mixed[2].text, /^2 files left the old folder and the copies kept of them changed in the new folder \(switched as you confirmed\)/);
assert.match(mixed[0].text, /^3 files/); // the sound kept copies are not counted with the others

// a stop about kept copies that changed in the new folder: its own button and words
const damaged = guardAsk({ kind: "damaged", count: 2, files: null, first: "My notes/Note.md", empty: null }, en);
assert.equal(damaged.label, "Switch with these copies as they are");
assert.match(damaged.text, /^2 files left the library's folder during the move, and the copies kept of them in the new folder changed since they were written \(first: My notes\/Note\.md\)/);
assert.match(damaged.text, /never deletes them/);
// the full-list download only for a stop that carries its list (an older stop has none: the route answers 404)
assert.equal(offersGuardList({ listed: true }), true);
assert.equal(offersGuardList({ listed: false }), false);
assert.equal(offersGuardList({}), false);
assert.equal(offersGuardList(null), false);
// what really happens next: flagged missing at the switch, and a later scan shows the damaged file again
assert.match(damaged.text, /flagged missing at the switch/);
assert.match(damaged.text, /later library scan .* shows it as a normal item again/);
assert.equal(moveProgress({ live: null, counts: { done: { files: 2, bytes: 20 }, damaged: { files: 1, bytes: 5 } } }).filesTotal, 2);

// the manual mode's switch dialog: a compare that could not happen keeps the "names and sizes only" warning
assert.deepEqual(contentWarning(null), { kind: "sizes", n: 0 });
assert.deepEqual(contentWarning({ content_check: false, compared: 0 }), { kind: "sizes", n: 0 });
assert.deepEqual(contentWarning({ content_check: true, compared: 0, not_compared: 2 }), { kind: "partial", n: 2 });
assert.deepEqual(contentWarning({ content_check: true, compared: 5, not_compared: 0 }), { kind: "none", n: 0 });
assert.deepEqual(contentWarning({ content_check: true, compared: 5 }), { kind: "none", n: 0 }); // a result of an earlier build

console.log("library move: ok");
