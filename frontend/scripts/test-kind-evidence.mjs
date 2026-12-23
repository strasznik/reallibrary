// 1.4: checks src/kindEvidence.ts (what each source says a Dump file is, on the Dump card).
// Run: node scripts/test-kind-evidence.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { certainty, conflictTargets, showsEvidence, tentative, visibleVotes } from "../src/kindEvidence.ts";

const vote = (source, kind, strength = "strong", reason = "r") => ({ source, kind, strength, reason });
const decision = (over = {}) => ({ kind: null, certainty: 0, of: 3, conflict: false, kinds: [], ...over });

// strong sources first in their order, then the text layer; the file type alone is no chip
const e = {
  votes: [vote("file", "comic", "weak", "file_archive"), vote("ai", "comic"), vote("file", "book", "weak", "file_text"),
    vote("comicvine", "comic")],
  decision: decision({ kind: "comic", certainty: 2 }),
};
assert.deepEqual(visibleVotes(e).map((v) => v.source + ":" + v.reason), ["comicvine:r", "ai:r", "file:file_text"]);
assert.equal(showsEvidence(e), true);
assert.equal(certainty(e.decision), "certain");
assert.equal(certainty({ ...e.decision, followed: true }), "certain");
assert.equal(certainty({ ...e.decision, followed: false }), null); // the proposal goes elsewhere: no claim

// only the file speaks: nothing to show, unless the card offers "Ask the AI"
const fileOnly = { votes: [vote("file", "book", "weak", "file_text")], decision: decision() };
assert.equal(showsEvidence(fileOnly), false);
assert.equal(showsEvidence({ ...fileOnly, ask_ai: true }), true);
assert.equal(certainty(fileOnly.decision), null);
assert.equal(showsEvidence(null), false);

// a conflict: one button per kind, to the first library of that kind (a manga without Manga: Comics)
const libs = [{ id: 1, kind: "comic" }, { id: 3, kind: "book" }, { id: 4, kind: "book" }];
const conflict = decision({ conflict: true, kinds: ["book", "manga"] });
assert.equal(certainty(conflict), "conflict");
assert.deepEqual(conflictTargets(conflict, libs), [{ kind: "book", libraryId: 3 }, { kind: "manga", libraryId: 1 }]);
assert.deepEqual(conflictTargets(conflict, [...libs, { id: 2, kind: "manga" }]),
  [{ kind: "book", libraryId: 3 }, { kind: "manga", libraryId: 2 }]);
assert.deepEqual(conflictTargets(decision({ conflict: true, kinds: ["artbook", "book"] }), libs), [{ kind: "book", libraryId: 3 }]);
assert.deepEqual(conflictTargets(decision({ kind: "comic", certainty: 1 }), libs), []);

// a weak vote of a strong source reads as a question
assert.equal(tentative(vote("comicvine", "comic", "weak", "cv_name")), true);
assert.equal(tentative(vote("ai", "book", "strong")), false);
assert.equal(tentative(vote("isbn", null, "weak", "isbn_no_subjects")), false);
assert.equal(tentative(vote("file", "book", "weak", "file_text")), false);

console.log("kind evidence: ok");
{
  // a known magazine title is shown and explains the proposal; a name like an issue's alone is not worth a chip
  const vote = (reason, strength = "strong", source = "name") => ({ source, kind: "magazine", strength, reason });
  const titled = { votes: [vote("magazine_title")], decision: decision({ kind: "magazine", certainty: 1, followed: true }) };
  assert.equal(showsEvidence(titled), true);
  assert.equal(certainty(titled.decision), "certain");
  assert.equal(showsEvidence({ votes: [vote("name_magazine", "weak")], decision: decision() }), false);
  assert.equal(showsEvidence({ votes: [vote("issn", "weak", "issn")], decision: decision() }), true);
}
