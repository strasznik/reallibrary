// checks src/readerChoice.ts (which reader /read/:id opens, what is stored whole offline, where Back goes).
// An EPUB opened from the Dump on a phone went to the page reader (the Dump is a "comic" library).
// Run: node scripts/test-reader-choice.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { backPath, fileToOpen, isBookFile, isEpubBook, readerFor } from "../src/readerChoice.ts";

const dump = (format, file_ext) => ({ library_kind: "comic", is_dump: true, format, file_ext });
const lib = (library_kind, format, file_ext) => ({ library_kind, is_dump: false, format, file_ext });

// the bug: an e-book waiting in the Dump (format "book", read by scanner._read_book) opens in the EPUB reader
assert.equal(readerFor(dump("book", ".epub")), "book");
assert.equal(readerFor(dump("book", ".kepub")), "book");
assert.equal(isEpubBook(dump("book", ".epub")), true);
// ...a Dump MOBI/FB2 is offered for download instead of a page reader that cannot show it
assert.equal(readerFor(dump("book", ".mobi")), "download");
assert.equal(readerFor(dump("book", ".fb2")), "download");
// ...a Dump PDF or comic archive stays in the page reader, also when it is proposed as a book
assert.equal(readerFor(dump("book", ".pdf")), "pages");
assert.equal(readerFor(dump("book", ".cbz")), "pages");
assert.equal(readerFor(dump("issue", ".cbz")), "pages");
assert.equal(readerFor(dump("tpb", ".cbr")), "pages");
assert.equal(readerFor(dump("comic", ".pdf")), "pages");
// ...an EPUB of images read as a comic archive (Dump/Comics, Dump/Manga: another format) stays in the page reader
assert.equal(readerFor(dump("tpb", ".epub")), "pages");
assert.equal(readerFor(dump("volume", ".epub")), "pages");
assert.equal(isEpubBook(dump("volume", ".epub")), false);
// a file that could not be read yet ("unknown") is not guessed into the EPUB reader
assert.equal(readerFor(dump("unknown", ".epub")), "pages");

// libraries as before
assert.equal(readerFor(lib("book", "book", ".epub")), "book");
assert.equal(readerFor(lib("magazine", "book", ".epub")), "book");
assert.equal(readerFor(lib("magazine", "issue", ".pdf")), "pages");
assert.equal(readerFor(lib("book", "book", ".mobi")), "download");
assert.equal(readerFor(lib("book", "attachment", ".zip")), "download");
assert.equal(readerFor(lib("book", "book", ".pdf")), "pages");
assert.equal(readerFor(lib("book", "book", ".cbz")), "pages");
assert.equal(readerFor(lib("comic", "tpb", ".epub")), "pages");
assert.equal(readerFor(lib("manga", "volume", ".epub")), "pages");
// an artbook's format is "book" (0.28) but it is read page by page
assert.equal(readerFor(lib("artbook", "book", ".cbz")), "pages");
assert.equal(isBookFile(lib("artbook", "book", ".pdf")), false);
// a summary without is_dump is never taken for a Dump file
assert.equal(readerFor({ library_kind: "comic", format: "book", file_ext: ".epub" }), "pages");

// Back
assert.equal(backPath({ id: 7, is_dump: true }), "/dump");
assert.equal(backPath({ id: 7, is_dump: false }), "/comic/7");
assert.equal(backPath({ id: 7 }), "/comic/7");

// a book in several files opens the one read last (read_id), and the address then names the file
{
  const ask = (q = "") => new URLSearchParams(q);
  const files = [{ role: "book" }, { role: "format" }, { role: "attachment" }];
  const book = { role: "book", read_id: 8, files };
  assert.equal(fileToOpen(7, book, ask()), 8);
  assert.equal(fileToOpen(7, { ...book, read_id: 7 }, ask()), 7); // its own file: pinned too
  assert.equal(fileToOpen(7, book, ask("version=1")), null);
  // a page picked in the gallery, a hit of "Search inside books": a place in this very file
  assert.equal(fileToOpen(7, book, ask("page=12&from=search")), 7);
  assert.equal(fileToOpen(7, book, ask("section=3&find=lamp")), 7);
  // another file's own address, a book of one file, an item that is no book
  assert.equal(fileToOpen(8, { ...book, role: "format" }, ask()), null);
  assert.equal(fileToOpen(7, { role: "book", read_id: 7, files: [files[0], files[2]] }, ask()), null);
  assert.equal(fileToOpen(7, null, ask()), null);
}

console.log("reader choice: ok");
