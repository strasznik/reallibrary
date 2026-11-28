// "+ New type…" at the end of every book-type
// picker (admins only; components/BookTypeAdd.tsx). Pure helpers, checked by scripts/test-book-type-add.mjs.

/** The value of the "+ New type…" option: never a type name (nobody names a type like this). */
export const NEW_BOOK_TYPE = "__new_book_type__";

/** Whether a picker's choice is "+ New type…" (opens the inline form instead of picking). */
export function isNewTypeChoice(value: string): boolean {
  return value === NEW_BOOK_TYPE;
}

/** The type the server added, in its own spelling (it trims and collapses spaces): the name in the list after the
 * add that was not there before; null when the list did not change. */
export function addedName(before: string[], after: string[]): string | null {
  const known = new Set(before);
  return after.find((name) => !known.has(name)) ?? null;
}

/** 0.77: a name already on the list (case and spaces ignored) is that type: picking it instead of adding a
 * duplicate. Null when it is new (or empty). */
export function existingType(types: string[], name: string): string | null {
  const key = (s: string) => s.trim().replace(/\s+/g, " ").toLocaleLowerCase();
  const wanted = key(name);
  if (!wanted) return null;
  return types.find((x) => key(x) === wanted) ?? null;
}

/** "Add" is offered only for a name with something in it. */
export function canAdd(name: string): boolean {
  return name.trim().length > 0;
}
