// checks src/notices.ts (hiding the admins' notices above every page).
// Run: node scripts/test-notices.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { noticeHidden, withHiddenList, withNoticeHidden } from "../src/notices.ts";

// a status from an older server (no list), no status yet
assert.equal(noticeHidden(undefined, "updates"), false);
assert.equal(noticeHidden(null, "updates"), false);
assert.equal(noticeHidden({}, "updates"), false);
assert.equal(noticeHidden({ notices_hidden: [] }, "updates"), false);
assert.equal(noticeHidden({ notices_hidden: ["thumbs"] }, "updates"), false);
assert.equal(noticeHidden({ notices_hidden: ["thumbs", "updates"] }, "updates"), true);

// hiding at once: a new object (React sees the change), the rest of the status kept, nothing doubled
const status = { version: "1", proposals_pending: 4, notices_hidden: ["thumbs"] };
const after = withNoticeHidden(status, "updates");
assert.notEqual(after, status);
assert.deepEqual(after, { version: "1", proposals_pending: 4, notices_hidden: ["thumbs", "updates"] });
assert.deepEqual(status.notices_hidden, ["thumbs"]); // not changed in place
assert.equal(withNoticeHidden(after, "updates"), after);
assert.deepEqual(withNoticeHidden({ version: "1" }, "ai_problem").notices_hidden, ["ai_problem"]);

// the server's answer replaces the list (a notice that said something new meanwhile shows again)
assert.deepEqual(withHiddenList(after, ["updates"]), { version: "1", proposals_pending: 4, notices_hidden: ["updates"] });

console.log("notices: ok");
