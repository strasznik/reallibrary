// 0.77: checks src/bookLabels.ts (book labels in the editor, the Dump card and the book page). Run: node scripts/test-book-labels.mjs
import assert from "node:assert/strict";
import { BOOK_ROLE_LABELS, editionShown, isBookItem, isReflowable, shownRoles } from "../src/bookLabels.ts";

assert.equal(isBookItem("book", "book"), true);
assert.equal(isBookItem("comic", "book"), true); // a book-format file outside Books
assert.equal(isBookItem("magazine", "book"), false); // an EPUB magazine issue is no book
assert.equal(isBookItem("artbook", "book"), false);
assert.equal(isBookItem("comic", "issue"), false);

assert.equal(isReflowable(".epub"), true);
assert.equal(isReflowable("Zqxanth 1.MOBI"), true);
assert.equal(isReflowable(".pdf"), false);
assert.equal(isReflowable(null), false);

assert.equal(editionShown("Wydanie II"), "II");
assert.equal(editionShown("wydanie 2"), "2");
assert.equal(editionShown("Edition 3"), "3");
assert.equal(editionShown("Edycja polska"), "Edycja polska");
assert.equal(editionShown("Wydanie"), "Wydanie"); // nothing after the word: kept
assert.equal(editionShown(null), "");

const comic = { author: "Author", writer: "Writer", artist: "Artist", inker: "Inker" };
assert.deepEqual(shownRoles([], comic, { book: false, manga: false }), ["writer", "artist"]);
assert.deepEqual(shownRoles([], comic, { book: false, manga: true }), ["author", "writer", "artist"]);
assert.deepEqual(shownRoles([], BOOK_ROLE_LABELS, { book: true, manga: false }), ["author"]);
assert.deepEqual(shownRoles(["editor"], BOOK_ROLE_LABELS, { book: true, manga: false }), ["author", "editor"]);
assert.ok(!("penciller" in BOOK_ROLE_LABELS));
console.log("book labels: ok");
