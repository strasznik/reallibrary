// Reports UI texts that have no Polish translation: those passed to t("...") and tn(n, "...", "..."), and labels held
// in tables (i18n-texts.mjs says how they are found). Run: npm run i18n:check
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { textsOf } from "./i18n-texts.mjs";

const files = [];
const walk = (dir) => {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p);
    else if (/\.tsx?$/.test(name) && !p.includes("locales")) files.push(p);
  }
};
walk("src");

const used = new Map(); // text -> the first file that shows it
for (const f of files) for (const text of textsOf(readFileSync(f, "utf8"))) if (!used.has(text)) used.set(text, f);
const pl = readFileSync("src/locales/pl.ts", "utf8");
const known = new Set([...pl.matchAll(/^\s*(?:"((?:[^"\\]|\\.)*)"|([A-Za-z_]\w*))\s*:/gm)].map((m) => m[1] ?? m[2]));

const missing = [...used].filter(([text]) => !known.has(text));
if (missing.length) {
  console.log(`Missing Polish translations (${missing.length}):`);
  for (const [text, file] of missing) console.log(`  "${text}" (${file})`);
  console.log("A name that is the same in every language belongs in NAMES of scripts/i18n-texts.mjs.");
  process.exitCode = 1;
} else {
  console.log(`All ${used.size} texts are translated.`);
}
