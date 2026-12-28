// The order by first publication (pages/ReadingOrderPage.tsx, backend services/publication_order.py): where an item stands,
// what a step up or down means, and its dates as text. No React, no texts: scripts/test-reading-order.mjs.
import type { ReadingOrder, ReadingOrderItem } from "./api";

type YearMonth = [number, number | null];

/** Every item in reading order, the undated ones last. */
export const inOrder = (o: Pick<ReadingOrder, "blocks" | "undated">): ReadingOrderItem[] => [...o.blocks.flatMap((b) => b.items), ...o.undated];

/** The neighbours of an item, across the blocks. */
export function neighbours(o: Pick<ReadingOrder, "blocks" | "undated">, id: number): { before: ReadingOrderItem | null; after: ReadingOrderItem | null } {
  const all = inOrder(o);
  const n = all.findIndex((i) => i.id === id);
  return { before: n > 0 ? all[n - 1] : null, after: n >= 0 && n + 1 < all.length ? all[n + 1] : null };
}

export interface Place {
  anchor: number;
  side: "before" | "after";
}

/** One step up or down as a place next to a neighbour. From the edge of a block it steps into the next block, over nobody. */
export function step(o: Pick<ReadingOrder, "blocks" | "undated">, id: number, way: "up" | "down"): Place | null {
  const groups = [...o.blocks.map((b) => b.items), o.undated].filter((g) => g.length);
  const g = groups.findIndex((x) => x.some((i) => i.id === id));
  if (g < 0) return null;
  const n = groups[g].findIndex((i) => i.id === id);
  if (way === "up") {
    if (n > 0) return { anchor: groups[g][n - 1].id, side: "before" };
    const last = groups[g - 1]?.at(-1);
    return last ? { anchor: last.id, side: "after" } : null;
  }
  if (n + 1 < groups[g].length) return { anchor: groups[g][n + 1].id, side: "after" };
  const first = groups[g + 1]?.[0];
  return first ? { anchor: first.id, side: "before" } : null;
}

/** "1998–2001", "1998", null. */
export function yearsText(from: number | null, to: number | null): string | null {
  if (from == null) return null;
  return to != null && to !== from ? `${from}–${to}` : String(from);
}

const monthText = ([year, month]: YearMonth, lang: string) =>
  month ? new Date(year, month - 1, 1).toLocaleDateString(lang, { month: "short", year: "numeric" }) : String(year);

/** "Apr 1998 – Jan 1999", "1998–1999", "1998": when the stories of an item were first published. */
export function publishedText(i: Pick<ReadingOrderItem, "first" | "last">, lang: string): string | null {
  if (!i.first) return null;
  const a = monthText(i.first, lang);
  const b = i.last ? monthText(i.last, lang) : a;
  if (a === b) return a;
  return !i.first[1] && !i.last?.[1] ? `${a}–${b}` : `${a} – ${b}`;
}

/** A date nobody states: worked out from the issues around it. */
export const isEstimate = (i: Pick<ReadingOrderItem, "source">) => i.source === "estimate" || i.source === "neighbours";

/** The year of the book itself, when its stories are older (or their date is not known). */
export function editionYear(i: Pick<ReadingOrderItem, "year" | "first" | "last">): number | null {
  if (!i.year) return null;
  return !i.first || i.year > (i.last ?? i.first)[0] ? i.year : null;
}

/** The writers of an item when the block's header does not name them. */
export function otherWriters(i: Pick<ReadingOrderItem, "writers">, block: readonly string[]): string[] {
  return i.writers.some((w) => block.includes(w)) ? [] : i.writers.slice(0, 2);
}

export const orderLink = (name: string, kind: string) => `/plans/order?${new URLSearchParams({ name, kind })}`;
