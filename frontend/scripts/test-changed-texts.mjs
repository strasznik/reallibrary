// Checks src/changedTexts.ts (what an Edit dialog sends). Run: node scripts/test-changed-texts.mjs
import assert from "node:assert/strict";
import { changedTexts, followedText } from "../src/changedTexts.ts";

const opened = { title: "Course", author: null, description: "About it" };
assert.deepEqual(changedTexts({ title: "Course", author: "", description: "About it" }, opened), {});
assert.deepEqual(changedTexts({ title: " Course ", author: "  ", description: "About it\n" }, opened), {}); // the server trims
assert.deepEqual(changedTexts({ title: "New", author: "Ann", description: "" }, opened), { title: "New", author: "Ann", description: "" });
// any fields; one the item does not have counts as empty
assert.deepEqual(changedTexts({ narrator: "Bob", series: "" }, { narrator: undefined, series: undefined }), { narrator: "Bob" });
// a field saved in place follows the item, but never over what is typed
assert.equal(followedText("Night Owl", "Night Owl", "The Night Owl"), "The Night Owl");
assert.equal(followedText("Night Owls", "Night Owl", "The Night Owl"), "Night Owls");
assert.equal(followedText("Ann ", "", "Ann"), "Ann "); // just saved, and the user writes on
assert.equal(followedText("Ann ", "Ann", "Bob"), "Bob"); // saved before: nothing of the user's is waiting
console.log("changed texts: ok");
