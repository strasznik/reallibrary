// checks src/podcast.ts (episode order, the episode a podcast page opens on, which file plays, what is offered).
// Run: node scripts/test-podcast.mjs
import assert from "node:assert/strict";

const p = await import("../src/podcast.ts");

const ep = (idx, { audio = true, video = false, extracted = false, progress = null, duration_s = 100 } = {}) => ({
  idx, duration_s, extracted, progress,
  audio: audio ? { url: `a${idx}` } : null,
  video: video ? { url: `v${idx}` } : null,
});
const at = (position, completed, updated_at) => ({ position, completed, updated_at });

// newest first by default, oldest first on request; the input is not changed
const list = [ep(0), ep(1), ep(2)];
assert.deepEqual(p.shownOrder(list, false).map((e) => e.idx), [2, 1, 0]);
assert.deepEqual(p.shownOrder(list, true).map((e) => e.idx), [0, 1, 2]);
assert.deepEqual(list.map((e) => e.idx), [0, 1, 2]);

// the page opens on the episode heard last while it is unfinished
const shown = p.shownOrder([ep(0, { progress: at(50, false, "2024-01-02") }), ep(1, { progress: at(0, true, "2024-01-03") }), ep(2)], false);
assert.equal(p.startEpisode(shown).idx, 2); // the last one heard was finished: the newest unfinished
const shown2 = p.shownOrder([ep(0, { progress: at(50, false, "2024-01-05") }), ep(1, { progress: at(0, true, "2024-01-03") }), ep(2)], false);
assert.equal(p.startEpisode(shown2).idx, 0);
const allDone = p.shownOrder([ep(0, { progress: at(0, true, "x") }), ep(1, { progress: at(0, true, "y") })], false);
assert.equal(p.startEpisode(allDone).idx, 1); // everything heard: the first shown
assert.equal(p.startEpisode([]), null);

// which file plays
const both = ep(3, { audio: true, video: true });
assert.equal(p.pickMedia(both, null), "video");
assert.equal(p.pickMedia(both, "audio"), "audio");
assert.equal(p.pickMedia(ep(4, { audio: false, video: true }), "audio"), "video"); // no audio: its video
assert.equal(p.pickMedia(ep(5), "video"), "audio"); // no video: its audio

// what is offered
assert.equal(p.canExtract(ep(6, { audio: false, video: true })), true);
assert.equal(p.canExtract(both), false); // it has its audio already
assert.equal(p.canExtract(ep(7)), false);
assert.equal(p.canDeleteVideo(both), false); // the user's own audio file: never offered
assert.equal(p.canDeleteVideo({ ...both, extracted: true }), true);
assert.equal(p.canDeleteVideo({ ...ep(8, { audio: true }), extracted: true }), false); // the video is gone already
assert.equal(p.extractCount([ep(0, { audio: false, video: true }), both, ep(1)]), 1);

// next in the shown order
assert.equal(p.nextShown(shown, 2).idx, 1);
assert.equal(p.nextShown(shown, 0), null);
assert.equal(p.nextShown(shown, 9), null);

// where an episode starts
assert.equal(p.resumeAt(ep(0, { progress: at(40, false, "x") })), 40);
assert.equal(p.resumeAt(ep(0, { progress: at(97, false, "x") })), 0); // stopped in its last seconds
assert.equal(p.resumeAt(ep(0, { progress: at(40, true, "x") })), 0);
assert.equal(p.resumeAt(ep(0)), 0);

console.log("podcast: all checks passed");

// a saved position written into the cached podcast (only that episode changes)
const cached = { id: 1, episodes: [ep(0), ep(1)] };
const next = p.withProgress(cached, 1, () => ({ position: 12.5, completed: false, updated_at: "2024-05-01T10:00:00Z" }));
assert.equal(next.episodes[1].progress.position, 12.5);
assert.equal(next.episodes[0], cached.episodes[0]);
assert.equal(cached.episodes[1].progress, null);
console.log("podcast: cache checks passed");
