// 0.56: checks src/dumpBookFields.ts (the Dump's Author / Title / Cycle / Volume fields of a book).
// Run: node scripts/test-dump-book-fields.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { authorChange, authorShown, cycleChange, fileStem, standIn, titleChange } from "../src/dumpBookFields.ts";

const plain = { title: "Krew elfów", number: null, comic: { file_name: "Krew elfów.epub" }, file_authors: "Andrzej Sapkowski" };
const inCycle = { ...plain, number: "3", book_cycle: "Wiedźmin" };

assert.equal(fileStem("Krew elfów.epub"), "Krew elfów");
assert.equal(fileStem("Mistrz.fb2.zip"), "Mistrz");
assert.equal(standIn({ ...plain, title: null }), "Krew elfów");

// the file's authors until the user types; "" goes back to them
assert.equal(authorShown(plain), "Andrzej Sapkowski");
assert.equal(authorShown({ ...plain, author: "Sapkowski, Andrzej" }), "Sapkowski, Andrzej");
assert.deepEqual(authorChange("  "), { author: null });
assert.deepEqual(authorChange(" A. Sapkowski; Neil Gaiman "), { author: "A. Sapkowski; Neil Gaiman" });

// a cycle is the series; no cycle = the book's own title, without a volume
assert.deepEqual(cycleChange(plain, "Wiedźmin "), { series: "Wiedźmin" });
assert.deepEqual(cycleChange(inCycle, ""), { series: "Krew elfów", number: null });

// a title of a book without a cycle renames its stand-in series too; in a cycle it is the title only
assert.deepEqual(titleChange(plain, "Krew elfów (wyd. 2)"), { title: "Krew elfów (wyd. 2)", series: "Krew elfów (wyd. 2)" });
assert.deepEqual(titleChange(inCycle, "Krew elfów"), { title: "Krew elfów" });
assert.deepEqual(titleChange(plain, ""), { title: null, series: "Krew elfów" });

console.log("dump book fields: ok");
