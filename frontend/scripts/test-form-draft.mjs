// checks src/formDraft.ts. Run: node --test scripts/test-form-draft.mjs
import assert from "node:assert/strict";
import { test } from "node:test";
import { changedFields, isEmpty } from "../src/formDraft.ts";

test("only what was written in and differs is sent", () => {
  const stored = { name: "Comics", path: "/library/Comics", port: 587 };
  assert.deepEqual(changedFields({ name: "Old comics", port: 587 }, stored), { name: "Old comics" });
  assert.deepEqual(changedFields({}, stored), {});
  assert.ok(isEmpty(changedFields({ name: "Comics" }, stored)));
});

test("a field changed elsewhere is not taken back", () => {
  // the page loaded /library/Comics; the library was moved since, and only the name was typed
  assert.deepEqual(changedFields({ name: "Old comics" }, { name: "Comics", path: "/disk2/Comics" }), { name: "Old comics" });
});

test("an emptied field is a change", () => {
  assert.deepEqual(changedFields({ host: "" }, { host: "mail.example" }), { host: "" });
});
