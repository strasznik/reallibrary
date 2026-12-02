// Checks src/watchLater.ts (which YouTube addresses the Watch later forms take; the bookmarklet's choice).
// Run: node scripts/test-watch-later.mjs
import assert from "node:assert/strict";
import { offersWatchLater, pageTitle, qualityLabel, youtubeLink } from "../src/watchLater.ts";

const ID = "Aa1Bb2Cc3Dd";
for (const url of [`https://www.youtube.com/watch?v=${ID}`, `https://youtube.com/watch?feature=x&v=${ID}`,
  `http://m.youtube.com/watch?v=${ID}`, `https://youtu.be/${ID}?si=x`, `https://www.youtube.com/shorts/${ID}`,
  `https://www.youtube.com/live/${ID}/`]) {
  assert.deepEqual(youtubeLink(url), { kind: "video", id: ID, playlist: false }, url);
}
assert.deepEqual(youtubeLink(`https://www.youtube.com/watch?v=${ID}&list=PLx`), { kind: "video", id: ID, playlist: true });
assert.equal(youtubeLink("https://www.youtube.com/playlist?list=PLx").kind, "playlist");
assert.equal(youtubeLink("https://www.youtube.com/@someone").kind, "channel");
assert.equal(youtubeLink("https://www.youtube.com/channel/UCabc").kind, "channel");
for (const url of [`https://music.youtube.com/watch?v=${ID}`, `https://example.com/?u=//youtube.com/watch?v=${ID}`,
  `https://www.youtube.com.evil.example/watch?v=${ID}`, `https://user:pw@www.youtube.com/watch?v=${ID}`,
  `ftp://www.youtube.com/watch?v=${ID}`, "https://www.youtube.com/watch?v=short", ID, "", "https://vimeo.com/1"]) {
  assert.equal(youtubeLink(url).kind, "other", url);
}
// the bookmarklet's window offers Watch later only for a video, with a library, to an administrator
assert.equal(offersWatchLater(`https://youtu.be/${ID}`, true, true), true);
assert.equal(offersWatchLater(`https://youtu.be/${ID}`, false, true), false);
assert.equal(offersWatchLater(`https://youtu.be/${ID}`, true, false), false);
assert.equal(offersWatchLater("https://www.youtube.com/playlist?list=PLx", true, true), false);
assert.equal(offersWatchLater("https://example.com/article", true, true), false);
assert.equal(qualityLabel(1080), "1080p (Full HD)");
assert.equal(qualityLabel(480), "480p");
assert.equal(pageTitle("(3) How Tide Clocks Work - YouTube"), "How Tide Clocks Work");
assert.equal(pageTitle("Plain"), "Plain");
console.log("watchLater: ok");
