// checks src/savedText.ts. Run: node --test scripts/test-saved-text.mjs
import assert from "node:assert/strict";
import { test } from "node:test";
import { textToSave } from "../src/savedText.ts";

test("a field nobody typed in saves nothing, whatever is stored by now", () => {
  assert.equal(textToSave(null, "/library/_Trash"), null);
  assert.equal(textToSave(null, ""), null);
});

test("what was typed is saved once, trimmed", () => {
  assert.equal(textToSave(" /library/Bin ", "/library/_Trash"), "/library/Bin");
  assert.equal(textToSave("/library/Bin ", "/library/Bin"), null);
  assert.equal(textToSave("", "/library/Bin"), ""); // emptied on purpose
});
