// Checks src/bookPages.ts (what is printed as a file's pages). Run: node scripts/test-book-pages.mjs
// (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { isReflowable, pagesKind, pagesShown, pagesSortValue } from "../src/bookPages.ts";
import { sortRows, tableRows } from "../src/seriesTable.ts";
import { pickForm } from "../src/plural.ts";
import { pl } from "../src/locales/pl.ts";

// an EPUB novel with 19 spine documents is never "19 pages"
const novel = { page_count: 19, pages_kind: "chapters", est_pages: 312 };
assert.deepEqual(pagesShown(novel), { unit: "estimate", n: 312 });
assert.deepEqual(pagesShown({ page_count: 19, pages_kind: "chapters", est_pages: null }), { unit: "chapters", n: 19 });
// a MOBI's page_count is always 1: an estimate or nothing
assert.equal(pagesShown({ page_count: 1, pages_kind: "none", est_pages: null }), null);
assert.deepEqual(pagesShown({ page_count: 1, pages_kind: "none", est_pages: 240 }), { unit: "estimate", n: 240 });
// real pages are untouched (also 0 pages: an unread file says so)
assert.deepEqual(pagesShown({ page_count: 329, pages_kind: "pages", est_pages: null }), { unit: "pages", n: 329 });
assert.deepEqual(pagesShown({ page_count: 0 }), { unit: "pages", n: 0 });
assert.deepEqual(pagesShown({ page_count: 24, file_name: "Issue 001.cbz" }), { unit: "pages", n: 24 });
// without the server's kind (a book kept offline by an older version): by the file type
assert.equal(pagesKind({ file_ext: ".epub" }), "chapters");
assert.equal(pagesKind({ file_name: "Book.FB2.ZIP" }), "none");
assert.equal(pagesKind({ file_ext: ".pdf" }), "pages");
assert.deepEqual(pagesShown({ page_count: 12, file_ext: ".kepub" }), { unit: "chapters", n: 12 });
assert.equal(pagesShown({ page_count: 1, file_name: "Book.azw3" }), null);
assert.equal(isReflowable(novel), true);
assert.equal(isReflowable({ page_count: 300, pages_kind: "pages" }), false);
// sorting "by pages": the estimate, never the chapters
assert.equal(pagesSortValue(novel), 312);
assert.equal(pagesSortValue({ page_count: 19, pages_kind: "chapters" }), 0);
assert.equal(pagesSortValue({ page_count: 200, pages_kind: "pages" }), 200);

// the series table: an EPUB with many short chapters sorts below a long one, a PDF by its real pages
const rows = tableRows([
  { id: 1, file_name: "Many.epub", file_ext: ".epub", page_count: 90, pages_kind: "chapters", est_pages: 120 },
  { id: 2, file_name: "Long.epub", file_ext: ".epub", page_count: 12, pages_kind: "chapters", est_pages: 640 },
  { id: 3, file_name: "Paged.pdf", file_ext: ".pdf", page_count: 329, pages_kind: "pages", est_pages: null },
  { id: 4, file_name: "Kindle.mobi", file_ext: ".mobi", page_count: 1, pages_kind: "none", est_pages: null },
], (c) => c.file_name);
assert.deepEqual(sortRows(rows, { key: "pages", dir: "desc" }).map((r) => r.item.id), [2, 3, 1, 4]);
assert.deepEqual(rows[0].files[0], { comicId: 1, type: "EPUB", size: 0, pages: 90, pages_kind: "chapters", est_pages: 120 });
// a book's formats carry their own facts
const [book] = tableRows([{
  id: 7, file_name: "Book.epub", file_ext: ".epub", page_count: 12, pages_kind: "chapters", est_pages: 300,
  book_formats: [
    { type: "EPUB", comic_id: 7, size: 50, pages: 12, pages_kind: "chapters", est_pages: 300 },
    { type: "MOBI", comic_id: 8, size: 70, pages: 1, pages_kind: "none", est_pages: 298 },
    { type: "PDF", comic_id: 9, size: 400, pages: 230, pages_kind: "pages", est_pages: null },
  ],
}], () => "");
assert.deepEqual(book.files.map((f) => pagesShown({ page_count: f.pages, ...f })?.unit), ["estimate", "estimate", "pages"]);
// an older answer (no kind per format): by the type
const [old] = tableRows([{ id: 7, file_name: "B.epub", page_count: 12, book_formats: [{ type: "EPUB", comic_id: 7, size: 1, pages: 12 }, { type: "MOBI", comic_id: 8, size: 2, pages: 1 }] }], () => "");
assert.deepEqual(old.files.map((f) => pagesShown({ page_count: f.pages, pages_kind: f.pages_kind, file_ext: `.${f.type.toLowerCase()}` })?.unit), ["chapters", undefined]);

// Polish plural forms of the new counts
const form = (key, n) => pickForm(pl[key], n).replace("{n}", String(n));
assert.equal(pl["~{n} page"].replace("{n}", "1"), "~1 strona");
assert.equal(form("~{n} pages", 312), "~312 stron");
assert.equal(form("~{n} pages", 94), "~94 strony");
assert.equal(form("{n} chapters", 19), "19 rozdziałów");
assert.equal(form("{n} chapters", 3), "3 rozdziały");
assert.equal(pl["{n} chapter"].replace("{n}", "1"), "1 rozdział");

console.log("book pages: ok");
