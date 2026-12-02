// Checks src/libraryViews.ts (the library page's layouts, format chips, saved views, the search results' sort).
// Run: node scripts/test-library-views.mjs
import assert from "node:assert/strict";
import {
  defaultName,
  formatChips,
  layoutKey,
  moveId,
  otherFilters,
  parseFormats,
  readLayout,
  readSearchSort,
  sameView,
  SEARCH_SORTS,
  searchSortKey,
  searchSorts,
  toggleFormat,
  viewLink,
  viewParams,
  writeLayout,
  writeSearchSort,
} from "../src/libraryViews.ts";

// format chips per kind: comics offer story arcs, manga does not; books and magazines have none
assert.deepEqual(formatChips("comic").map(([f]) => f), ["issue", "one_shot", "tpb", "omnibus", "story_arc", "manga"]);
assert.ok(!formatChips("manga").some(([f]) => f === "story_arc"));
assert.deepEqual(formatChips("book"), []);
assert.deepEqual(formatChips("magazine"), []);
assert.deepEqual(formatChips(undefined), []);

// several formats at once, always in the chips' order (one URL per choice)
const order = formatChips("comic").map(([f]) => f);
assert.equal(toggleFormat("", "omnibus", order), "omnibus");
assert.equal(toggleFormat("omnibus", "tpb", order), "tpb,omnibus");
assert.equal(toggleFormat("tpb,omnibus", "tpb", order), "omnibus");
assert.equal(toggleFormat("omnibus", "omnibus", order), "");
assert.equal(toggleFormat("book", "tpb", order), "tpb,book"); // an unknown one is kept, after the known ones
assert.deepEqual(parseFormats(" tpb,,omnibus,tpb "), ["tpb", "omnibus"]);

// the saved-view part of the URL: only the kept keys, the layout filled in, no language in the Series layout
const p = new URLSearchParams("view=comics&format=omnibus,tpb&q=night%20owl&sort=release_asc&tag=x&language=en&shelf=1");
assert.deepEqual(viewParams(p), { view: "comics", format: "omnibus,tpb", q: "night owl", sort: "release_asc", language: "en" });
assert.deepEqual(viewParams(new URLSearchParams("q=x&language=en")), { view: "series", q: "x" });
assert.deepEqual(viewParams(new URLSearchParams("q=x"), "comics"), { view: "comics", q: "x" }); // the remembered layout

// the chip of the view the page shows: formats in any order, the default layout, nothing else may differ
assert.ok(sameView({ view: "comics", format: "omnibus,tpb" }, { view: "comics", format: "tpb,omnibus" }));
assert.ok(sameView({ view: "series", q: "x" }, { q: "x" }));
assert.ok(!sameView({ view: "comics", format: "tpb" }, { view: "comics", format: "tpb", q: "x" }));
assert.ok(!sameView({ view: "series", format: "tpb" }, { view: "comics", format: "tpb" }));
assert.ok(sameView({ view: "series", language: "en" }, { view: "series" }));

assert.equal(viewLink(4, { view: "comics", format: "tpb,omnibus", q: "night owl", junk: "x" }),
  "/library/4?view=comics&format=tpb%2Comnibus&q=night+owl");

// filters a view does not keep: no chip matches and saving waits
assert.deepEqual(otherFilters(new URLSearchParams("view=comics&format=tpb&q=x&sort=title&status=read&language=en")), []);
assert.deepEqual(otherFilters(new URLSearchParams("q=x&publisher=3&tag=Night%20Owl&writer=")), ["publisher", "tag"]);
assert.deepEqual(otherFilters(new URLSearchParams("shelf=want&year_from=1990")), ["year_from", "shelf"]);

// the proposed name: the search text and the formats, else the layout
const label = (s) => ({ TPB: "TPB", Omnibus: "Omnibus", Covers: "Okładki", Series: "Serie" })[s] ?? s;
assert.equal(defaultName({ view: "comics", q: "night owl", format: "tpb" }, label), "Night owl · TPB");
assert.equal(defaultName({ view: "comics", q: "space opera", format: "tpb,omnibus" }, label), "Space opera · TPB + Omnibus");
assert.equal(defaultName({ view: "comics", format: "omnibus" }, label), "Omnibus");
assert.equal(defaultName({ view: "comics" }, label), "Okładki");
assert.equal(defaultName({ view: "series" }, label), "Serie");
assert.equal(defaultName({ view: "comics", q: "x".repeat(150) }, label).length, 100);

// moving one library's views keeps the other libraries' views in their places
assert.deepEqual(moveId([1, 2, 3, 4], 3, -1), [1, 3, 2, 4]);
assert.deepEqual(moveId([1, 2, 3, 4], 4, -1, new Set([1, 4])), [4, 2, 3, 1]);
assert.deepEqual(moveId([1, 2, 3], 1, -1), [1, 2, 3]); // already first
assert.deepEqual(moveId([1, 2, 3], 3, 1), [1, 2, 3]); // already last
assert.deepEqual(moveId([1, 2, 3], 9, 1), [1, 2, 3]);

// remembered in this browser: the layout per user and library, the search sort per user
const store = new Map();
const storage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)) };
assert.equal(readLayout(storage, layoutKey(1, 2)), null);
writeLayout(storage, layoutKey(1, 2), "comics");
assert.equal(readLayout(storage, layoutKey(1, 2)), "comics");
assert.equal(readLayout(storage, layoutKey(2, 2)), null); // another user
store.set(layoutKey(1, 3), "table");
assert.equal(readLayout(storage, layoutKey(1, 3)), null); // an unknown value
const broken = { getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); } };
assert.equal(readLayout(broken, "k"), null);
writeLayout(broken, "k", "series"); // no throw
assert.equal(readLayout(undefined, "k"), null);

assert.equal(readSearchSort(storage, searchSortKey(1)), "relevance");
writeSearchSort(storage, searchSortKey(1), "release_asc");
assert.equal(readSearchSort(storage, searchSortKey(1)), "release_asc");
store.set(searchSortKey(1), "nonsense");
assert.equal(readSearchSort(storage, searchSortKey(1)), "relevance");
assert.equal(readSearchSort(broken, "k"), "relevance");

// every search sort maps to a sort both lists know (services/browse_sort.py)
const SERIES = ["relevance", "name", "year_desc", "year_asc", "release_desc", "release_asc", "added_desc", "read_desc"];
const COMICS = ["relevance", "series", "year_desc", "year_asc", "release_desc", "release_asc", "added_desc", "added_asc", "read_desc", "title", "pages_desc"];
for (const [v] of SEARCH_SORTS) {
  const s = searchSorts(v);
  assert.ok(SERIES.includes(s.series), v);
  assert.ok(COMICS.includes(s.comics), v);
}
assert.deepEqual(searchSorts("year_asc"), { series: "year_asc", comics: "year_asc" });
assert.deepEqual(searchSorts("name"), { series: "name", comics: "series" });
assert.deepEqual(searchSorts("bogus"), { series: "relevance", comics: "relevance" });

console.log("libraryViews: ok");
