// A long list in an admin, tool or review panel is folded until the user opens it (components/FoldedList.tsx).
// Pure logic: scripts/test-folded-list.mjs checks it.

/** Lists of up to this many rows are shown open: a short list is not worth a tap. */
export const FOLD_AT = 10;

/** A list of ``count`` rows is folded when it is longer than ``at``. */
export function folds(count: number, at: number = FOLD_AT): boolean {
  return Number.isFinite(count) && count > at;
}

/** Once a list was shown folded it stays a fold while the panel lives: a list that shrinks below the threshold
 *  while the user works through it (apply, merge, undo) must not jump from a fold to an open list and back. */
export function keepsFold(wasFolded: boolean, count: number, at: number = FOLD_AT): boolean {
  return wasFolded || folds(count, at);
}

/** Whether a fold starts open: a list the user just asked for with a click ("Show", "Show proposals", "Look in the
 *  trash folder") opens with it, since that click was the opening; otherwise as left in this tab, else closed. */
export function startsOpen(requested: boolean | undefined, remembered: boolean): boolean {
  return !!requested || remembered;
}

/** The part of the browser storage this needs; sessionStorage in the app, a fake in the tests. */
export interface FoldStore {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

const PREFIX = "fold:";

/** Whether the fold named ``id`` was left open in this tab. No id, no storage or a storage that throws
 *  (a private window, blocked site data): closed. */
export function rememberedOpen(store: FoldStore | null | undefined, id: string | undefined): boolean {
  if (!store || !id) return false;
  try {
    return store.getItem(PREFIX + id) === "1";
  } catch {
    return false;
  }
}

/** Remembers an opened fold for this tab; a closed one is forgotten (closed is the default). */
export function rememberOpen(store: FoldStore | null | undefined, id: string | undefined, open: boolean): void {
  if (!store || !id) return;
  try {
    if (open) store.setItem(PREFIX + id, "1");
    else store.removeItem(PREFIX + id);
  } catch {
    // storage full or blocked: the fold just starts closed next time
  }
}
