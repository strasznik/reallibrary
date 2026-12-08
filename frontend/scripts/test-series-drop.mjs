// 0.48: checks src/seriesDrop.ts (the drop dialog's defaults and upload address, the toast after un-specialling).
// Run: node scripts/test-series-drop.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { cleanYear, defaultDropAs, dropUrl, regularChoices, regularToast } from "../src/seriesDrop.ts";

const t = (text, params) => text.replace(/\{(\w+)\}/g, (m, k) => (params?.[k] != null ? String(params[k]) : m));
const g = (format, special = false) => ({ name: "x.cbz", format, special, number: null, year: null });
const comics = ["issue", "tpb", "omnibus"];

// one file: its own guess; a special wins over its format
assert.equal(defaultDropAs([g("tpb")], comics), "tpb");
assert.equal(defaultDropAs([g("issue", true)], comics), "special");
// several: the most common, a tie goes to the first file's
assert.equal(defaultDropAs([g("issue"), g("issue"), g("issue", true)], comics), "issue");
assert.equal(defaultDropAs([g("omnibus"), g("tpb")], comics), "omnibus");
// a format the library does not offer: its first choice; nothing at all: the first choice
assert.equal(defaultDropAs([g("manga")], comics), "issue");
assert.equal(defaultDropAs([], ["manga", "issue"]), "manga");

assert.equal(cleanYear(" 2022 "), 2022);
assert.equal(cleanYear(""), null);
assert.equal(cleanYear("0"), null);
assert.equal(cleanYear("20222"), null);
assert.equal(cleanYear("abc"), null);

// the upload address: format only for a regular comic, empty number/year left out
assert.equal(dropUrl(512, "Venom v01 (2022).cbz", "tpb", "1", "2022"),
  "/api/series/512/upload?name=Venom+v01+%282022%29.cbz&kind=comic&special=false&format=tpb&number=1&year=2022");
assert.equal(dropUrl(7, "A Annual 1.cbz", "special", "", "x"), "/api/series/7/upload?name=A+Annual+1.cbz&kind=comic&special=true");

// the toast says what the comic became (not "a regular issue" for a TPB)
assert.equal(regularToast("tpb", "comic", t), "Now a regular volume (TPB)");
assert.equal(regularToast("issue", "comic", t), "Now a regular issue");
assert.equal(regularToast("omnibus", "comic", t), "Now a regular volume (Omnibus)");
assert.equal(regularToast("manga", "manga", t), "Now a regular manga volume");
assert.equal(regularToast("issue", "manga", t), "Now a regular chapter");
assert.equal(regularToast("story_arc", "comic", t), "Now a regular comic");
// "Regular as:" on the comic page: the drop formats, the current one first when it is another
assert.deepEqual(regularChoices("tpb", "comic"), ["issue", "annual", "tpb", "omnibus"]);
assert.deepEqual(regularChoices("one_shot", "comic"), ["one_shot", "issue", "annual", "tpb", "omnibus"]);
assert.deepEqual(regularChoices("annual", "comic"), ["issue", "annual", "tpb", "omnibus"]);
assert.deepEqual(regularChoices("manga", "manga"), ["manga", "issue", "tpb", "omnibus"]);
console.log("series drop: ok");
