// 0.57: checks src/styles.css as plain text. Run: node scripts/test-css-structure.mjs
// 0.56 left `.highlight-note {` open: the build read every rule after it as nested under `.highlight-note`, so the
// shelves, "My reading" and "Search inside books" styles (and later ones) never applied. Every block must close
// before the next top-level rule, and the phone rules of 0.57 must stay at the top level.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const css = readFileSync(new URL("../src/styles.css", import.meta.url), "utf8");

// comments and strings out (a brace inside them is no block)
const code = css.replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, " ")).replace(/"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'/g, (m) => " ".repeat(m.length));

const lines = code.split("\n");
const open = []; // line numbers of the blocks still open
lines.forEach((line, i) => {
  // a selector at column 0 starts a top-level rule: nothing may be open then (no nesting in this file)
  if (/^[.#a-zA-Z@:*[]/.test(line)) {
    assert.equal(open.length, 0, `styles.css line ${i + 1} starts a rule while the block of line ${open.at(-1)} is still open`);
  }
  for (const ch of line) {
    if (ch === "{") open.push(i + 1);
    else if (ch === "}") {
      assert.ok(open.length > 0, `styles.css line ${i + 1}: a "}" closes nothing`);
      open.pop();
    }
  }
});
assert.equal(open.length, 0, `styles.css: the block of line ${open.at(-1)} is never closed`);

// the 0.57 phone rules exist at the top level (scripts/ui_phone_overflow.py checks the pages themselves)
for (const rule of [/^select \{\n  max-width: 100%;/m, /^\.segmented \{\n  flex-wrap: wrap;/m, /^\.jobs-dock \{\n  max-width: calc\(100vw - 2rem\);/m]) {
  assert.match(css, rule);
}
// long titles wrap instead of an ellipsis; the rules sit in a phone media query (640 px,
// the Dump's breakpoint) so a desktop tile keeps its one line
const phoneBlocks = [...code.matchAll(/^@media \(max-width: 640px\) \{\n([\s\S]*?)^\}/gm)].map((m) => m[1]);
const inPhone = (re) => phoneBlocks.some((b) => re.test(b));
assert.ok(inPhone(/\.card-sub \{[^}]*-webkit-line-clamp: 3;[^}]*white-space: normal;[^}]*overflow-wrap: anywhere;/),
  "the phone rule of .card-sub (three wrapped lines) is missing");
assert.ok(inPhone(/\.table td\.wrap-phone,\s*\.table td\.wrap-phone \.btn \{[^}]*white-space: normal;/),
  "the phone rule of .wrap-phone table cells is missing");
assert.match(css, /^\.card-sub \{[^}]*white-space: nowrap;/m, ".card-sub keeps one line on a wide screen");
assert.match(css, /^\.table td\.col-title \{\n  overflow-wrap: anywhere;/m, "title cells of tables break long names");
assert.match(css, /^\.series-table td\.col-title \{[^}]*overflow-wrap: anywhere;/m, "the series table's title breaks long names");
console.log("ok");
