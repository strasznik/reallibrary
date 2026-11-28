// checks src/videoYoutube.ts ("Find on YouTube and download subtitles" for video lessons).
// Run: node scripts/test-video-youtube.mjs
import assert from "node:assert/strict";

const y = await import("../src/videoYoutube.ts");

const lesson = (over = {}) => ({ idx: 0, key: "k0", title: "Intro", duration_s: 30, name: "01 Intro.mp4", name_id: null, match: null, ...over });
const hit = (id, duration_s, extra = {}) => ({ id, title: `T ${id}`, channel: "C", duration_s, thumbnail: `https://i.ytimg.com/vi/${id}/mqdefault.jpg`, ...extra });

// first state, before any request: remembered = ticked, declined = unticked, an id in the name waits for its check
const remembered = y.initialRow(lesson({ match: { id: "Ab3_dEf-9Gh", title: "V", channel: "C", duration_s: 30, source: "search", thumbnail: "t", url: "u", confirmed_at: null } }));
assert.equal(remembered.checked, true);
assert.equal(remembered.choice, "Ab3_dEf-9Gh");
assert.equal(remembered.state, "remembered");
assert.equal(y.needsLookup(remembered), false);
const declined = y.initialRow(lesson({ match: { id: null, title: "", channel: "", duration_s: 0, source: "search", thumbnail: null, url: null, confirmed_at: null } }));
assert.equal(declined.checked, false);
assert.equal(declined.choice, "");
assert.equal(y.needsLookup(declined), false);
const named = y.initialRow(lesson({ name_id: { id: "jNQXAC9IVRw", form: "bracket", thumbnail: "t", url: "u" } }));
assert.equal(named.state, "name");
assert.equal(named.checked, false); // nothing is ticked before YouTube's length confirmed it
assert.equal(y.needsLookup(named), true);
const fresh = y.initialRow(lesson());
assert.equal(fresh.state, "new");
assert.equal(y.needsLookup(fresh), true);

// after a lookup: the preselected hit is chosen and ticked; without one the hits are offered, unticked
const found = y.rowAfterLookup(fresh, { results: [hit("Ab3_dEf-9Gh", 30.4, { diff_s: 0.4 }), hit("Zz9yYxXwW1v", 300, { diff_s: 270 })], preselect: "Ab3_dEf-9Gh", name_id: null, name_error: null, queries: ["q"] });
assert.equal(found.checked, true);
assert.equal(found.state, "found");
assert.equal(y.needsLookup(found), false);
const fromName = y.rowAfterLookup(named, { results: [hit("jNQXAC9IVRw", 30, { from_name: true, diff_s: 0 })], preselect: "jNQXAC9IVRw", name_id: { id: "jNQXAC9IVRw", form: "bracket", confirmed: true }, name_error: null, queries: [] });
assert.equal(fromName.state, "name");
assert.equal(fromName.checked, true);
const unsure = y.rowAfterLookup(fresh, { results: [hit("Zz9yYxXwW1v", 300, { diff_s: 270 })], preselect: null, name_id: null, name_error: null, queries: ["q"] });
assert.equal(unsure.checked, false);
assert.equal(unsure.choice, null);
assert.equal(unsure.state, "unsure");
assert.equal(y.rowAfterLookup(fresh, { results: [], preselect: null, name_id: null, name_error: null, queries: ["q"] }).state, "nothing");

// the user's pick: a video ticks the row, "no YouTube video" unticks it
assert.equal(y.chooseHit(unsure, "Zz9yYxXwW1v").checked, true);
assert.equal(y.chooseHit(found, "").checked, false);
assert.equal(y.chooseHit(found, "").state, "declined"); // the row then reads "No YouTube video (your choice)"
assert.equal(y.chooseHit(unsure, "Zz9yYxXwW1v").state, "picked"); // "Your choice", not "length matches"

// "Download" sends the ticked rows with a video: new hits with their facts, remembered ones by the lesson only
const rows = [found, unsure, remembered, y.chooseHit(found, ""), fromName];
assert.deepEqual(y.downloadRows(rows), [
  { idx: 0, key: "k0", video_id: "Ab3_dEf-9Gh", title: "T Ab3_dEf-9Gh", channel: "C", duration_s: 30.4, source: "search" },
  { idx: 0, key: "k0" },
  { idx: 0, key: "k0", video_id: "jNQXAC9IVRw", title: "T jNQXAC9IVRw", channel: "C", duration_s: 30, source: "name" },
]);
// a remembered row changed to another hit is sent with the new video
const changed = y.chooseHit({ ...remembered, results: [...remembered.results, hit("Qq1rRsStT2u", 31)] }, "Qq1rRsStT2u");
assert.equal(y.downloadRows([changed])[0].video_id, "Qq1rRsStT2u");

// lengths
const clock = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
assert.equal(y.lengthText(31.5, 1.5, clock), "0:31 (±1.5 s)");
assert.equal(y.lengthText(300, 270, clock), "5:00 (±270 s)");
assert.equal(y.lengthText(300, null, clock), "5:00");
assert.equal(y.lengthText(0, null, clock), "");
assert.equal(y.closeLength(2), true);
assert.equal(y.closeLength(2.1), false);
assert.equal(y.closeLength(null), false);

// "YT auto" on automatic captions, nothing on the others
assert.equal(y.trackName("angielski", { yt_auto: true }), "angielski · YT auto");
assert.equal(y.trackName("angielski", { yt_auto: false }), "angielski");
assert.equal(y.trackName("angielski", {}), "angielski");
// a YouTube translation: its own label, in the UI language
assert.equal(y.trackName("polski", { yt_translated: true }, "YT tłumaczenie"), "polski · YT tłumaczenie");
assert.equal(y.trackName("polski", { yt_translated: true }), "polski · YT translation");
assert.equal(y.requestLanguage(""), "auto");
assert.equal(y.requestLanguage(y.YT_ALL), "all");
assert.equal(y.requestLanguage("PL"), "pl");

console.log("videoYoutube: ok");

// 0.90: "No YouTube video for this lesson" in the course dialog is saved at once; nothing to save for a video or a
// lesson already declined
assert.deepEqual(y.declineBody(fresh, ""), { idx: fresh.lesson.idx, key: fresh.lesson.key, video_id: "" });
assert.deepEqual(y.declineBody(remembered, ""), { idx: remembered.lesson.idx, key: remembered.lesson.key, video_id: "" });
assert.equal(y.declineBody(declined, ""), null);
assert.equal(y.declineBody(fresh, "Zz9yYxXwW1v"), null);
console.log("videoYoutube: decline saved ok");
