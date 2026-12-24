// checks src/videoCourse.ts (training videos: what the browser can play, where "Continue" starts, the
// player's keyboard shortcuts, chapter grouping, drop targets). Run: node scripts/test-video-course.mjs
import assert from "node:assert/strict";

const v = await import("../src/videoCourse.ts");

// Chrome-like: MP4 and WebM yes, Matroska and AVI not
const chrome = (type) => (/mp4|webm/.test(type) ? "probably" : "");
assert.equal(v.playable({ ext: ".mp4", mime: "video/mp4" }, chrome), "yes");
assert.equal(v.playable({ ext: ".webm", mime: "video/webm" }, chrome), "yes");
assert.equal(v.playable({ ext: ".mkv", mime: "video/x-matroska" }, chrome), "no");
assert.equal(v.playable({ ext: ".avi", mime: "video/x-msvideo" }, chrome), "no");
// FLV is a lesson played through "Open in VLC", even when an engine answers "maybe"
assert.equal(v.playable({ ext: ".flv", mime: "video/x-flv" }, chrome), "no");
assert.equal(v.playable({ ext: ".flv", mime: "video/x-flv" }, () => "maybe"), "no");
// MPEG program/transport streams and WMV always go to VLC; 3GP is asked
for (const [ext, mime] of [[".mpg", "video/mpeg"], [".mpeg", "video/mpeg"], [".vob", "video/mpeg"], [".wmv", "video/x-ms-wmv"],
  [".ts", "video/mp2t"], [".m2ts", "video/mp2t"], [".mts", "video/mp2t"]])
  assert.equal(v.playable({ ext, mime }, () => "probably"), "no", ext);
