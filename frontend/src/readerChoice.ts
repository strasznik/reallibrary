// Which reader /read/:id opens (ReadRoute), which downloads are kept whole (offline.ts) and when the EPUB reader's
// chunk is fetched ahead (App.tsx). The rule must not look at the library's kind only: the Dump is a "comic"
// library, so an EPUB opened from it would go to the page reader. A Dump file the
// server read as an e-book has format "book" (scanner._read_book); the server keeps it whole offline for the same
// reason (services/offline.mode "file"). An EPUB of images in Dump/Comics or Dump/Manga is read as a comic archive
// (another format) and stays in the page reader.
// No imports: scripts/test-reader-choice.mjs runs this file directly.

/** 0.51: a book can be a comic archive, read page by page (backend: books.BOOK_ARCHIVE_EXTS) */
export const BOOK_ARCHIVE = [".cbz", ".cbr", ".cb7", ".cbt"];
/** Read in the browser; every other book format is downloaded. */
export const READABLE_BOOK = [".epub", ".kepub", ".pdf", ...BOOK_ARCHIVE];
export const EPUB_EXTS = [".epub", ".kepub"];

export interface ReaderFacts {
  library_kind: string | null;
  format: string;
  file_ext: string;
  /** ComicDetail has it; a summary without it is never a Dump file here */
  is_dump?: boolean;
}

/** An e-book: a file of the Books or Magazines library, or a Dump file the server read as an e-book. */
export function isBookFile(c: ReaderFacts): boolean {
  return c.library_kind === "book" || c.library_kind === "magazine" || (!!c.is_dump && c.format === "book");
}

/** An EPUB book: read by the EPUB reader, stored whole in the browser. */
export function isEpubBook(c: ReaderFacts): boolean {
  return isBookFile(c) && EPUB_EXTS.includes(c.file_ext);
}

export type ReaderKind = "book" | "download" | "pages";

/** "book" = the EPUB reader, "download" = a book format the browser cannot show (or an attachment), "pages" = the
 *  page reader (comics, manga, PDFs, books in comic archives). */
export function readerFor(c: ReaderFacts): ReaderKind {
  if (isEpubBook(c)) return "book";
  if (isBookFile(c) && (c.format === "attachment" || !READABLE_BOOK.includes(c.file_ext))) return "download";
  return "pages";
}

/** Where the reader's Back goes when there is no page of this app to go back to: the Dump for a Dump file (the
 *  Dump's Preview buttons open it), else the item's page. */
export function backPath(c: { id: number; is_dump?: boolean }): string {
  return c.is_dump ? "/dump" : `/comic/${c.id}`;
}
