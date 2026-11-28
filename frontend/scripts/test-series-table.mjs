// 0.71: checks src/seriesTable.ts (the series page's table view). Run: node scripts/test-series-table.mjs
// (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { nextSort, readView, sortRows, tableRows, VIEW_KEY, writeView } from "../src/seriesTable.ts";

const items = [
  { id: 1, file_name: "Saga v02.cbz", file_ext: ".cbz", file_size: 300, page_count: 150, title: "Two", number: "2" },
  { id: 2, file_name: "Saga v10.cbr", file_ext: ".cbr", file_size: 100, page_count: 180, title: "Ten", number: "10" },
  { id: 3, file_name: "Saga v02 (1).pdf", file_ext: ".pdf", file_size: 900, page_count: 150, title: "Two", number: "2" },
];
const label = (c) => `Vol. ${c.number} – ${c.title}`;
const rows = tableRows(items, label);
assert.deepEqual(rows[0].files, [{ comicId: 1, type: "CBZ", size: 300, pages: 150 }]);
assert.equal(rows[0].otherFiles, 0);

// a book with three formats and two attachments is ONE row: every format listed, own file first
const [book] = tableRows([{
  id: 7, file_name: "Book.epub", file_ext: ".epub", file_size: 50, page_count: 12, attachments: 2,
  book_formats: [
    { type: "EPUB", comic_id: 7, size: 50, pages: 12 },
    { type: "MOBI", comic_id: 8, size: 70, pages: 0 },
    { type: "PDF", comic_id: 9, size: 400, pages: 230 },
  ],
}], () => "");
assert.equal(book.label, "Book.epub"); // no number and no title: the file name
assert.deepEqual(book.files.map((f) => f.type), ["EPUB", "MOBI", "PDF"]);
assert.equal(book.attachments, 2);
assert.equal(book.otherFiles, 4); // two other formats + two attachments go with it when ticked
// an older answer without pages per format: the book's own count for its own file only
const [old] = tableRows([{ id: 7, file_name: "B.epub", page_count: 12, book_formats: [{ type: "EPUB", comic_id: 7, size: 1 }, { type: "PDF", comic_id: 9, size: 2 }] }], () => "");
assert.deepEqual(old.files.map((f) => f.pages), [12, 0]);
// no file_ext in the answer: the type comes from the file name
assert.equal(tableRows([{ id: 4, file_name: "x.cb7", page_count: 1 }], () => "")[0].files[0].type, "CB7");

const ids = (r) => r.map((x) => x.item.id);
assert.deepEqual(ids(sortRows(rows, null)), [1, 2, 3]); // the series order
// title: numbers compare as numbers (Vol. 2 before Vol. 10), ties by file name
assert.deepEqual(ids(sortRows(rows, { key: "title", dir: "asc" })), [3, 1, 2]);
assert.deepEqual(ids(sortRows(rows, { key: "title", dir: "desc" })), [2, 1, 3]);
assert.deepEqual(ids(sortRows(rows, { key: "type", dir: "asc" })), [2, 1, 3]);
assert.deepEqual(ids(sortRows(rows, { key: "size", dir: "desc" })), [3, 1, 2]);
// equal pages keep the series order (stable)
assert.deepEqual(ids(sortRows(rows, { key: "pages", dir: "asc" })), [1, 3, 2]);
assert.deepEqual(ids(rows), [1, 2, 3]); // the input is not reordered

// header clicks: asc -> desc -> series order; size and pages start with the biggest
assert.deepEqual(nextSort(null, "title"), { key: "title", dir: "asc" });
assert.deepEqual(nextSort({ key: "title", dir: "asc" }, "title"), { key: "title", dir: "desc" });
assert.equal(nextSort({ key: "title", dir: "desc" }, "title"), null);
assert.deepEqual(nextSort({ key: "title", dir: "asc" }, "size"), { key: "size", dir: "desc" });
assert.deepEqual(nextSort({ key: "size", dir: "desc" }, "size"), { key: "size", dir: "asc" });
assert.equal(nextSort({ key: "size", dir: "asc" }, "size"), null);

// the remembered view: default covers; storage that throws never breaks the page
const store = new Map();
const storage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v) };
assert.equal(readView(storage), "covers");
writeView(storage, "table");
assert.equal(store.get(VIEW_KEY), "table");
assert.equal(readView(storage), "table");
const broken = { getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); } };
assert.equal(readView(broken), "covers");
writeView(broken, "table");
assert.equal(readView(undefined), "covers");
console.log("series table: ok");