assert.equal(v.playable({ ext: ".3gp", mime: "video/3gpp" }, (t) => (t === "video/3gpp" ? "maybe" : "")), "yes");
assert.equal(v.playable({ ext: ".3gp", mime: "video/3gpp" }, chrome), "no");
// audio lessons play in the browser when it says so, else VLC
const chromeAudio = (type) => (/mp4|webm|mpeg|ogg|aac|flac|wav/.test(type) ? "probably" : "");
for (const ext of [".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".wav"]) assert.equal(v.playable({ ext, mime: "audio/x" }, chromeAudio), "yes", ext);
assert.equal(v.playable({ ext: ".flac", mime: "audio/flac" }, () => ""), "no");
assert.equal(v.playable({ ext: ".mov", mime: "video/quicktime" }, (t) => (t === "video/quicktime" ? "maybe" : "")), "yes");
assert.equal(v.playable({ ext: ".mkv", mime: "video/x-matroska" }, null), "yes"); // nothing to ask: let it try
assert.equal(v.playable({ ext: ".mkv", mime: "video/x-matroska" }, () => { throw new Error("x"); }), "no");

const lesson = (idx, chapter, progress = null, duration_s = 100) => ({ idx, chapter, ext: ".mp4", mime: "video/mp4", duration_s, progress });
const course = (lessons, last = null) => ({ lessons, progress: last === null ? null : { last_lesson: last } });

assert.deepEqual(v.startAt(course([lesson(0, 0), lesson(1, 0)])), { lesson: 0, position: 0 });
assert.deepEqual(v.startAt(course([lesson(0, 0, { position: 42, completed: false }), lesson(1, 0)], 0)), { lesson: 0, position: 42 });
// the last one watched was finished: the next unfinished lesson, from its start
assert.deepEqual(v.startAt(course([lesson(0, 0, { position: 99, completed: true }), lesson(1, 0, { position: 5, completed: true }), lesson(2, 1)], 0)),
  { lesson: 2, position: 0 });
// stopped within the last 5 s: from the start
assert.deepEqual(v.startAt(course([lesson(0, 0, { position: 97, completed: false })], 0)), { lesson: 0, position: 0 });
// the last lesson of the course was finished: it stays there
assert.deepEqual(v.startAt(course([lesson(0, 0, { position: 99, completed: true })], 0)), { lesson: 0, position: 0 });
assert.deepEqual(v.startAt(course([], null)), { lesson: 0, position: 0 });

const ls = [lesson(0, 0), lesson(1, 0), lesson(2, 1)];
assert.equal(v.neighbour(ls, 1, 1), 2);
assert.equal(v.neighbour(ls, 2, 1), null);
assert.equal(v.neighbour(ls, 0, -1), null);
assert.deepEqual(v.byChapter(ls, 2).map((g) => g.map((x) => x.idx)), [[0, 1], [2]]);
assert.equal(v.dropChapter({ idx: 0, folder: "" }), null);
assert.equal(v.dropChapter({ idx: 1, folder: "02 - Basics" }), 1);

assert.equal(v.keyAction({ key: " " }), "toggle");
assert.equal(v.keyAction({ key: "k" }), "toggle");
assert.equal(v.keyAction({ key: "ArrowLeft" }), "back");
assert.equal(v.keyAction({ key: "l" }), "forward");
assert.equal(v.keyAction({ key: "N", shiftKey: true }), "next");
assert.equal(v.keyAction({ key: "P", shiftKey: true }), "previous");
assert.equal(v.keyAction({ key: "f" }), "fullscreen");
assert.equal(v.keyAction({ key: "c" }), "captions");
assert.equal(v.keyAction({ key: ">" }), "faster");
assert.equal(v.keyAction({ key: " " }, true), null); // typing in a field
assert.equal(v.keyAction({ key: "f", ctrlKey: true }), null);
assert.equal(v.keyAction({ key: "x" }), null);

assert.equal(v.stepSpeed(1, 1), 1.25);
assert.equal(v.stepSpeed(2, 1), 2);
assert.equal(v.stepSpeed(0.75, -1), 0.75);
assert.equal(v.stepSpeed(1.1, 1), 1.25);

assert.equal(v.freeName("notes.pdf", new Set(["notes.pdf", "notes (2).pdf"])), "notes (3).pdf");
assert.equal(v.freeName("README", new Set(["README"])), "README (2)");
console.log("ok");

// the end-of-lesson card's "next lesson" offer; nothing after the course's last lesson
const offer = [lesson(0, 0), lesson(1, 0), lesson(2, 1)];
assert.deepEqual(v.nextOffer(offer, 0), { idx: 1, newChapter: false });
assert.deepEqual(v.nextOffer(offer, 1), { idx: 2, newChapter: true });
assert.equal(v.nextOffer(offer, 2), null);
assert.equal(v.nextOffer(offer, 9), null);
// played to its end but not marked: from the start when reopened (the server keeps the end position)
assert.equal(v.resumeFrom(lesson(0, 0, { position: 100, completed: false })), 0);
assert.equal(v.resumeFrom(lesson(0, 0, { position: 60, completed: false })), 60);
// a lesson trashed: the shown one is followed by its key; a gone one gives way to the one now at its place
const k = (idx, key) => ({ idx, key });
const before = [k(0, "a"), k(1, "b"), k(2, "c")];
assert.deepEqual(v.followLesson(before, [k(0, "a"), k(1, "c")], 2), k(1, "c"));
assert.deepEqual(v.followLesson(before, [k(0, "a"), k(1, "c")], 1), k(1, "c"));
assert.deepEqual(v.followLesson(before, [k(0, "a"), k(1, "b")], 2), k(1, "b"));
assert.equal(v.followLesson(before, [], 0), null);
console.log("video course: end-of-lesson offer and lesson follow ok");

// the manual lesson order moves within a chapter only
const L = (rel_path, chapter) => ({ rel_path, chapter });
const list = [L("a", 0), L("b", 0), L("c", 0), L("d", 1)];
assert.deepEqual(v.stepLesson(list, "b", -1).map((x) => x.rel_path), ["b", "a", "c", "d"]);
assert.equal(v.stepLesson(list, "a", -1), list);
assert.equal(v.stepLesson(list, "c", 1), list); // the next one is another chapter
assert.deepEqual(v.dropLesson(list, "c", "a").map((x) => x.rel_path), ["c", "a", "b", "d"]);
assert.deepEqual(v.dropLesson(list, "a", "c").map((x) => x.rel_path), ["b", "c", "a", "d"]);
assert.equal(v.dropLesson(list, "a", "d"), list);
console.log("video course: manual order ok");

// 0.90: the subtitles follow the language picked, not the track number of the first lesson
const S = (n, lang) => ({ n, lang });
assert.equal(v.subtitleTrack([S(0, "und"), S(1, "pl")], "pl"), "1");
assert.equal(v.subtitleTrack([S(0, "pl")], "pl"), "0"); // lesson 3 has only [pl]: still Polish, not "off"
assert.equal(v.subtitleTrack([S(0, "en"), S(1, "de")], "pl"), "0"); // no Polish track: the first one
assert.equal(v.subtitleTrack([S(0, "pl")], "off"), "off");
assert.equal(v.subtitleTrack([], "pl"), "off"); // none yet; a track that arrives later is picked up
assert.equal(v.subtitleTrack([S(0, "en")], null), "0"); // never picked: the first track
assert.equal(v.subtitleTrack([S(0, ""), S(1, "pl")], ""), "0"); // "" = the unnamed track
assert.equal(v.subtitleTrack([S(0, "pl"), S(1, "pl")], "pl", 1), "1"); // the second Polish track picked by hand
assert.equal(v.subtitleTrack([S(0, "pl")], "pl", 5), "0"); // a hand pick of another lesson's track is ignored
console.log("video course: subtitle language ok");

// 0.90: a progress save writes its answer into the cached course instead of fetching the whole course every 10 s
{
  const P = (position, completed, updated_at = "t0") => ({ position, completed, updated_at });
  const L = (idx, key, duration_s, progress = null) => ({ idx, key, duration_s, progress, title: `L${idx}` });
  const c = { duration_s: 100, progress: { done: 0 }, lessons: [L(0, "a", 100, P(5, false)), L(1, "b", 0)] };
  const one = v.patchProgress(c, { lesson: 0, key: "a", position: 42 }, { position: 42, completed: false, progress: { done: 0, last_lesson: 0 } }, "t1");
  assert.deepEqual(one.lessons[0].progress, P(42, false, "t1"));
  assert.equal(one.lessons[0].title, "L0");
  assert.equal(one.lessons[1], c.lessons[1]); // the other lessons are the same objects
  assert.deepEqual(one.progress, { done: 0, last_lesson: 0 });
  assert.deepEqual(c.lessons[0].progress, P(5, false)); // the cached object itself is not changed
  // the browser learned the length of a lesson the server did not know
  const two = v.patchProgress(c, { lesson: 1, key: "b", position: 3, duration: 30.12345 }, { position: 3, completed: false }, "t2");
  assert.equal(two.lessons[1].duration_s, 30.123);
  assert.equal(two.duration_s, 130.123);
  assert.deepEqual(two.progress, { done: 0 }); // no summary in the answer: kept
  // a later save already stored ("kept"): the server's values, the old time
  const kept = v.patchProgress(c, { lesson: 0, key: "a", position: 1 }, { kept: true, position: 50, completed: true }, "t3");
  assert.deepEqual(kept.lessons[0].progress, P(50, true, "t0"));
  // the server's time stamp counts, not this device's clock; on its way it keeps the one it started from
  const stamped = v.patchProgress(c, { lesson: 0, key: "a", position: 9 }, { position: 9, completed: false, updated_at: "s1" }, "t4");
  assert.deepEqual(stamped.lessons[0].progress, P(9, false, "s1"));
  const going = v.patchProgress(stamped, { lesson: 0, key: "a", position: 12 }, { position: 12, from: "s1" }, "t5");
  assert.deepEqual(going.lessons[0].progress, { ...P(12, false, "t5"), from: "s1" });
  assert.deepEqual(v.knownPlayed(going.lessons[0].progress), { place: { position: 12 }, stamp: "s1" });
  assert.deepEqual(v.knownPlayed({ position: 0, completed: true, updated_at: "s2" }), { place: null, stamp: "s2" }); // only ticked
  assert.deepEqual(v.knownPlayed(null), { place: null, stamp: "" });
  // the lesson's file changed under the page: no patch, the caller fetches the course
  assert.equal(v.patchProgress(c, { lesson: 0, key: "zzz", position: 1 }, { position: 1, completed: false }), null);
  assert.equal(v.patchProgress(c, { lesson: 7, position: 1 }, { position: 1, completed: false }), null);
  // when the whole course is fetched again
  assert.equal(v.refetchAfterSave("tick", 10 * 60_000), false);
  assert.equal(v.refetchAfterSave("end", 0), false);
  assert.equal(v.refetchAfterSave("pause", 30_000), false);
  assert.equal(v.refetchAfterSave("pause", v.REFETCH_AFTER_MS), true);
  assert.equal(v.refetchAfterSave("completed", 0), true);
  assert.equal(v.refetchAfterSave("lesson", 0), true);
  console.log("video course: progress written into the cache ok");
}

// 0.90: the Edit dialog sends only the texts that changed
{
  const course = { title: "Course", author: null, description: "About it" };
  assert.deepEqual(v.changedTexts({ title: "Course", author: "", description: "About it" }, course), {});
  assert.deepEqual(v.changedTexts({ title: " Course ", author: "  ", description: "About it\n" }, course), {}); // the server trims
  assert.deepEqual(v.changedTexts({ title: "New", author: "Ann", description: "" }, course), { title: "New", author: "Ann", description: "" });
  console.log("video course: Edit sends changes only ok");
}

// 0.90: "Continue here" marks the lesson Continue starts, only in an opened, unfinished course
{
  const ls3 = [lesson(0, 0, { position: 99, completed: true }), lesson(1, 0, { position: 30, completed: false }), lesson(2, 1)];
  assert.equal(v.resumeLesson({ lessons: ls3, progress: { last_lesson: 1 } }), 1);
  assert.equal(v.resumeLesson({ lessons: ls3, progress: { last_lesson: 0 } }), 1); // finished: the next unfinished one
  assert.equal(v.resumeLesson({ lessons: ls3, progress: null }), null); // never opened
  assert.equal(v.resumeLesson({ lessons: ls3, progress: { last_lesson: 1, completed: true } }), null); // all watched
  assert.equal(v.resumeLesson({ lessons: [], progress: { last_lesson: 0 } }), null);
  console.log("video course: continue here ok");
}

// shownTitle: the ordering prefix of lesson and chapter names is not shown
assert.equal(v.shownTitle("01 - The Great Train Robbery (1903)"), "The Great Train Robbery (1903)");
assert.equal(v.shownTitle("1 - The Lumière Brothers"), "The Lumière Brothers");
assert.equal(v.shownTitle("02. Intro"), "Intro");
assert.equal(v.shownTitle("3) Setup"), "Setup");
assert.equal(v.shownTitle("04_ Setup"), "Setup");
assert.equal(v.shownTitle("12 – Wrap-up"), "Wrap-up");
assert.equal(v.shownTitle("007"), "007"); // only a number: kept
assert.equal(v.shownTitle("01 - "), "01 - "); // nothing after the number: kept
assert.equal(v.shownTitle("2001 A Space Odyssey"), "2001 A Space Odyssey"); // a number of the title
assert.equal(v.shownTitle("1.5 Update"), "1.5 Update");
assert.equal(v.shownTitle("Lesson 1 - Basics"), "Lesson 1 - Basics");
assert.equal(v.shownTitle("1-2 Things"), "1-2 Things"); // no space after the separator: part of the title
assert.equal(v.shownTitle("Intro"), "Intro");
assert.equal(v.shownTitle(""), "");
assert.equal(v.shownTitle(null), null);
// lessonTitle: the user's own title is shown as typed, the one from the file's name without its ordering prefix
assert.equal(v.lessonTitle({ title: "02 - Setup" }), "Setup");
assert.equal(v.lessonTitle({ title: "02 - Setup", title_own: false }), "Setup");
assert.equal(v.lessonTitle({ title: "02 - Setup", title_own: true }), "02 - Setup");
console.log("video titles: ok");
