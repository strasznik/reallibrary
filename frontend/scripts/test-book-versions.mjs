// 0.59: checks src/bookVersions.ts (quality versions of a book's format on the book page).
// Run: node scripts/test-book-versions.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { basisText, canAddVersion, familyOf, formatGroups, OWNER_CHOICES, QUALITY_NAMES, qualityName, tone } from "../src/bookVersions.ts";

const t = (text, params) => text.replace(/\{(\w+)\}/g, (m, k) => (params?.[k] != null ? String(params[k]) : m));
const file = (id, ext, role = "format", family) => ({ id, file_name: `f${id}${ext}`, file_ext: ext, file_size: id * 10, role, label: null, page_count: 1, family });

// every label the user may pick has a name, and the order starts with Low / Medium / High
for (const l of OWNER_CHOICES) assert.ok(QUALITY_NAMES[l], l);
assert.deepEqual(OWNER_CHOICES.slice(0, 3), ["high", "medium", "low"]);
assert.equal(qualityName("scan_hd", t), "HD scan");
assert.equal(qualityName(null, t), "Quality not known");

// tones follow the backend's ranking
assert.equal(tone("retail"), "good");
assert.equal(tone("scan_hd"), "good");
assert.equal(tone("medium"), "mid");
assert.equal(tone("converted"), "mid");
assert.equal(tone("ocr"), "weak");
assert.equal(tone(null), "unknown");
assert.equal(tone("whatever"), "unknown");

// the measured basis in one line
assert.equal(basisText({ kind: "pdf", dpi: 300, image_pages: 5, sampled: 5, ocr_text: true }, t), "300 dpi · scanned pages 5/5 · text layer");
assert.equal(basisText({ kind: "pdf", text_pages: 4, image_pages: 0, sampled: 4 }, t), "text layer");
assert.equal(basisText({ kind: "epub", toc: 12, fonts: 2, cover: true, markers: [] }, t), "contents 12 · fonts 2 · cover");
assert.equal(basisText({ kind: "epub", toc: 1, cover: false, markers: ["split_files", "calibre_classes"], ocr_marker: true }, t), "contents 1 · conversion marks 2 · OCR program");
assert.equal(basisText({ kind: "pages", px: [1988, 3056] }, t), "1988×3056 px");
assert.equal(basisText({ kind: "error", error: "x" }, t), "could not be measured");
assert.equal(basisText(null, t), "");

// families: attachments left out, versions ordered best first, single files untouched
const files = [file(1, ".epub", "book", "epub"), file(2, ".pdf", "format", "pdf"), file(3, ".epub", "format", "epub"), file(4, ".zip", "attachment", "zip"), file(5, ".kepub", "format", "epub")];
const versions = { epub: { default_id: 3, auto_default: true, chosen_id: null, ids: [3, 1, 5], max: 3 } };
const groups = formatGroups(files, versions);
assert.deepEqual(groups.map((g) => g.family), ["epub", "pdf"]);
assert.deepEqual(groups[0].files.map((f) => f.id), [3, 1, 5]);
assert.equal(groups[0].info.default_id, 3);
assert.equal(groups[1].info, null);
assert.equal(canAddVersion(groups, "epub"), false); // 3 of 3
assert.equal(canAddVersion(groups, "pdf"), true);
assert.equal(canAddVersion(groups, "kindle"), false); // no such format: a new format, not a version
// a file without a family (an older server): its extension
assert.deepEqual(formatGroups([file(7, ".mobi", "book")], undefined).map((g) => g.family), ["mobi"]);

assert.equal(familyOf(".KEPUB"), "epub");
assert.equal(familyOf(".cbr"), "pages");
assert.equal(familyOf(".pdf"), "pdf");

console.log("test-book-versions: ok");
