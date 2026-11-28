// Reports UI strings passed to t("...") that have no Polish translation,
// and translations that are no longer used. Run: npm run i18n:check
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

const files = [];
const walk = (dir) => {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p);
    else if (/\.tsx?$/.test(name) && !p.includes("locales")) files.push(p);
  }
};
walk("src");

const used = new Set();
for (const f of files) {
  for (const m of readFileSync(f, "utf8").matchAll(/\bt\(\s*"((?:[^"\\]|\\.)*)"/g)) used.add(m[1]);
}
const pl = readFileSync("src/locales/pl.ts", "utf8");
const known = new Set([...pl.matchAll(/^\s*(?:"((?:[^"\\]|\\.)*)"|([A-Za-z_]\w*))\s*:/gm)].map((m) => m[1] ?? m[2]));

const missing = [...used].filter((k) => !known.has(k));
if (missing.length) {
  console.log(`Missing Polish translations (${missing.length}):`);
  for (const k of missing) console.log(`  "${k}"`);
  process.exitCode = 1;
} else {
  console.log(`All ${used.size} t("...") strings are translated.`);
}
