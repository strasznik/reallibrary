// Checks src/settingsChoices.ts: one control over two stored settings. Run: node scripts/test-settings-choices.mjs
import assert from "node:assert/strict";
import { pl } from "../src/locales/pl.ts";
import { CHOICES, currentChoice, shownChoices } from "../src/settingsChoices.ts";
import { ALSO, SETTINGS } from "../src/settingsRegistry.ts";

// each merged control exists in the registry and sets exactly the settings the registry names
assert.deepEqual(Object.keys(CHOICES).sort(), Object.keys(ALSO).sort());
for (const [key, choices] of Object.entries(CHOICES)) {
  assert.ok(SETTINGS.some((e) => e.key === key), key);
  assert.deepEqual([...new Set(choices.flatMap((c) => Object.keys(c.values)))].sort(), [key, ...ALSO[key]].sort());
  assert.equal(new Set(choices.map((c) => c.id)).size, choices.length);
  for (const c of choices) {
    assert.ok(c.label in pl, `no Polish for "${c.label}"`);
    // what a choice saves is that choice when it is read back, whatever the other setting was
    for (const before of [true, false]) assert.equal(currentChoice(key, { ...Object.fromEntries(ALSO[key].map((k) => [k, before])), auto_ai_language: "en", ...c.values }).id, c.id);
  }
}
// every stored mix of two switches is some choice: nothing shows as unknown
for (const key of ["watch_enabled", "write_comicinfo", "auto_disk_cleanup", "ocr_enabled"])
  for (const a of [true, false])
    for (const b of [true, false]) assert.ok(currentChoice(key, { [key]: a, [ALSO[key][0]]: b }), `${key} ${a} ${b}`);
// an unusual mix is offered only while it is stored
const shown = (s) => shownChoices("ocr_enabled", s).map((c) => c.id);
assert.deepEqual(shown({ ocr_enabled: true, detect_language_ocr: true }), ["on", "off"]);
assert.deepEqual(shown({ ocr_enabled: false, detect_language_ocr: true }), ["on", "off", "language"]);
// a language the list does not have: no choice, nothing rewritten
assert.equal(currentChoice("description_language_mode", { description_language_mode: "app", auto_ai_language: "de" }), undefined);
console.log("settings choices: ok");
