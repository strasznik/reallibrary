// 0.56: checks src/sendToReader.ts (send to reader, highlights). Run: node scripts/test-send-to-reader.mjs
// (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { HIGHLIGHT_FILES, highlightWhere, importSummary, kindleState, koboState, megabytes } from "../src/sendToReader.ts";

const t = (text, params) => (params ? text.replace(/\{(\w+)\}/g, (m, k) => (params[k] != null ? String(params[k]) : m)) : text);

// Kindle: what is missing first, the size, the file type
assert.deepEqual(kindleState(undefined, t), { enabled: false, hint: "" });
assert.equal(kindleState({ ok: false, setup: "smtp", reason: "x" }, t).hint.startsWith("E-mail is not set up yet"), true);
assert.equal(kindleState({ ok: false, setup: "address", reason: "x" }, t).hint, "Add your Kindle address in My account first");
const big = kindleState({ ok: false, too_big: true, size: 19 * 1024 * 1024, mailed: 26 * 1024 * 1024, max_mb: 25, reason: "Too big for e-mail delivery: ..." }, t);
assert.equal(big.enabled, false);
assert.match(big.hint, /19\.0 MB, 26\.0 MB in an e-mail; an e-mail may have at most 25 MB/);
assert.deepEqual(kindleState({ ok: true, ext: ".epub", size: 1, convert: null }, t), {
  enabled: true,
  hint: "Sent as EPUB by e-mail to your Kindle address",
});
assert.match(kindleState({ ok: true, ext: ".epub", convert: "epub" }, t).hint, /^Converted to EPUB/);
assert.equal(kindleState({ ok: false, reason: "Kindle takes EPUB or PDF; this book has neither" }, t).hint, "Kindle takes EPUB or PDF; this book has neither");

// Kobo: a KEPUB to convert, one ready, the plain EPUB without kepubify, no EPUB at all
assert.deepEqual(
  { ...koboState({ ok: true, ext: ".kepub.epub", convert: "kepub", ready: false }, t), hint: "" },
  { enabled: true, action: "convert", label: "Download for Kobo (KEPUB)", hint: "" },
);
assert.equal(koboState({ ok: true, ext: ".kepub.epub", convert: "kepub", ready: true }, t).action, "download");
const plain = koboState({ ok: true, ext: ".epub", convert: null, ready: true }, t);
assert.equal(plain.label, "Download for Kobo");
assert.match(plain.hint, /kepubify is not installed/);
assert.equal(koboState({ ok: false, reason: "Kobo needs an EPUB (or a PDF); this book has neither" }, t).enabled, false);

// highlights
assert.equal(highlightWhere({ page: "12", location: "170-172", chapter: "One" }, t), "page 12 · location 170-172 · One");
assert.equal(highlightWhere({ page: null, location: null, chapter: null }, t), "");
assert.equal(
  importSummary({ books: 2, added: 3, updated: 1, unchanged: 0, matched: [], unmatched: [{ title: "Lost", author: null, comic_id: null, highlights: 1 }] }, t),
  "3 new, 1 updated; not found in the library: Lost",
);
assert.equal(importSummary({ books: 1, added: 0, updated: 0, unchanged: 5, matched: [], unmatched: [] }, t), "0 new, 5 already there");
assert.equal(megabytes(1024 * 1024 * 2.25), "2.3");
for (const ext of [".txt", ".json", ".md", ".lua"]) assert.ok(HIGHLIGHT_FILES.split(",").includes(ext), ext);

// every string these helpers show has Polish (they call t() on literals; the server's reasons are passed through t too)
const pl = readFileSync(new URL("../src/locales/pl.ts", import.meta.url), "utf8");
const known = new Set([...pl.matchAll(/^\s*(?:"((?:[^"\\]|\\.)*)"|([A-Za-z_]\w*))\s*:/gm)].map((m) => m[1] ?? m[2]));
const REASONS = [
  "Kindle takes EPUB or PDF; this book has neither",
  "Kindle takes EPUB or PDF; this book has neither, and converting needs calibre (not installed)",
  "Kobo needs an EPUB (or a PDF); this book has neither",
  "Too big for e-mail delivery:",
  "The mail server answered:",
  "The conversion failed:",
  "The converter could not start:",
];
for (const r of REASONS) assert.ok(known.has(r), `no Polish for server reason "${r}"`);
console.log("send to reader: ok");
