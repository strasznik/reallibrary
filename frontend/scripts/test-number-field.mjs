// Checks src/numberField.ts (a whole number typed into a field). Run: node scripts/test-number-field.mjs
import assert from "node:assert/strict";
import { wholeNumber } from "../src/numberField.ts";

for (const [text, value] of [
  ["2016", 2016], [" 2016 ", 2016], ["0007", 7], ["", null], ["   ", null],
  ["2016a", undefined], ["2019 r.", undefined], ["20 16", undefined], ["-5", undefined], ["1.5", undefined], ["1e3", undefined],
  ["0", undefined], ["10000", undefined], ["99999999999999999999", undefined],
]) assert.equal(wholeNumber(text, 1, 9999), value, JSON.stringify(text));
assert.equal(wholeNumber("0", 0, 9999), 0);
assert.equal(wholeNumber("13", 1, 12), undefined);
assert.equal(wholeNumber("12", 1, 12), 12);
console.log("number field: ok");
