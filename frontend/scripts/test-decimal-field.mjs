// checks src/decimalField.ts. Run: node --test scripts/test-decimal-field.mjs
import assert from "node:assert/strict";
import { test } from "node:test";
import { decimalNumber } from "../src/decimalField.ts";

test("a price, with a point or a comma", () => {
  assert.equal(decimalNumber("2.50"), 2.5);
  assert.equal(decimalNumber(" 0,075 "), 0.075);
  assert.equal(decimalNumber("15"), 15);
  assert.equal(decimalNumber("0"), 0);
});

test("an empty field is no price, anything else is refused", () => {
  assert.equal(decimalNumber("  "), null);
  for (const text of ["2.5x", "1 000", "2,5 USD", "-1", "1.2.3", ".", "1e3"]) assert.equal(decimalNumber(text), undefined, text);
});
