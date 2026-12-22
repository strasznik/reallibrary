// The library page's layouts (Series / Covers), its format chips, saved views and the sort of the search results.
// Pure logic (no React, no i18n): scripts/test-library-views.mjs checks it. Saved views live on the server
// (api/saved_views.py); the last layout per library and the last search sort live in this browser (localStorage).

export type Layout = "titles" | "series" | "comics"; // "titles": by character and title (comic libraries); "comics" (the URL value since 0.x): the Covers layout, no series grouping
export type Storage_ = Pick<Storage, "getItem" | "setItem">;

/** The URL parameters a saved view keeps (the server checks them again: services/saved_views.py). */
export const VIEW_KEYS = ["view", "format", "q", "sort", "status", "language"] as const;

/** Format chips per library kind, in the order shown (models.KIND_FORMATS without "unknown"). */
export const FORMAT_CHIPS: Record<string, readonly (readonly [string, string])[]> = {
  comic: [
    ["issue", "Issues"],
    ["one_shot", "One-shots"],
    ["annual", "Annuals"],
    ["tpb", "TPBs"],
    ["omnibus", "Omnibuses"],
    ["story_arc", "Story arcs"],
    ["manga", "Manga volumes"],
  ],
  manga: [
    ["manga", "Manga volumes"],
    ["issue", "Issues"],
    ["one_shot", "One-shots"],
    ["tpb", "TPBs"],
    ["omnibus", "Omnibuses"],
  ],
};

/** Short names of formats for a saved view's default name ("Night Owl · TPB + Omnibus"). */
export const FORMAT_SHORT: Record<string, string> = {
  issue: "Issues",
  one_shot: "One-shots",
  annual: "Annuals",
  tpb: "TPB",
  omnibus: "Omnibus",
  story_arc: "Story arc",
  manga: "Manga volumes",
  book: "Books",
};

export function formatChips(kind: string | undefined): readonly (readonly [string, string])[] {
  return (kind && FORMAT_CHIPS[kind]) || [];
}

export function parseFormats(value: string | null | undefined): string[] {
  return [...new Set((value ?? "").split(",").map((f) => f.trim()).filter(Boolean))];
}

/** Tick or untick ``format``; the result keeps the chips' order so the same choice gives the same URL. */
export function toggleFormat(value: string | null | undefined, format: string, order: readonly string[]): string {
  const now = new Set(parseFormats(value));
  if (now.has(format)) now.delete(format);
  else now.add(format);
  const known = order.filter((f) => now.has(f));
  const rest = [...now].filter((f) => !order.includes(f));
  return [...known, ...rest].join(",");
}

/** The saved-view part of the page's URL parameters (empty values left out, "series" is the default layout). */
export function viewParams(params: URLSearchParams, layout?: Layout): Record<string, string> {
  const out: Record<string, string> = {};
  for (const k of VIEW_KEYS) {
    const v = (params.get(k) ?? "").trim();
    if (v) out[k] = v;
  }
  if (!out.view) out.view = layout ?? "series";
  if (out.format) out.format = parseFormats(out.format).join(",");
  if (out.view !== "comics") delete out.language;
  return out;
}

/** Filters of the library page a saved view does not keep (a publisher, a tag, the AI search's fields, the Books
 *  filters). While one is on, no saved view matches the page and "Save this view" waits until it is removed, so a
 *  view never leaves out a filter the user sees. */
export const OTHER_FILTERS = ["publisher", "tag", "series", "writer", "artist", "year_from", "year_to", "book_type",
  "author_id", "shelf", "universe", "title"] as const;

export function otherFilters(params: URLSearchParams): string[] {
  return OTHER_FILTERS.filter((k) => (params.get(k) ?? "").trim() !== "");
}

/** Does the page show exactly this saved view? (Same layout and filters; formats in any order.) */
export function sameView(current: Record<string, string>, saved: Record<string, string>): boolean {
  const norm = (p: Record<string, string>) => {
    const o: Record<string, string> = { view: p.view || "series" };
    for (const k of VIEW_KEYS) if (k !== "view" && p[k]) o[k] = k === "format" ? parseFormats(p[k]).sort().join(",") : p[k];
    if (o.view !== "comics") delete o.language;
    return JSON.stringify(Object.keys(o).sort().map((k) => [k, o[k]]));
  };
  return norm(current) === norm(saved);
}

