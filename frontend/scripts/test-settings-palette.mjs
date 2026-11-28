// Checks src/settingsPalette.ts (the shortcut that opens the settings search from any page, the arrow keys in its list)
// and that the pages use it. Run: node scripts/test-settings-palette.mjs (Node 24 runs the TypeScript modules directly.)
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { isTyping, moveActive, opensPalette, shortcutLabel } from "../src/settingsPalette.ts";

const body = { tagName: "BODY" };
const input = { tagName: "INPUT" };
const editor = { tagName: "DIV", isContentEditable: true };

// Ctrl+K and Cmd+K, anywhere but an editable area
assert.equal(opensPalette({ key: "k", ctrlKey: true }, body, false), true);
assert.equal(opensPalette({ key: "k", metaKey: true }, body, false), true);
assert.equal(opensPalette({ key: "K", ctrlKey: true }, body, false), true); // Caps Lock
assert.equal(opensPalette({ key: "k", ctrlKey: true }, input, false), true);
assert.equal(opensPalette({ key: "k", ctrlKey: true }, editor, false), false);
assert.equal(opensPalette({ key: "k", ctrlKey: true, shiftKey: true }, body, false), false);
assert.equal(opensPalette({ key: "k", ctrlKey: true, altKey: true }, body, false), false);
assert.equal(opensPalette({ key: "k" }, body, false), false); // plain K (the video player's play/pause)
// "/" outside a text field only
assert.equal(opensPalette({ key: "/" }, body, false), true);
assert.equal(opensPalette({ key: "/", shiftKey: true }, body, false), true);
assert.equal(opensPalette({ key: "/" }, null, false), true);
assert.equal(opensPalette({ key: "/" }, input, false), false);
assert.equal(opensPalette({ key: "/" }, { tagName: "TEXTAREA" }, false), false);
assert.equal(opensPalette({ key: "/" }, editor, false), false);
assert.equal(opensPalette({ key: "/", ctrlKey: true }, body, false), false);
// never over another dialog, for a held key or a key a page already handled
assert.equal(opensPalette({ key: "k", ctrlKey: true }, body, true), false);
assert.equal(opensPalette({ key: "/" }, body, true), false);
assert.equal(opensPalette({ key: "k", ctrlKey: true, repeat: true }, body, false), false);
assert.equal(opensPalette({ key: "/", defaultPrevented: true }, body, false), false);
// other keys
for (const key of ["f", "ArrowRight", " ", "Escape", "?", "Enter"]) assert.equal(opensPalette({ key }, body, false), false, key);

assert.equal(isTyping(input), true);
assert.equal(isTyping({ tagName: "SELECT" }), true);
assert.equal(isTyping(editor), true);
assert.equal(isTyping({ tagName: "BUTTON" }), false);
assert.equal(isTyping(null), false);

assert.equal(shortcutLabel("MacIntel"), "⌘K");
assert.equal(shortcutLabel("iPhone"), "⌘K");
assert.equal(shortcutLabel("Win32"), "Ctrl+K");
assert.equal(shortcutLabel("Linux x86_64"), "Ctrl+K");

// arrows wrap round; an empty list highlights nothing
assert.equal(moveActive(0, 1, 3), 1);
assert.equal(moveActive(2, 1, 3), 0);
assert.equal(moveActive(0, -1, 3), 2);
assert.equal(moveActive(-1, 1, 3), 0);
assert.equal(moveActive(-1, -1, 3), 2);
assert.equal(moveActive(0, 1, 0), -1);
assert.equal(moveActive(0, -1, 1), 0);

// wiring: one search component, in the Admin header and in the dialog; the shortcut only for administrators
const src = (p) => readFileSync(new URL(`../src/${p}`, import.meta.url), "utf8");
const layout = src("components/Layout.tsx");
assert.match(layout, /if \(!user\.is_admin\) return;\s*const onKey/);
assert.match(layout, /opensPalette\(e,/);
assert.match(layout, /lazy\(\(\) => chunk\(import\("\.\/SettingsPalette"\)\)\)/);
assert.match(src("pages/AdminPage.tsx"), /<div className="admin-head">\s*<h1>\{t\("Admin panel"\)\}<\/h1>\s*<SettingsSearch \/>/);
assert.match(src("components/SettingsPalette.tsx"), /<SettingsSearch variant="palette" onDone=\{onClose\} \/>/);
assert.ok(!/function SettingsSearch/.test(src("pages/admin/Settings.tsx")), "Settings keeps a second copy of the search");
console.log("settings palette: ok");
