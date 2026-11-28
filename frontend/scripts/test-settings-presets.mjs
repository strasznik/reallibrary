// 0.74: checks src/settingsPresets.ts (Admin -> Settings -> Basic, "Automatic filling of new items").
// Run: node scripts/test-settings-presets.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { currentPreset, effective, PRESET_KEYS, PRESETS, presetChanges } from "../src/settingsPresets.ts";

// the defaults of settings_store._defaults(), with the ISBN lookup the setup wizard preselects (its stored
// default without a wizard answer is off, which this panel shows as "custom")
const defaults = {
  auto_ai_fill: true,
  auto_ai_publishers: true,
  auto_ai_run_check: true,
  comicvine_auto: true,
  isbn_lookup_auto: true,
  metadata_order: "ai_first",
};

assert.deepEqual(PRESETS.map((p) => p.id), ["off", "isbn", "ai", "ai_cv", "cv_first"]);
// the default is "AI + ComicVine" (comicvine_auto true, the rest default)
assert.equal(currentPreset(defaults), "ai_cv");
assert.equal(currentPreset({ ...defaults, auto_ai_run_check: undefined, isbn_lookup_auto: undefined, metadata_order: undefined }), "ai_cv");
assert.equal(currentPreset({ ...defaults, metadata_order: "comicvine_first" }), "cv_first");
assert.equal(currentPreset({ ...defaults, comicvine_auto: false }), "ai");
// "AI only" does not care who would go first: ComicVine is not asked automatically anyway
assert.equal(currentPreset({ ...defaults, comicvine_auto: false, metadata_order: "comicvine_first" }), "ai");
const off = { auto_ai_fill: false, auto_ai_publishers: false, auto_ai_run_check: false, comicvine_auto: false, isbn_lookup_auto: false };
assert.equal(currentPreset({ ...defaults, ...off }), "off");
assert.equal(currentPreset({ ...defaults, ...off, metadata_order: "comicvine_first" }), "off");

// the setup wizard with "No AI" and "No ComicVine" (the ISBN lookup preselected, or unticked): a named choice
const wizardNoAi = { ...defaults, auto_ai_fill: false, auto_ai_publishers: false, auto_ai_run_check: false, comicvine_auto: false };
assert.equal(currentPreset(wizardNoAi), "isbn");
assert.equal(currentPreset({ ...wizardNoAi, isbn_lookup_auto: false }), "off");

// an odd mix matches no preset: "custom", and nothing is rewritten by computing it
const odd = { ...defaults, auto_ai_publishers: false };
assert.equal(currentPreset(odd), "custom");
assert.deepEqual(odd, { ...defaults, auto_ai_publishers: false });
assert.equal(currentPreset({ ...defaults, isbn_lookup_auto: false }), "custom");
assert.equal(currentPreset({ ...off, auto_ai_fill: true }), "custom");

// no two presets match the same settings
for (const a of PRESETS)
  for (const b of PRESETS) {
    if (a === b) continue;
    const merged = { ...defaults, ...a.values };
    assert.notEqual(currentPreset(merged), b.id, `${a.id} also matches ${b.id}`);
  }
// every preset, applied to any start, gives that preset
const starts = [defaults, { ...defaults, ...off }, odd, { ...defaults, metadata_order: "comicvine_first", comicvine_auto: false }];
for (const start of starts)
  for (const p of PRESETS) {
    const { patch, changes } = presetChanges(start, p.id);
    assert.equal(currentPreset({ ...start, ...patch }), p.id, `${p.id} from ${JSON.stringify(start)}`);
    assert.equal(changes.length, Object.keys(patch).length);
    for (const c of changes) assert.notEqual(effective(start, c.key), c.to);
  }

// the confirm lists exactly the switches that change, and the save sends only them
assert.deepEqual(presetChanges(defaults, "ai_cv"), { changes: [], patch: {} });
assert.deepEqual(presetChanges(defaults, "cv_first").patch, { metadata_order: "comicvine_first" });
assert.deepEqual(presetChanges(defaults, "ai").patch, { comicvine_auto: false });
assert.deepEqual(presetChanges(defaults, "off").patch, off);
assert.deepEqual(
  presetChanges(defaults, "off").changes.map((c) => c.key),
  ["auto_ai_fill", "auto_ai_publishers", "auto_ai_run_check", "comicvine_auto", "isbn_lookup_auto"],
);
// "AI only" keeps the order as it is (from "ComicVine first" it switches only ComicVine off)
assert.deepEqual(presetChanges({ ...defaults, metadata_order: "comicvine_first" }, "ai").patch, { comicvine_auto: false });
assert.deepEqual(presetChanges({ ...defaults, ...off }, "ai_cv").patch, { auto_ai_fill: true, auto_ai_publishers: true, auto_ai_run_check: true, comicvine_auto: true, isbn_lookup_auto: true });
assert.throws(() => presetChanges(defaults, "nope"));
assert.deepEqual(PRESET_KEYS, ["auto_ai_fill", "auto_ai_publishers", "auto_ai_run_check", "comicvine_auto", "isbn_lookup_auto", "metadata_order"]);

// every label and hint is translated (the page calls t() with a variable)
const pl = readFileSync(new URL("../src/locales/pl.ts", import.meta.url), "utf8");
const known = new Set([...pl.matchAll(/^\s*(?:"((?:[^"\\]|\\.)*)"|([A-Za-z_]\w*))\s*:/gm)].map((m) => m[1] ?? m[2]));
for (const p of PRESETS) for (const text of [p.label, p.hint]) assert.ok(known.has(text), `no Polish for "${text}"`);
console.log("settings presets: ok");
