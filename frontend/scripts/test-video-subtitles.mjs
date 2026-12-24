// checks src/videoSubtitles.ts (Whisper subtitles of video lessons, "+ New category…" and the AI's new
// category in the course pickers). Run: node scripts/test-video-subtitles.mjs
import assert from "node:assert/strict";

const v = await import("../src/videoSubtitles.ts");

// the "+ New category…" option is never a category name nor "no category"
assert.equal(v.isNewCategoryChoice(v.NEW_CATEGORY), true);
assert.equal(v.isNewCategoryChoice(""), false);
assert.equal(v.isNewCategoryChoice("Programowanie"), false);

// the list's own spelling, case / diacritics / spaces ignored (the server's pick)
assert.equal(v.onList(["Bazy danych", "IT"], "  bazy   DANYCH "), "Bazy danych");
assert.equal(v.onList(["Książki"], "ksiazki"), "Książki");
assert.equal(v.onList(["Łączność"], "lacznosc"), "Łączność");
assert.equal(v.onList(["IT"], "Sieci"), null);
assert.equal(v.onList(["IT"], "  "), null);

// create_category only for the AI's new name, still chosen and still not on the list
assert.equal(v.needsCreate(["IT"], "Machine learning", "Machine learning"), true);
assert.equal(v.needsCreate(["IT"], "IT", "Machine learning"), false); // the user picked another one
assert.equal(v.needsCreate(["IT", "Machine learning"], "Machine learning", "Machine learning"), false); // added meanwhile
assert.equal(v.needsCreate(["IT"], "", "Machine learning"), false);
assert.equal(v.needsCreate(["IT"], "IT", null), false);

// the skip hint: forced language = subtitles in it; automatic = any subtitles
assert.equal(v.hasSubtitlesFor([], ""), false);
assert.equal(v.hasSubtitlesFor([{ lang: "" }], ""), true);
assert.equal(v.hasSubtitlesFor([{ lang: "en" }], "pl"), false);
assert.equal(v.hasSubtitlesFor([{ lang: "PL" }], "pl"), true);

assert.equal(v.hasSubtitlesFor([{ lang: "en" }], "auto"), true); // automatic: any subtitles
assert.equal(v.hasSubtitlesFor([], "auto"), false);
assert.equal(v.hasSubtitlesFor([{ lang: "en.2" }], "en"), true); // a second English stream
assert.equal(v.hasSubtitlesFor([{ lang: "en-US", code: "en" }], "en"), true); // the server's reading of the label
assert.equal(v.hasSubtitlesFor([{ lang: "English", code: "en" }], "pl"), false);
assert.equal(v.hasSubtitlesFor([{ lang: "pt-BR", code: "" }], "pt-br"), true); // a label it cannot read stays as it is

// the language asked for each time (later correction): preselection, choices, the live counter
assert.equal(v.preselectLanguage("pl", "en"), "pl");
assert.equal(v.preselectLanguage(null, "EN"), "en");
assert.equal(v.preselectLanguage("", ""), "auto");
assert.equal(v.preselectLanguage(undefined, undefined), v.AUTO_LANGUAGE);
for (const code of ["pl", "en", "de", "fr", "es", "it", "uk", "ru", "ja", "cs", "sk", "nl", "pt"]) assert.ok(v.SUBTITLE_LANGUAGES.includes(code));
assert.deepEqual(v.languageChoices("pl"), v.SUBTITLE_LANGUAGES);
assert.deepEqual(v.languageChoices("auto"), v.SUBTITLE_LANGUAGES);
assert.deepEqual(v.languageChoices("hr").slice(-1), ["hr"]); // a course's other language stays selectable
const course = [{ subtitles: [] }, { subtitles: [{ lang: "pl" }] }, { subtitles: [{ lang: "en" }, { lang: "" }] }];
assert.equal(v.lessonsToDo(course, "pl", false), 2);
assert.equal(v.lessonsToDo(course, "en", false), 2);
assert.equal(v.lessonsToDo(course, "de", false), 3);
assert.equal(v.lessonsToDo(course, "auto", false), 1);
assert.equal(v.lessonsToDo(course, "auto", true), 3);

assert.equal(v.lessonsWithSubtitles([{ subtitles: [] }, { subtitles: [{ lang: "en" }] }, { subtitles: [{ lang: "" }, { lang: "pl" }] }]), 2);
assert.equal(v.subtitleLabel("en", "?"), "EN");
assert.equal(v.subtitleLabel("", "Subtitles"), "Subtitles");

assert.equal(v.jobShare(null), null);
assert.equal(v.jobShare({ status: "queued", progress: 0, total: 5 }), null);
assert.equal(v.jobShare({ status: "running", progress: 2, total: 8 }), 0.25);
assert.equal(v.jobShare({ status: "running", progress: 9, total: 8 }), 1);
assert.equal(v.jobShare({ status: "running", progress: 0, total: 0 }), null);

// what the file holds (from a job's probe)
assert.equal(v.embeddedKind(null), null);
assert.equal(v.embeddedKind(undefined), null);
assert.equal(v.embeddedKind({ text: [], bitmap: 0 }), null);
assert.equal(v.embeddedKind({ text: ["en"], bitmap: 1 }), "text");
assert.equal(v.embeddedKind({ text: [], bitmap: 2 }), "bitmap");

console.log("video subtitles: ok");
