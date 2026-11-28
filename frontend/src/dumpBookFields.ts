// 0.56 (books part 1): the Dump card of a book shows Author, Title, Cycle and Volume instead of "Series name"
// and "Number / volume". A book without a cycle is its own series, named after its title (the "stand-in"): the
// Cycle field is empty then, and emptying it gives the book its stand-in series back. Pure helpers, checked by
// scripts/test-dump-book-fields.mjs.

export interface BookCardItem {
  title: string | null;
  number: string | null;
  comic: { file_name: string };
  /** the user's typed author(s), else null */
  author?: string | null;
  /** the file's own authors */
  file_authors?: string;
  /** the cycle (the proposed series when it is more than the stand-in), else null */
  book_cycle?: string | null;
}

/** The file name without its extension(s): the stand-in when a book has no title. */
export function fileStem(name: string): string {
  return name.replace(/\.fb2\.zip$/i, "").replace(/\.[^.]+$/, "");
}

export function standIn(item: BookCardItem, title?: string | null): string {
  const t = (title ?? item.title ?? "").trim();
  return t || fileStem(item.comic.file_name);
}

/** What the Author field shows: the user's value, else the file's own authors. */
export function authorShown(item: BookCardItem): string {
  return item.author ?? item.file_authors ?? "";
}

/** A typed author: "" goes back to the file's own authors (the server drops the user's value). */
export function authorChange(value: string): { author: string | null } {
  const v = value.trim();
  return { author: v || null };
}

/** A typed cycle: its name is the series; empty = no cycle (the stand-in series, no volume). */
export function cycleChange(item: BookCardItem, value: string): { series: string; number?: null } {
  const v = value.trim();
  return v ? { series: v } : { series: standIn(item), number: null };
}

/** A typed title: a book without a cycle takes it as its series too (its stand-in follows the title). */
export function titleChange(item: BookCardItem, value: string): { title: string | null; series?: string } {
  const v = value.trim();
  return item.book_cycle ? { title: v || null } : { title: v || null, series: standIn(item, v) };
}
