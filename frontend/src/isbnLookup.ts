// 0.56: a book's metadata by ISBN from the online catalogues (backend services/isbn_lookup.py). Pure helpers
// for the book page's "From ISBN" row (components/IsbnLookup.tsx), checked by scripts/test-isbn-lookup.mjs.

/** The catalogues in the backend's order; proper names, not translated. */
export const ISBN_CATALOGUES: Record<string, string> = {
  openlibrary: "Open Library",
  google: "Google Books",
  bn: "Biblioteka Narodowa",
};

/** The fields a lookup fills, with their English labels (translated by the caller). */
export const ISBN_FIELD_LABELS: Record<string, string> = {
  summary: "Description",
  year: "Year",
  publisher_name: "Publisher",
  language: "Language",
  tags: "Tags",
  authors: "Author",
  series: "Cycle",
  print_pages: "Printed pages",
  cover: "Cover",
  series_description: "Magazine description",
};

/** field -> catalogue, grouped per catalogue (catalogue order, then field order); unknown names are left out. */
export function filledBySource(fields: Record<string, string> | null | undefined): [string, string[]][] {
  const out: [string, string[]][] = [];
  for (const source of Object.keys(ISBN_CATALOGUES)) {
    const names = Object.keys(ISBN_FIELD_LABELS).filter((f) => fields?.[f] === source);
    if (names.length) out.push([source, names]);
  }
  return out;
}

/** 0.90: one ISBN catalogue's state (backend isbn_lookup.source_states, GET /admin/isbn-sources). */
export interface IsbnSourceState {
  source: string;
  label: string;
  state: "ok" | "paused" | "skipped";
  paused_until: number | null; // epoch seconds
  waiting: number; // items not settled whose last lookup missed this catalogue's answer
}

type Tr = (text: string, params?: Record<string, string | number | null | undefined>) => string;

/** "paused until 14:05 · items waiting: 12", "OK", "not asked: no API key" (``named``: "Google Books: ..."). */
export function sourceLine(s: IsbnSourceState, t: Tr, loc: string, named = true): string {
  let out: string;
  if (s.state === "skipped") out = t("not asked: no API key");
  else if (s.state === "paused" && s.paused_until) {
    out = t("paused until {time}", {
      time: new Date(s.paused_until * 1000).toLocaleString(loc, { day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" }),
    });
  } else out = t("OK");
  if (s.waiting > 0) out += " · " + t("items waiting: {n}", { n: s.waiting });
  return named ? `${ISBN_CATALOGUES[s.source] ?? s.label}: ${out}` : out;
}

/** the row is shown for a book (0.56), a library comic with an ISBN and a magazine with an ISSN. */
export function showsLookup(kind: string | undefined, isbn: string | null | undefined, issn: string | null | undefined): boolean {
  if (kind === "magazine") return !!issn;
  if (kind === "comic") return !!isbn;
  return false;
}

/** The English status line (null: the per-catalogue list says it all). ``other``: a catalogue's record was left out,
 *  because it is another book's. */
export function lookupStatus(isbn: string | null | undefined, status: string | null | undefined, filled: number, other = false): string | null {
  if (!isbn) return "Add the ISBN (Edit) to look the book up online";
  if (status === "found") return filled ? null : "Found, nothing was missing";
  if (status === "none" && other) return "The catalogue has another book under this ISBN";
  if (status === "none") return "No catalogue knows this ISBN";
  if (status === "skipped") return "Nothing was missing";
  return "Not looked up yet";
}

/** "Harbor Tales (Open Library), Night Tide (Google Books)": the books whose records were left out. */
export function otherBooks(other: Record<string, string> | null | undefined): string {
  return Object.keys(ISBN_CATALOGUES)
    .filter((source) => other?.[source])
    .map((source) => `${other![source]} (${ISBN_CATALOGUES[source]})`)
    .join(", ");
}

/** The shown cover comes from a catalogue (the "Use the file's cover" button). */
export function onlineCover(source: string | null | undefined): boolean {
  return source === "openlibrary" || source === "google";
}
