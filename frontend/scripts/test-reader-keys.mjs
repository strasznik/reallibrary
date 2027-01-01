// checks src/readerKeys.ts (the keys the readers leave to the browser and to a focused button).
// Run: node scripts/test-reader-keys.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { ButtonKeys, browserKey } from "../src/readerKeys.ts";

const button = { closest: (s) => (s === "button" ? button : null) };
const icon = { closest: (s) => (s === "button" ? button : null) }; // the picture inside it
const other = { closest: (s) => (s === "button" ? other : null) };
const page = { closest: () => null };
const space = (target) => ({ key: " ", target });

test("a browser's shortcut is none of the reader's", () => {
  for (const mod of ["ctrlKey", "altKey", "metaKey"]) {
    for (const key of ["f", "ArrowLeft", "+", "-", "0", "Home"]) assert.equal(browserKey({ key, [mod]: true }), true);
  }
  for (const key of ["f", "ArrowLeft", " ", "?"]) {
    assert.equal(browserKey({ key }), false);
    assert.equal(browserKey({ key, shiftKey: true }), false);
  }
});

test("both readers ask, before they look at the key", () => {
  for (const name of ["Reader", "BookReader"]) {
    const source = readFileSync(new URL(`../src/pages/${name}.tsx`, import.meta.url), "utf8");
    const asked = source.indexOf("if (buttonKeys.presses(e) || browserKey(e)) return;");
    assert.ok(asked > 0 && asked < source.indexOf("switch (e.key)"), name);
  }
});

test("Space presses the button the keyboard is on, and turns the page elsewhere", () => {
  const keys = new ButtonKeys();
  assert.equal(keys.presses(space(button)), true);
  assert.equal(keys.presses(space(page)), false);
  assert.equal(keys.presses(space(null)), false);
  assert.equal(keys.presses(space({})), false); // the window itself
  assert.equal(keys.presses({ key: "ArrowRight", target: button }), false); // other keys go on
  keys.click({ target: button, detail: 0 }); // Space made this click
  assert.equal(keys.presses(space(button)), true);
});

test("after a click of the mouse Space reads on, until Tab", () => {
  const keys = new ButtonKeys();
  keys.click({ target: icon, detail: 1 });
  assert.equal(keys.presses(space(button)), false);
  assert.equal(keys.presses(space(button)), false);
  assert.equal(keys.presses(space(other)), true);
  assert.equal(keys.presses({ key: "Tab", target: button }), false);
  assert.equal(keys.presses(space(button)), true);
});
