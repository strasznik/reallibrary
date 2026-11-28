// checks src/bookTypeAdd.ts ("+ New type…" in the book-type pickers).
// Run: node scripts/test-book-type-add.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { addedName, isNewTypeChoice, NEW_BOOK_TYPE } from "../src/bookTypeAdd.ts";

// the option's value is never a name of the list nor the empty "none"/"unchanged" option
assert.equal(isNewTypeChoice(NEW_BOOK_TYPE), true);
assert.equal(isNewTypeChoice(""), false);
assert.equal(isNewTypeChoice("Tech"), false);
assert.notEqual(NEW_BOOK_TYPE.trim(), "");

// the added type in the server's spelling, wherever it lands in the list
assert.equal(addedName(["Tech", "Mind"], ["Tech", "Mind", "Testowy"]), "Testowy");
assert.equal(addedName(["Tech"], ["Tech", "Literatura faktu"]), "Literatura faktu");
assert.equal(addedName([], ["Japonia"]), "Japonia");
assert.equal(addedName(["Tech"], ["Tech"]), null);

// 0.77: a name already on the list (any case, extra spaces) is that type; Add needs a name
{
  const { existingType, canAdd } = await import("../src/bookTypeAdd.ts");
  assert.equal(existingType(["Tech", "Stories"], "  tech "), "Tech");
  assert.equal(existingType(["Książka kucharska"], "książka   KUCHARSKA"), "Książka kucharska");
  assert.equal(existingType(["Tech"], "Poradnik"), null);
  assert.equal(existingType(["Tech"], "   "), null);
  assert.equal(canAdd(""), false);
  assert.equal(canAdd("  "), false);
  assert.equal(canAdd("Poradnik"), true);
}
console.log("book type add: ok");
