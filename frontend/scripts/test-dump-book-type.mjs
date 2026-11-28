// 0.55: checks src/dumpBookType.ts (the Dump's "Book type" field).
// Run: node scripts/test-dump-book-type.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { BOOK_TYPE_AI, bookTypeByAi, bookTypeChange, bookTypeChoices, showsBookType } from "../src/dumpBookType.ts";

// shown for Books and for a file whose format is Book (it goes to Books), never for Artbooks or comics
assert.equal(showsBookType("book", "book"), true);
assert.equal(showsBookType("comic", "book"), true);
assert.equal(showsBookType(null, "book"), true);
assert.equal(showsBookType("artbook", "book"), false);
assert.equal(showsBookType("magazine", "book"), false); // an EPUB magazine issue
assert.equal(showsBookType("comic", "tpb"), false);
assert.equal(showsBookType("manga", "volume"), false);

// the AI's proposal until the user picks
assert.equal(bookTypeByAi([BOOK_TYPE_AI]), true);
assert.equal(bookTypeByAi([BOOK_TYPE_AI, "book_type"]), false);
assert.equal(bookTypeByAi(["book_type"]), false);
assert.equal(bookTypeByAi(undefined), false);

// options keep a value no longer on the list
assert.deepEqual(bookTypeChoices(["Tech", "Mind"], "Tech"), ["Tech", "Mind"]);
assert.deepEqual(bookTypeChoices(["Tech", "Mind"], "Fantasy"), ["Tech", "Mind", "Fantasy"]);
assert.deepEqual(bookTypeChoices([], null), []);

// the empty option clears the pick
assert.deepEqual(bookTypeChange(""), { book_type: null });
assert.deepEqual(bookTypeChange("Tech"), { book_type: "Tech" });

console.log("dump book type: ok");
