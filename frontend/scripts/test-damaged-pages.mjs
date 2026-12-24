// checks src/damagedPages.ts (a page that is damaged in the file) and how a stored copy says so (src/offline.ts).
// Run: node scripts/test-damaged-pages.mjs
import assert from "node:assert/strict";
import test from "node:test";
import { pageIsDamaged, pageRanges } from "../src/damagedPages.ts";

test("only the server's word makes a page damaged: a lost connection or a busy server is tried again", async () => {
  const says = (status) => async () => ({ status });
  assert.equal(await pageIsDamaged("/p", says(422)), true);
  for (const status of [200, 404, 500, 502]) assert.equal(await pageIsDamaged("/p", says(status)), false, String(status));
  assert.equal(await pageIsDamaged("/p", () => Promise.reject(new TypeError("Failed to fetch"))), false);
});

test("page numbers are shown as ranges", () => {
  assert.equal(pageRanges([11]), "11");
  assert.equal(pageRanges([14, 11]), "11, 14");
  assert.equal(pageRanges([5, 8, 9, 10, 10, 20, 21]), "5, 8–10, 20, 21");
  assert.equal(pageRanges([]), "");
});
