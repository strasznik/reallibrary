// 0.55 (a book taken out of the Dump should get its type right there, on the card):
// the book type picked on a Dump card or frame (OrganizeItem.book_type, services/organizer.py). The user's pick is
// "book_type" in the item's `edited` list (locked on accept); the frame AI's proposal carries the marker
// "book_type_ai". Pure helpers, checked by scripts/test-dump-book-type.mjs.

export const BOOK_TYPE_AI = "book_type_ai";

/** The field is shown for a file going to Books, or one whose format is Book (it goes to Books on accept); never
 * for an artbook (Artbooks have no book types). */
export function showsBookType(libraryKind: string | null | undefined, format: string | null | undefined): boolean {
  if (libraryKind === "book") return true;
  // an EPUB magazine issue has the format "book" too, but no book type
  return format === "book" && libraryKind !== "artbook" && libraryKind !== "magazine";
}

/** The AI proposed the type and the user has not picked one since. */
export function bookTypeByAi(edited: string[] | null | undefined): boolean {
  return !!edited?.includes(BOOK_TYPE_AI) && !edited.includes("book_type");
}

/** The options of the select: the user's list in its order, plus the current value when it is no longer on it
 * (renamed or deleted meanwhile: shown, not lost by a re-render). */
export function bookTypeChoices(types: string[], current: string | null | undefined): string[] {
  return current && !types.includes(current) ? [...types, current] : types;
}

/** What a pick sends: a name of the list, or null for "no type" (the AI may classify the book later). */
export function bookTypeChange(value: string): { book_type: string | null } {
  return { book_type: value === "" ? null : value };
}