/** The link of a saved view. */
export function viewLink(libraryId: number, params: Record<string, string>): string {
  const qs = new URLSearchParams();
  for (const k of VIEW_KEYS) if (params[k]) qs.set(k, params[k]);
  return `/library/${libraryId}?${qs}`;
}

/** A name proposed for a new saved view: the search text and the formats ("Night Owl · TPB + Omnibus"); without
 *  either, the layout's name. ``label`` translates the English words. */
export function defaultName(params: Record<string, string>, label: (english: string) => string): string {
  const q = (params.q ?? "").trim();
  const text = q ? q.charAt(0).toUpperCase() + q.slice(1) : "";
  const formats = parseFormats(params.format).map((f) => label(FORMAT_SHORT[f] ?? f)).join(" + ");
  const name = [text, formats].filter(Boolean).join(" · ");
  return (name || label(params.view === "comics" ? "Covers" : params.view === "titles" ? "Titles" : "Series")).slice(0, 100);
}

/** Move the item ``id`` one place up (-1) or down (+1) in ``ids`` among the ids of ``within`` only (the views of
 *  one library inside the user's whole order); the other ids keep their places. */
export function moveId(ids: number[], id: number, step: -1 | 1, within?: Set<number>): number[] {
  const out = [...ids];
  const scope = out.filter((x) => !within || within.has(x));
  const at = scope.indexOf(id);
  const to = at + step;
  if (at < 0 || to < 0 || to >= scope.length) return out;
  const i = out.indexOf(id);
  const j = out.indexOf(scope[to]);
  [out[i], out[j]] = [out[j], out[i]];
  return out;
}

/** The layout a library page opens with: a chosen title lists its series, a comic library starts with its titles. */
export function startLayout(kind: string | undefined, remembered: Layout | null, title: string): Layout {
  if (title) return "series";
  if (remembered && (remembered !== "titles" || kind === "comic")) return remembered;
  return kind === "comic" ? "titles" : "series";
}

const LINES = /\b(epic collection|masterworks|visionaries|compendium)\b/i;

/** The series of one character or title in the order of its page: the runs (issues, or more than one book), the
 *  collection lines that follow the whole history, the single books. The order inside each part is the list's. */
export function titleSections<S extends { name: string; count: number; formats: readonly string[] }>(series: readonly S[]) {
  const parts = { runs: [] as S[], lines: [] as S[], books: [] as S[] };
  for (const s of series) {
    if (LINES.test(s.name)) parts.lines.push(s);
    else if (s.count > 1 || s.formats.includes("issue")) parts.runs.push(s);
    else parts.books.push(s);
  }
  return parts;
}

// --- remembered choices (this browser) -------------------------------------------------------------------------------

export const layoutKey = (userId: number, libraryId: number) => `rc-library-layout:${userId}:${libraryId}`;

export function readLayout(storage: Storage_ | undefined, key: string): Layout | null {
  try {
    const v = storage?.getItem(key);
    return v === "titles" || v === "series" || v === "comics" ? v : null;
  } catch {
    return null;
  }
}

export function writeLayout(storage: Storage_ | undefined, key: string, layout: Layout): void {
  try {
    storage?.setItem(key, layout);
  } catch {
    /* storage unavailable */
  }
}

// --- the search results' sort (Home) ---------------------------------------------------------------------------------

/** [value, label, the series list's sort, the files list's sort] */
export const SEARCH_SORTS = [
  ["relevance", "Best match", "relevance", "relevance"],
  ["name", "Series name", "name", "series"],
  ["year_asc", "Run start (oldest first)", "year_asc", "year_asc"],
  ["year_desc", "Run start (newest first)", "year_desc", "year_desc"],
  ["release_asc", "Release year (oldest first)", "release_asc", "release_asc"],
  ["release_desc", "Release year (newest first)", "release_desc", "release_desc"],
  ["title", "Title", "name", "title"],
  ["added_desc", "Recently added", "added_desc", "added_desc"],
] as const;
export type SearchSort = (typeof SEARCH_SORTS)[number][0];
export const searchSortKey = (userId: number) => `rc-search-sort:${userId}`;

