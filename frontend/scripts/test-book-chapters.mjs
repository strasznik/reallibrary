// checks src/bookChapters.ts (an entry of an e-book's table of contents finds its text file).
// Run: node scripts/test-book-chapters.mjs
import assert from "node:assert/strict";
import test from "node:test";
import { chapterAddress } from "../src/bookChapters.ts";

test("contents next to the package file", () => {
  const files = ["cover.xhtml", "ch1.xhtml", "ch2.xhtml"];
  assert.equal(chapterAddress("ch2.xhtml", "nav.xhtml", files), "ch2.xhtml");
  assert.equal(chapterAddress("./ch2.xhtml#part-2", "toc.ncx", files), "ch2.xhtml#part-2");
});

test("contents in the folder of the texts, or in one of its own", () => {
  const files = ["Text/ch1.xhtml", "Text/ch2.xhtml"];
  assert.equal(chapterAddress("ch2.xhtml#x", "Text/nav.xhtml", files), "Text/ch2.xhtml#x");
  assert.equal(chapterAddress("../Text/ch2.xhtml", "nav/nav.xhtml", files), "Text/ch2.xhtml");
});

test("an address written as if the contents lay next to the package file", () => {
  assert.equal(chapterAddress("Text/ch1.xhtml", "nav/nav.xhtml", ["Text/ch1.xhtml"]), "Text/ch1.xhtml");
  assert.equal(chapterAddress("ch1.xhtml", "nav.xhtml", ["Text/ch1.xhtml", "Text/ch10.xhtml"]), "Text/ch1.xhtml");
});

test("files of one name in several folders are told apart, never guessed", () => {
  const files = ["part1/ch1.xhtml", "part2/ch1.xhtml"];
  assert.equal(chapterAddress("../part2/ch1.xhtml", "nav/nav.xhtml", files), "part2/ch1.xhtml");
  assert.equal(chapterAddress("ch1.xhtml", "nav.xhtml", files), null);
});

test("names with spaces and signs, coded or not", () => {
  assert.equal(chapterAddress("Chapter%201.xhtml", "nav.xhtml", ["Chapter 1.xhtml"]), "Chapter 1.xhtml");
  assert.equal(chapterAddress("Chapter 1.xhtml", "nav.xhtml", ["Chapter%201.xhtml"]), "Chapter%201.xhtml");
  assert.equal(chapterAddress("100%.xhtml", "nav.xhtml", ["100%.xhtml"]), "100%.xhtml");
});

test("a place in the contents file itself, and a file that is not in the book", () => {
  assert.equal(chapterAddress("#lists", "Text/nav.xhtml", ["Text/nav.xhtml"]), "Text/nav.xhtml#lists");
  assert.equal(chapterAddress("gone.xhtml", "nav.xhtml", ["ch1.xhtml"]), null);
  assert.equal(chapterAddress("http://example.org/", "nav.xhtml", ["ch1.xhtml"]), null);
});
