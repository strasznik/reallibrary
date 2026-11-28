// Pages of an e-book (an EPUB's chapter count is not its page count).
// What page_count holds depends on the file type (backend services/book_pages.py, sent as pages_kind):
// "pages" = real pages (comics, PDF, DJVU), "chapters" = an EPUB's spine documents, "none" = nothing (MOBI, FB2:
// always 1). A reflowable e-book's pages are an estimate from its text length (est_pages, 1800 characters a page).
// No imports: scripts/test-book-pages.mjs runs this file directly.

export type PagesKind = "pages" | "chapters" | "none";

export interface PageFacts {
  page_count?: number | null;
  pages_kind?: PagesKind | null;
  est_pages?: number | null;
  /** only to tell the kind when the server did not (a book kept offline by an older version) */
  file_ext?: string | null;
  file_name?: string | null;
}

/** What to print for a file's length: real pages, an estimate ("~312 pages"), chapters, or nothing. */
export type PagesShown = { unit: "pages" | "estimate" | "chapters"; n: number } | null;

export const STANDARD_PAGE = 1800;
const CHAPTER_EXTS = [".epub", ".kepub"];
const NO_PAGE_EXTS = [".mobi", ".azw", ".azw3", ".prc", ".pdb", ".fb2", ".fb2.zip", ".txt", ".rtf", ".docx", ".odt", ".html", ".htm"];

export function pagesKind(p: PageFacts): PagesKind {
  if (p.pages_kind) return p.pages_kind;
  const name = (p.file_ext || p.file_name || "").toLowerCase();
  if (CHAPTER_EXTS.some((e) => name.endsWith(e))) return "chapters";
  if (NO_PAGE_EXTS.some((e) => name.endsWith(e))) return "none";
  return "pages";
}

/** A reflowable e-book: no real pages, so no "KB/page" and no pixel size as its quality. */
export function isReflowable(p: PageFacts): boolean {
  return pagesKind(p) !== "pages";
}

export function pagesShown(p: PageFacts): PagesShown {
  const kind = pagesKind(p);
  const n = p.page_count ?? 0;
  if (kind === "pages") return { unit: "pages", n };
  if (p.est_pages && p.est_pages > 0) return { unit: "estimate", n: p.est_pages };
  if (kind === "chapters" && n > 0) return { unit: "chapters", n };
  return null; // a MOBI's "1 page", an EPUB that was not read: nothing to say
}

/** The number a table sorts "by pages" with: an e-book by its estimate (unknown: 0), never by its chapters. */
export function pagesSortValue(p: PageFacts): number {
  return pagesKind(p) === "pages" ? (p.page_count ?? 0) : (p.est_pages ?? 0);
}
