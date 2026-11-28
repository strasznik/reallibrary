// checks src/lists.ts (the read-later queue and favourites: groups, links, the Continue label).
// Run: node scripts/test-lists.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { continueKey, continueLink, groupOf, itemPage, LIST_GROUPS, GROUP_LABELS, started } from "../src/lists.ts";

const comic = (kind, progress = null) => ({ id: 7, library_kind: kind, progress });
const series = (read, inProgress = false) => ({ id: 3, read_count: read, in_progress: inProgress, count: 5 });

// a comic row splits into books and comics; the rest are their kind
assert.equal(groupOf({ kind: "comic", id: 7, comic: comic("book") }), "book");
assert.equal(groupOf({ kind: "comic", id: 7, comic: comic("manga") }), "comic");
assert.equal(groupOf({ kind: "series", id: 3 }), "series");
assert.deepEqual(LIST_GROUPS.filter((g) => !GROUP_LABELS[g]), []);

// pages and where Continue goes
assert.equal(itemPage({ kind: "video", id: 4 }), "/video/4");
assert.equal(continueLink({ kind: "series", id: 3, next: { id: 11 } }), "/read/11");
assert.equal(continueLink({ kind: "series", id: 3, next: null }), "/series/3");
assert.equal(continueLink({ kind: "comic", id: 7 }), "/read/7");
assert.equal(continueLink({ kind: "audiobook", id: 9 }), "/audiobook/9");

// the label follows whether it was begun
assert.equal(continueKey({ kind: "comic", id: 7, comic: comic("book") }), "Start reading");
assert.equal(continueKey({ kind: "comic", id: 7, comic: comic("book", { page: 0, completed: false, percentage: 0.2 }) }), "Continue");
assert.equal(continueKey({ kind: "series", id: 3, series: series(0) }), "Start reading");
assert.equal(continueKey({ kind: "series", id: 3, series: series(2) }), "Continue");
assert.equal(continueKey({ kind: "series", id: 3, series: series(5), again: true }), "Read again");
assert.equal(continueKey({ kind: "audiobook", id: 9, audiobook: { progress: { elapsed: 0 } } }), "Listen");
assert.equal(continueKey({ kind: "audiobook", id: 9, audiobook: { progress: { elapsed: 12 } } }), "Continue listening");
assert.equal(continueKey({ kind: "video", id: 4, video: { progress: null } }), "Watch");
assert.equal(continueKey({ kind: "video", id: 4, video: { progress: { done: 1, total: 3 } } }), "Continue watching");
assert.equal(started({ kind: "comic", id: 7, comic: comic("comic", { page: 3, completed: false }) }), true);

console.log("lists: ok");
