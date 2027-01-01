// checks src/readerKeys.ts (the keys the readers leave to the browser).
// Run: node scripts/test-reader-keys.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { browserKey } from "../src/readerKeys.ts";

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
    const asked = source.indexOf("browserKey(e)");
    assert.ok(asked > 0 && asked < source.indexOf("switch (e.key)"), name);
  }
});
