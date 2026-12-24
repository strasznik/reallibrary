// 0.56: checks src/isbnLookup.ts (the book page's "From ISBN" row).
// Run: node scripts/test-isbn-lookup.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { filledBySource, ISBN_CATALOGUES, lookupStatus, onlineCover, otherBooks, showsLookup, sourceLine } from "../src/isbnLookup.ts";

// grouped per catalogue in the backend's order, fields in a fixed order, unknown names dropped
assert.deepEqual(
  filledBySource({ year: "bn", summary: "google", series: "bn", print_pages: "openlibrary", weird: "bn", cover: "nowhere" }),
  [
    ["openlibrary", ["print_pages"]],
    ["google", ["summary"]],
    ["bn", ["year", "series"]],
  ],
);
assert.deepEqual(filledBySource(null), []);
assert.deepEqual(Object.values(ISBN_CATALOGUES), ["Open Library", "Google Books", "Biblioteka Narodowa"]);

// the status line
assert.equal(lookupStatus(null, "found", 3), "Add the ISBN (Edit) to look the book up online");
assert.equal(lookupStatus("9780000000019", "found", 2), null);
assert.equal(lookupStatus("9780000000019", "found", 0), "Found, nothing was missing");
assert.equal(lookupStatus("9780000000019", "none", 0), "No catalogue knows this ISBN");
assert.equal(lookupStatus("9780000000019", "none", 0, true), "The catalogue has another book under this ISBN");
assert.equal(lookupStatus("9780000000019", "found", 0, true), "Found, nothing was missing"); // another catalogue has the right book
assert.equal(lookupStatus("9780000000019", "skipped", 0), "Nothing was missing");
assert.equal(lookupStatus("9780000000019", null, 0), "Not looked up yet");

// records of another book, in the catalogues' order
assert.equal(otherBooks({ google: "Night Tide", openlibrary: "Harbor Tales", weird: "No" }), "Harbor Tales (Open Library), Night Tide (Google Books)");
assert.equal(otherBooks({}), "");
assert.equal(otherBooks(null), "");

// only a catalogue's cover offers "Use the file's cover"
assert.equal(onlineCover("openlibrary"), true);
assert.equal(onlineCover("google"), true);
assert.equal(onlineCover("file"), false);
assert.equal(onlineCover("placeholder"), false);
assert.equal(onlineCover(null), false);

console.log("isbn lookup: ok");

// the row on a comic (with an ISBN) and a magazine (with an ISSN); books keep their own rule
assert.equal(showsLookup("comic", "9780000000019", null), true);
assert.equal(showsLookup("comic", null, null), false);
assert.equal(showsLookup("magazine", null, "0000-0019"), true);
assert.equal(showsLookup("magazine", "9780000000019", null), false);
assert.equal(showsLookup("book", "9780000000019", null), false);
assert.deepEqual(filledBySource({ series_description: "bn", publisher_name: "bn" }), [["bn", ["publisher_name", "series_description"]]]);
// 0.90: the catalogues' state in the admin panel and Diagnostics
const tr = (text, params) => text.replace(/\{(\w+)\}/g, (m, k) => (params?.[k] != null ? String(params[k]) : m));
assert.equal(sourceLine({ source: "openlibrary", label: "Open Library", state: "ok", paused_until: null, waiting: 0 }, tr, "en-GB"), "Open Library: OK");
assert.equal(sourceLine({ source: "google", label: "Google Books", state: "skipped", paused_until: null, waiting: 0 }, tr, "en-GB"), "Google Books: not asked: no API key");
assert.match(
  sourceLine({ source: "bn", label: "Biblioteka Narodowa", state: "paused", paused_until: Date.UTC(2026, 10, 20, 13, 5) / 1000, waiting: 12 }, tr, "en-GB"),
  /^Biblioteka Narodowa: paused until .*\d\d:\d\d · items waiting: 12$/,
);
assert.equal(sourceLine({ source: "bn", label: "BN", state: "ok", paused_until: null, waiting: 3 }, tr, "en-GB", false), "OK · items waiting: 3");
console.log("isbn lookup (comics, magazines): ok");
