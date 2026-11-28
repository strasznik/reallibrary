/** 0.79: universes of books (books may also belong to a universe, e.g. the Witcher universe or the Metro universe).
 *  A universe groups book series (cycles, or a book's own title) across authors: the Dump card's "Universe", the
 *  Books filter, the universe page (its books grouped by cycle) and the link on book and series pages. The server
 *  (services/book_universes.py) keeps the spelling. Checked by scripts/test-book-universes.mjs. */

/** The universe page of a name. */
export function universePath(name: string): string {
  return `/universe/${encodeURIComponent(name)}`;
}

/** The Dump edit of the card's Universe field: the typed name, "" = no universe of the user's. */
export function universeChange(value: string): { universe: string } {
  return { universe: value.replace(/\s+/g, " ").trim() };
}

/** What the card's field shows: the card's value; the placeholder: the universe of the library series it joins. */
export function universeShown(item: { universe?: string | null }): string | null {
  return item.universe || null;
}

type Book = { id: number; series_id: number | null; series_name: string; title: string | null; number: string | null };

/** `key`: unique per group (0.90, the React key): `id:<series id>`, `name:<folded name>` for a cycle without a series
 *  row, `alone` for the books without a cycle (series_id alone repeated null). */
export type UniverseGroup<T extends Book> = { key: string; series_id: number | null; name: string | null; books: T[] };

const key = (s: string | null | undefined) =>
  (s ?? "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");

/** A book in a cycle: its series is more than its own title, or it has a volume number. */
export function inCycle(book: Book): boolean {
  return !!book.number || (!!book.series_name && key(book.series_name) !== key(book.title));
}

/** The universe page: one group per cycle (by name, books in the server's order), then the books without a cycle as
 *  one last group (name null), by title. */
export function universeGroups<T extends Book>(books: T[]): UniverseGroup<T>[] {
  const cycles = new Map<string, UniverseGroup<T>>();
  const alone: T[] = [];
  for (const b of books) {
    if (!inCycle(b)) {
      alone.push(b);
      continue;
    }
    const k = b.series_id != null ? `id:${b.series_id}` : `name:${key(b.series_name)}`;
    const group = cycles.get(k) ?? { key: k, series_id: b.series_id, name: b.series_name, books: [] };
    group.books.push(b);
    cycles.set(k, group);
  }
  const out = [...cycles.values()].sort((a, b) => (a.name ?? "").localeCompare(b.name ?? "", undefined, { sensitivity: "base" }));
  if (alone.length) {
    alone.sort((a, b) => (a.title ?? a.series_name).localeCompare(b.title ?? b.series_name, undefined, { sensitivity: "base" }));
    out.push({ key: "alone", series_id: null, name: null, books: alone });
  }
  return out;
}
