// Checks src/changedTexts.ts (what an Edit dialog sends). Run: node scripts/test-changed-texts.mjs
import assert from "node:assert/strict";
import { changedTexts } from "../src/changedTexts.ts";

const opened = { title: "Course", author: null, description: "About it" };
assert.deepEqual(changedTexts({ title: "Course", author: "", description: "About it" }, opened), {});
assert.deepEqual(changedTexts({ title: " Course ", author: "  ", description: "About it\n" }, opened), {}); // the server trims
assert.deepEqual(changedTexts({ title: "New", author: "Ann", description: "" }, opened), { title: "New", author: "Ann", description: "" });
// any fields; one the item does not have counts as empty
assert.deepEqual(changedTexts({ narrator: "Bob", series: "" }, { narrator: undefined, series: undefined }), { narrator: "Bob" });
console.log("changed texts: ok");