export function readSearchSort(storage: Storage_ | undefined, key: string): SearchSort {
  try {
    const v = storage?.getItem(key);
    return (SEARCH_SORTS.find((s) => s[0] === v)?.[0] ?? "relevance") as SearchSort;
  } catch {
    return "relevance";
  }
}

export function writeSearchSort(storage: Storage_ | undefined, key: string, sort: SearchSort): void {
  try {
    storage?.setItem(key, sort);
  } catch {
    /* storage unavailable */
  }
}

/** The API sorts of the two result lists for a search sort. */
export function searchSorts(sort: string): { series: string; comics: string } {
  const row = SEARCH_SORTS.find((s) => s[0] === sort) ?? SEARCH_SORTS[0];
  return { series: row[2], comics: row[3] };
}

// --- Home's search results: comics and manga as series or volumes ----------------------------------------------------

/** Library kinds whose search hits get the Series / Volumes switch and the format chips on Home. */
export const COMIC_KINDS = ["comic", "manga"] as const;
export const searchLayoutKey = (userId: number) => `rc-search-layout:${userId}`;

type LibraryRef = { id: number; name: string; kind: string; is_dump?: boolean };

/** The kinds of the user's libraries (the Dump left out), split into comics and manga and the rest. */
export function searchKinds(libraries: readonly LibraryRef[] | undefined): { comic: string[]; other: string[] } {
  const kinds = [...new Set((libraries ?? []).filter((l) => !l.is_dump).map((l) => l.kind))];
  return {
    comic: COMIC_KINDS.filter((k) => kinds.includes(k)),
    other: kinds.filter((k) => !(COMIC_KINDS as readonly string[]).includes(k)),
  };
}

/** The search results' layout: the address names it, else the one picked last (this browser), else Series. */
export function searchLayout(value: string | null | undefined, remembered: Layout | null): Layout {
  return value === "series" || value === "comics" ? value : remembered ?? "series";
}

/** The format chips of the comic and manga hits: the chips of every kind present, each once, comics' order first. */
export function searchFormatChips(kinds: readonly string[]): readonly (readonly [string, string])[] {
  const out: (readonly [string, string])[] = [];
  for (const kind of COMIC_KINDS) {
    if (!kinds.includes(kind)) continue;
    for (const chip of formatChips(kind)) if (!out.some(([f]) => f === chip[0])) out.push(chip);
  }
  return out;
}

/** The heading of the comic and manga hits (English, for t()). */
export function searchBlockTitle(kinds: readonly string[]): string {
  const comic = kinds.includes("comic");
  const manga = kinds.includes("manga");
  return comic && manga ? "Comics and manga" : manga ? "Manga" : "Comics";
}

/** The libraries an "Open in" button goes to: the comic and manga libraries holding hits, in the order of the
 *  library list; with no hits counted, the only comic or manga library when there is just one. The Dump never. */
export function openInLibraries<L extends LibraryRef>(libraries: readonly L[] | undefined,
                                                      withHits: Iterable<number>): L[] {
  const own = (libraries ?? []).filter((l) => !l.is_dump && (COMIC_KINDS as readonly string[]).includes(l.kind));
  const hit = new Set(withHits);
  const found = own.filter((l) => hit.has(l.id));
  return found.length ? found : own.length === 1 ? own : [];
}

/** The library page with the search results' text, layout, formats and sort: the library's own sort of that layout
 *  (a series list has no release year: its release orders are the run's start, services/browse_sort.py) and only
 *  the formats the library offers (a saved view refuses the others). The layout is always named, so the layout
 *  remembered for that library does not replace it. */
export function openInLink(library: { id: number; kind: string }, params: { q: string; layout: Layout; format: string;
                                                                             sort: string }): string {
  const sorts = searchSorts(params.sort);
  let sort: string = params.layout === "comics" ? sorts.comics : sorts.series;
  if (params.layout === "series") sort = sort.replace(/^release_/, "year_");
  const offered = formatChips(library.kind).map(([f]) => f);
  const format = parseFormats(params.format).filter((f) => offered.includes(f)).join(",");
  return viewLink(library.id, { view: params.layout, q: params.q.trim(), format, sort });
}
