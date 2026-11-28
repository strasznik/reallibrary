// 0.45: checks src/trashToast.ts (the toast after "Move to trash"). Run: node scripts/test-trash-toast.mjs
// (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { bulkTrashToast, singleTrashToast } from "../src/trashToast.ts";

const t = (text, params) => text.replace(/\{(\w+)\}/g, (m, k) => (params?.[k] != null ? String(params[k]) : m));

// the comic's own button: 200, a Dump file waiting for the Dump, a library comic queued behind a job moving files
assert.deepEqual(singleTrashToast({ ok: true, trash_id: 5 }, t), { text: "Moved to trash", kind: "success" });
assert.equal(singleTrashToast({ ok: true, queued: true }, t).text, "Moved to trash");
assert.equal(singleTrashToast({ ok: true, queued: true, job_id: 9 }, t).text,
  "Queued for the trash (another job is moving files)");

// the selection bar: all moved, some skipped
assert.deepEqual(bulkTrashToast({ trashed: 3, queued: 0, skipped: [] }, 3, t), { text: "Moved 3 to the trash", kind: "success" });
const skipped = bulkTrashToast({ trashed: 2, skipped: [{ comic_id: 1, reason: "Already in the trash" }] }, 3, t);
assert.equal(skipped.text, "Moved 2 to the trash, skipped 1: Already in the trash");
assert.equal(skipped.kind, "error");
// more than 20: one job for all of them
assert.equal(bulkTrashToast({ job_id: 4, queued_files: 25 }, 25, t).text, "Moving 25 comics to the trash in the background");
// part moved, the rest queued because another job started moving files: both counts
assert.deepEqual(bulkTrashToast({ trashed: 2, queued: 0, skipped: [], job_id: 7, queued_files: 3 }, 5, t),
  { text: "Moved 2 to the trash, 3 queued (another job is moving files)", kind: "success" });
const all = bulkTrashToast({ trashed: 1, queued: 1, skipped: [{ comic_id: 8, reason: "Gone" }], job_id: 7, queued_files: 2 }, 5, t);
assert.equal(all.text, "Moved 2 to the trash, 2 queued (another job is moving files), skipped 1: Gone");
console.log("trash toast: ok");
