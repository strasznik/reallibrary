// 0.74: every count of the Admin panel passed to tn() has its Polish forms (one, and "few|many" for the rest),
// and they come out right for 1, 2, 5, 12, 22. Run: node scripts/test-admin-plurals.mjs
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { pl } from "../src/locales/pl.ts";
import { pickForm } from "../src/plural.ts";

// 0.90: the sections live in pages/admin/ (lazy chunks); AdminPage.tsx keeps the menu and the routes
const adminDir = new URL("../src/pages/admin/", import.meta.url);
const page = [new URL("../src/pages/AdminPage.tsx", import.meta.url), ...readdirSync(adminDir).filter((f) => /\.tsx?$/.test(f)).sort().map((f) => new URL(f, adminDir))]
  .map((u) => readFileSync(u, "utf8"))
  .join("\n");
const calls = [...page.matchAll(/\btn\([^,]+,\s*"((?:[^"\\]|\\.)*)",\s*"((?:[^"\\]|\\.)*)"\)/g)].map((m) => [m[1], m[2]]);
assert.ok(calls.length >= 4, `only ${calls.length} tn() calls found`);
const fill = (text, n) => text.replaceAll("{n}", String(n));
const tn = (n, one, other) => (n === 1 ? fill(pl[one] ?? one, n) : pickForm(fill(pl[other] ?? other, n), n));
for (const [one, other] of calls) {
  assert.ok(one in pl, `no Polish for "${one}"`);
  assert.ok(other in pl, `no Polish for "${other}"`);
  if (!other.includes("{n} days ago")) assert.ok(pl[other].includes("|") || !/\{n\} \p{L}/u.test(pl[other]), `"${other}" needs "few|many" forms: ${pl[other]}`);
}
assert.equal(tn(1, "1 file in the library", "{n} files in the library"), "1 plik w bibliotece");
assert.equal(tn(2, "1 file in the library", "{n} files in the library"), "2 pliki w bibliotece");
assert.equal(tn(5, "1 file in the library", "{n} files in the library"), "5 plików w bibliotece");
assert.equal(tn(12, "1 file in the library", "{n} files in the library"), "12 plików w bibliotece");
assert.equal(tn(22, "1 file in the library", "{n} files in the library"), "22 pliki w bibliotece");
assert.equal(tn(1, "Move 1 file", "Move {n} files"), "Przenieś 1 plik");
assert.equal(tn(3, "Move 1 file", "Move {n} files"), "Przenieś 3 pliki");
assert.equal(tn(7, "Move 1 file?", "Move {n} files?"), "Przenieść 7 plików?");
assert.equal(tn(4, "1 setting", "{n} settings"), "4 ustawienia");
assert.equal(tn(11, "1 setting", "{n} settings"), "11 ustawień");
console.log("admin plurals: ok");
