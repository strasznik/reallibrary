// Checks src/hintText.ts: the first sentence of a setting's hint. Run: node scripts/test-hint-text.mjs
import assert from "node:assert/strict";
import { SHORT_HINT, splitHint } from "../src/hintText.ts";
import { pl } from "../src/locales/pl.ts";
import { SETTINGS } from "../src/settingsRegistry.ts";

const tail = " It goes on for a while, so that the whole text is longer than the limit of a short hint and has to be split somewhere.";
assert.deepEqual(splitHint("Short. Two sentences."), { first: "Short. Two sentences.", rest: "" });
assert.deepEqual(splitHint("Fetches the pages you save." + tail), { first: "Fetches the pages you save.", rest: tail.trim() });
// an abbreviation, a file name or a dot in parentheses ends no sentence
assert.equal(splitHint("Codes for reading, e.g. English or Polish ones, are here." + tail).first, "Codes for reading, e.g. English or Polish ones, are here.");
assert.equal(splitHint("Kody do odczytu, np. Polski albo angielski, są tutaj." + tail).first, "Kody do odczytu, np. Polski albo angielski, są tutaj.");
assert.equal(splitHint("Puts it into the archive (the old one goes. Then the new one) at once." + tail).first, "Puts it into the archive (the old one goes. Then the new one) at once.");
// nothing is lost, in either language
for (const e of SETTINGS)
  for (const text of e.hint ? [e.hint, pl[e.hint]] : []) {
    const { first, rest } = splitHint(text);
    assert.equal(`${first} ${rest}`.trim(), text.trim().replace(/\s+/g, " "), e.label);
    if (text.length > SHORT_HINT && rest) assert.ok(first.length >= 25);
  }
console.log("hint text: ok");
