// 0.77: books are not comics in the editor, the Dump card and the dialogs: "Volume" instead of "Issue number /
// volume", "Title" instead of "Issue title", the creator roles that fit a book, no "(comics)" reading direction for
// a reflowable e-book, and the edition shown without the word the label already says ("Wydanie: II", not "Wydanie:
// Wydanie II"). Comics keep their own labels. Pure helpers, checked by scripts/test-book-labels.mjs.

/** A book of a Books library, or a book-format file outside Artbooks and Magazines (a magazine issue is no book). */
export function isBookItem(libraryKind: string | null | undefined, format: string | null | undefined): boolean {
  if (libraryKind === "magazine" || libraryKind === "artbook") return false;
  return libraryKind === "book" || format === "book";
}

/** E-book formats whose text flows to the screen: no page order, so no reading direction to choose. */
export const REFLOWABLE_EXTS = [".epub", ".kepub", ".mobi", ".azw", ".azw3", ".prc", ".pdb", ".fb2"];

export function isReflowable(fileExtOrName: string | null | undefined): boolean {
  const ext = (fileExtOrName ?? "").toLowerCase().match(/\.[a-z0-9]+$/)?.[0] ?? "";
  return REFLOWABLE_EXTS.includes(ext);
}

/** The edition without a leading "Wydanie" / "Edition" (the label says it): "Wydanie II" -> "II"; "Edycja polska" stays. */
export function editionShown(edition: string | null | undefined): string {
  const text = (edition ?? "").trim();
  const rest = text.replace(/^(?:wydanie|wyd\.|edition)\s+/i, "").trim();
  return rest || text;
}

/** The creator roles a book's editor offers (the server's roles; it has no translator role): author first. */
export const BOOK_ROLE_LABELS: Record<string, string> = {
  author: "Author",
  writer: "Co-author",
  editor: "Editor",
  artist: "Illustrations",
  cover: "Cover",
};

/** The roles shown at once: a book shows "author" and the roles it holds; a comic writer and artist (+ a manga's author). */
export function shownRoles(present: string[], labels: Record<string, string>, opts: { book: boolean; manga: boolean }): string[] {
  return Object.keys(labels).filter((r) =>
    present.includes(r) || (opts.book ? r === "author" : r === "writer" || r === "artist" || (r === "author" && opts.manga)),
  );
}
