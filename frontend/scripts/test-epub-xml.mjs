// checks the XML parser the EPUB reader (epubjs) falls back to: @xmldom/xmldom, pinned through "overrides" in
// package.json because epubjs 0.3.x asks for ^0.7.5 and the 0.7 line has known security problems.
// epubjs only uses it where the native DOMParser / XMLSerializer is missing (or when asked to force it), so a browser
// does not exercise it; Node has no DOMParser, so here epubjs's own parse() goes through xmldom, as it would there.
// Parses the bundled sample EPUB's container, package document and chapters with the same mime types epubjs passes.
// Run: node scripts/test-epub-xml.mjs (needs npm install).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import JSZip from "jszip";
import { XMLSerializer } from "@xmldom/xmldom";
import { parse, qs, qsa } from "../node_modules/epubjs/src/utils/core.js";

const require = createRequire(import.meta.url);

// the installed parser is the patched line, not the one epubjs asks for
const version = require("@xmldom/xmldom/package.json").version;
const [major, minor, patch] = version.split(".").map(Number);
assert.ok(major > 0 || minor > 8 || (minor === 8 && patch >= 15), `@xmldom/xmldom ${version} is older than 0.8.15`);
assert.equal(typeof globalThis.DOMParser, "undefined", "this check must run where epubjs falls back to xmldom");

const sample = fileURLToPath(new URL("../../backend/app/samples/h-g-wells_the-time-machine.epub", import.meta.url));
const zip = await JSZip.loadAsync(readFileSync(sample));
const text = (name) => zip.file(name).async("string");

// META-INF/container.xml -> the package document path (epubjs Container.parse)
const container = parse(await text("META-INF/container.xml"), "text/xml");
const rootfile = qs(container, "rootfile");
assert.ok(rootfile, "container.xml has a rootfile");
const opfPath = rootfile.getAttribute("full-path");
assert.equal(opfPath, "epub/content.opf");

// the package document: metadata, manifest and spine (epubjs Packaging.parse)
const opf = parse(await text(opfPath), "text/xml");
assert.equal(qs(opf, "parsererror"), undefined);
const title = qs(opf, "metadata").getElementsByTagNameNS("http://purl.org/dc/elements/1.1/", "title")[0];
assert.ok(title && /time machine/i.test(title.textContent), "the title is read from the metadata");
const items = qsa(opf, "item");
assert.ok(items.length > 10, "the manifest lists the files");
const spine = qsa(opf, "itemref");
assert.ok(spine.length > 10, "the spine lists the chapters");
const byId = new Map(Array.from(items).map((item) => [item.getAttribute("id"), item.getAttribute("href")]));
for (const ref of Array.from(spine)) assert.ok(byId.has(ref.getAttribute("idref")), "every spine entry is in the manifest");

// a chapter as application/xhtml+xml, then serialized back (epubjs Section.render on the fallback path)
const chapterHref = "epub/" + [...byId.values()].find((href) => href.endsWith("chapter-1.xhtml"));
const chapter = parse(await text(chapterHref), "application/xhtml+xml");
const body = qs(chapter, "body");
assert.ok(body, "the chapter has a body");
assert.ok(body.textContent.trim().length > 1000, "the chapter text is there");
const html = new XMLSerializer().serializeToString(chapter);
assert.match(html, /<body[\s>]/);
const firstText = Array.from(qsa(chapter, "p")).map((p) => p.firstChild).find((node) => node && node.nodeType === 3);
assert.ok(firstText && firstText.data.length > 20, "a paragraph starts with text");
assert.ok(html.includes(firstText.data.slice(0, 20)), "serializing keeps the text");

// a byte order mark is removed before parsing (epubjs core.parse)
const bom = parse("﻿<?xml version=\"1.0\"?><a><b>x</b></a>", "text/xml");
assert.equal(qs(bom, "b").textContent, "x");

// hostile input stays fast: a long whitespace run in an end tag backtracked quadratically before 0.8.15
const started = Date.now();
parse("<a>x</a" + " ".repeat(200000) + ">", "text/xml");
assert.ok(Date.now() - started < 2000, "an end tag with a long whitespace run parses in linear time");

console.log(`epub xml: ok (@xmldom/xmldom ${version})`);
