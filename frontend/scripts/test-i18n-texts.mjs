// Which texts the translation check looks for. Run: node scripts/test-i18n-texts.mjs
import assert from "node:assert/strict";
import { textsOf } from "./i18n-texts.mjs";

const found = (source) => [...textsOf(source)].sort();

assert.deepEqual(found('t("Sort"); t( "of {n}", { n }); set("Nothing"); format("Not a text")'), ["Sort", "of {n}"]);
assert.deepEqual(found('tn(items.filter((x) => x.on).length, "{n} item", "{n} items")'), ["{n} item", "{n} items"]);
assert.deepEqual(found('tn(count(a, "b, c"), one, "Say \\"{n}\\" times")'), ['Say \\"{n}\\" times']);
// labels in a table, shown with t(label) somewhere else; ids and names are no texts
assert.deepEqual(found('const SORTS: [Sort, string][] = [["saved", "Saved date"], ["published", "Published date"]];'), ["Published date", "Saved date"]);
assert.deepEqual(found('export const WHY = {\n  gone: "The file is gone",\n  // "Not this one"\n  name: "SearXNG",\n};\nconst other = ["Not a table"];'), ["The file is gone"]);
assert.deepEqual(found('const options = [\n  { value: "a", label: "Newest first", hint: "" },\n];'), ["Newest first"]);
assert.deepEqual(found('/* label: "Old name" */\nconst LINK = "https://example.org/Some-Page"; // title: "Not shown"'), []);
console.log("i18n texts: ok");
