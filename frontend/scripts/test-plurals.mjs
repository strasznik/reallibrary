// Polish counts. Run: node scripts/test-plurals.mjs
// 1. pickForm picks "one|few|many" (and the older "few|many") right for 1, 2-4, 5+, 12-14, 22-24.
// 2. Every tn(n, "one", "other") call in src has both keys in pl.ts, and "other" holds its plural forms ("few|many" or
//    "one|few|many") or a neutral wording with the count after a colon or in brackets ("pliki: {n}", "(foldery: {n})").
// 3. No t()-key puts a count straight before a Polish genitive plural in one form ("3 plików", "2 rozdziałów"), unless
//    it is listed below as grammatical for every count (after "z", "wszystkich", ...).
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { pickForm } from "../src/plural.ts";
import { pl } from "../src/locales/pl.ts";

const three = "{n} plik|{n} pliki|{n} plików";
const forms = (n) => pickForm(three, n).replace("{n}", n);
assert.equal(forms(1), "1 plik");
for (const n of [2, 3, 4, 22, 23, 24, 102]) assert.equal(forms(n), `${n} pliki`);
for (const n of [0, 5, 11, 12, 13, 14, 21, 25, 111, 112]) assert.equal(forms(n), `${n} plików`);
assert.equal(pickForm("{n} komiksy|{n} komiksów", 3), "{n} komiksy"); // two forms: few|many, as before
assert.equal(pickForm("{n} komiksy|{n} komiksów", 5), "{n} komiksów");
assert.equal(pickForm("pliki: {n}", 3), "pliki: {n}");

// pages whose call sites are checked elsewhere
const SKIP = /AdminPage|pages[\\/]admin[\\/]|adminMenu|settingsSummary|AudiobookPage|AudiobookPlayer|Audiobooks\.tsx|audioOffline/;
const files = [];
const walk = (dir) => {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p);
    else if (/\.tsx?$/.test(name) && !p.includes("locales")) files.push(p);
  }
};
walk("src");

const STR = String.raw`"((?:[^"\\]|\\.)*)"`;
const neutral = (v) => /(?::|\()\s*\{n\}/.test(v);
// Polish has one form for every count past 1 here ("2 dni", "5 dni", "po 2 dniach", "po 5 dniach")
const ONE_FORM_PAST_ONE = new Set([
  "{n} days ago",
  "Removed files wait here for {n} days, then they are deleted permanently.",
  "The file goes to the trash and is deleted permanently after {n} days, unless you restore it.",
]);
const problems = [];
let tnCalls = 0;
for (const f of files) {
  const src = readFileSync(f, "utf8");
  for (const m of src.matchAll(new RegExp(String.raw`\btn\(\s*[^,()]+(?:\([^()]*\)[^,()]*)*,\s*${STR}\s*,\s*${STR}`, "g"))) {
    tnCalls++;
    const [, one, other] = m;
    if (!pl[one]) problems.push(`${f}: no Polish entry for tn one-form "${one}"`);
    if (!pl[other]) problems.push(`${f}: no Polish entry for tn other-form "${other}"`);
    else if (!pl[other].includes("|") && !neutral(pl[other]) && !ONE_FORM_PAST_ONE.has(other)) problems.push(`${f}: "${other}" has one Polish form: "${pl[other]}"`);
  }
}
assert.ok(tnCalls >= 20, `only ${tnCalls} tn() calls found: the pattern broke`);

// a count straight before a genitive plural (the "many" form) is wrong for 1 and for 2-4
const GENITIVE = /\{\w+\}\s+(?:[a-ząćęłńóśźż]+ych\s+)?(komiksów|plików|serii|zeszytów|tagów|książek|grup|rozdziałów|kroków|stron|tomów|okładek|folderów|wydań|wywołań|zmian|niepewnych|odłożonych|nieudanych)\b/i;
const FINE = new Set([
  "{n} of {total} volumes", // "{n} z {total} tomów": genitive after "z"
  "Without a description: {n} of {total} series",
  "Changes apply to all {n} files", // "wszystkich {n} plików"
  "Preparing for reading… {done}/{total} pages",
]);
for (const f of files) {
  if (SKIP.test(f)) continue;
  const src = readFileSync(f, "utf8");
  for (const m of src.matchAll(new RegExp(String.raw`\bt\(\s*${STR}`, "g"))) {
    const v = pl[m[1]];
    if (v && !v.includes("|") && !FINE.has(m[1]) && GENITIVE.test(v)) problems.push(`${f}: "${m[1]}" -> "${v}"`);
  }
}
assert.deepEqual(problems, []);

// counts as the pages render them
const tn = (n, one, other) => (n === 1 ? pl[one] : pickForm(pl[other], n)).replace("{n}", n);
assert.equal(tn(1, "{n} file", "{n} files"), "1 plik");
assert.equal(tn(2, "{n} file", "{n} files"), "2 pliki");
assert.equal(tn(5, "{n} file", "{n} files"), "5 plików");
assert.equal(tn(3, "{n} chapter", "{n} chapters"), "3 rozdziały");
assert.equal(tn(1, "{n} step", "{n} steps"), "1 krok");
assert.equal(tn(22, "{n} issue", "{n} issues"), "22 zeszyty");
// plain t() with a count (AdminPage still calls t("{n} files")) picks the form as well
assert.equal(pickForm(pl["{n} files"], 1).replace("{n}", 1), "1 plik");
assert.equal(pickForm(pl["{n} series"], 3).replace("{n}", 3), "3 serie");
console.log(`plurals: ok (${tnCalls} tn calls)`);
