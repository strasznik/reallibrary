// 0.76: checks src/seriesCover.ts (the series cover chosen by hand). Run: node scripts/test-series-cover.mjs
// (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { coverBody, headerCover, isCoverTile, offerOnComic, offerOnItem } from "../src/seriesCover.ts";

// the comic / book page: only an item of a series (admins get the state), and not the chosen cover already
assert.equal(offerOnComic({ series_id: 4, chosen: false }), true);
assert.equal(offerOnComic({ series_id: 4, chosen: true }), false);
assert.equal(offerOnComic(null), false); // no series, a book's other format, a reader
assert.equal(offerOnComic(undefined), false); // an older server

// a row of the series page: admins, every item but the chosen one
assert.equal(offerOnItem(7, null, true), true);
assert.equal(offerOnItem(7, undefined, true), true);
assert.equal(offerOnItem(7, 7, true), false);
assert.equal(offerOnItem(8, 7, true), true);
assert.equal(offerOnItem(8, null, false), false);

// the header: the server's cover first (the chosen item), else the first item's, else none
const comics = [{ cover_url: "/api/comics/1/cover?v=0-1" }, { cover_url: "/api/comics/2/cover?v=0-2" }];
assert.equal(headerCover({ cover_url: "/api/comics/2/cover?v=0-2", comics }), "/api/comics/2/cover?v=0-2");
assert.equal(headerCover({ cover_url: null, comics }), "/api/comics/1/cover?v=0-1");
assert.equal(headerCover({ comics }), "/api/comics/1/cover?v=0-1");
assert.equal(headerCover({ comics: [] }), null);

// the request body: an item, or null = automatic again
assert.deepEqual(coverBody(5), { comic_id: 5 });
assert.deepEqual(coverBody(null), { comic_id: null });

// 0.77: no "Set as series cover" in a series of one item; the cover tile is the chosen item, else the first
assert.equal(offerOnComic({ series_id: 4, chosen: false, items: 1 }), false);
assert.equal(offerOnComic({ series_id: 4, chosen: false, items: 2 }), true);
assert.equal(offerOnItem(7, null, true, 1), false);
assert.equal(offerOnItem(7, null, true, 3), true);
assert.equal(isCoverTile(5, null, 5), true);
assert.equal(isCoverTile(6, null, 5), false);
assert.equal(isCoverTile(6, 6, 5), true);
assert.equal(isCoverTile(5, 6, 5), false);
console.log("series cover: ok");
