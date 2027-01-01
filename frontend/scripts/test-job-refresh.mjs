// 0.36: checks src/jobRefresh.ts (what a finished job refreshes). Run: node scripts/test-job-refresh.mjs
// (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { JOB_QUERIES, queriesFor, refreshAfterJobs } from "../src/jobRefresh.ts";

const verified = queriesFor(["verify_backup"]);
assert.ok(verified.has("backups") && verified.has("jobs") && !verified.has("comics"));
// a Dump job refreshes the Dump, not the library lists or the admin diagnostics
const dump = queriesFor(["dump_analyze"]);
assert.ok(dump.has("dump") && dump.has("dump-count"));
assert.ok(!dump.has("comics") && !dump.has("health") && !dump.has("auth"));
// a scan refreshes the libraries
const scan = queriesFor(["scan_paths"]);
for (const k of ["comics", "series", "series-detail", "home", "libraries", "dump"]) assert.ok(scan.has(k), k);
// also the kinds with pages of their own, found by the same scan
for (const type of ["scan", "scan_paths", "library_move"]) {
  const keys = queriesFor([type]);
  for (const k of ["audiobooks", "audiobook", "videos", "video", "podcasts", "podcast", "articles", "article", "watch-later",
    "dump-audiobooks", "dump-videos", "dump-podcasts"]) assert.ok(keys.has(k), `${type}: ${k}`);
}
assert.ok(!queriesFor(["metadata"]).has("audiobooks"));
// what is worked out from the library when it is opened: an open reading order, the magazines to join
for (const type of ["scan", "scan_paths", "metadata", "dump_apply", "trash_comics"]) {
  for (const k of ["reading-order", "reading-order-offer", "magazines-to-join"]) assert.ok(queriesFor([type]).has(k), `${type}: ${k}`);
}
// an unknown job type (or restore) refreshes everything, as before 0.36
assert.equal(queriesFor(["restore"]), null);
assert.equal(queriesFor(["scan", "no_such_job"]), null);
assert.ok(Object.values(JOB_QUERIES).every((keys) => !keys.includes("auth")));

// calls close together are joined into one refresh; "auth" is never refreshed
const calls = [];
const qc = { invalidateQueries: (opts) => calls.push(opts) };
refreshAfterJobs(qc, ["dump_analyze"]);
refreshAfterJobs(qc, ["tag_suggestions"]);
await new Promise((r) => setTimeout(r, 700));
assert.equal(calls.length, 1);
const hit = (root) => calls[0].predicate({ queryKey: [root] });
assert.ok(hit("dump") && hit("tag-suggestions") && hit("badges") && hit("jobs"));
assert.ok(!hit("comics") && !hit("auth") && !hit("prepare"));
refreshAfterJobs(qc, ["restore"]);
await new Promise((r) => setTimeout(r, 700));
assert.equal(calls.length, 2);
assert.ok(calls[1].predicate({ queryKey: ["comics"] }) && !calls[1].predicate({ queryKey: ["auth"] }));
console.log("jobRefresh: ok");

// 0.90: a change by hand in an admin panel refreshes what the matching pass job refreshes (library + Dump), at once
{
  const { refreshLikeJob } = await import("../src/jobRefresh.ts");
  const got = [];
  refreshLikeJob({ invalidateQueries: (opts) => got.push(opts) }, "publisher_names_pass");
  assert.equal(got.length, 1);
  const p = (root) => got[0].predicate({ queryKey: [root] });
  assert.ok(p("comics") && p("comic") && p("series-detail") && p("dump") && p("dump-count") && p("jobs"));
  assert.ok(!p("auth") && !p("trash") && !p("prepare"));
  refreshLikeJob({ invalidateQueries: (opts) => got.push(opts) }, "no_such_job"); // unknown: everything but auth
  assert.ok(got[1].predicate({ queryKey: ["trash"] }) && !got[1].predicate({ queryKey: ["auth"] }));
  console.log("jobRefresh: refreshLikeJob ok");
}
