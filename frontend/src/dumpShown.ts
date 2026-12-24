/**
 * An accept files what its card showed. Every card of the list carries `shown`, a short mark of the proposal as the
 * server gave it; the accept sends the marks back, and the server leaves out a file whose proposal a background job
 * changed since (`changed` in the answer).
 */
import type { QueryClient } from "@tanstack/react-query";

interface Card {
  id: number;
  shown?: string | null;
}

/** proposal id -> the mark of its card, for the files accepted now; a card without one is not compared */
export function shownOf(items: readonly Card[] | undefined, ids: readonly number[]): Record<number, string> {
  const wanted = new Set(ids);
  return Object.fromEntries((items ?? []).filter((i) => wanted.has(i.id) && i.shown).map((i) => [i.id, i.shown as string]));
}

/**
 * The user's own change was sent: the other cards of the frame follow it on the server, so the marks on this page are
 * old by the user's own hand. They are dropped until the next list, which is asked for now.
 */
export function dumpEdited(qc: Pick<QueryClient, "setQueriesData" | "invalidateQueries">): void {
  qc.setQueriesData<{ items: Card[] }>({ queryKey: ["dump"] }, (d) =>
    d && { ...d, items: d.items.map((i) => (i.shown ? { ...i, shown: null } : i)) });
  void qc.invalidateQueries({ queryKey: ["dump"] });
}
