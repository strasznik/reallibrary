/**
 * Long lists are drawn in portions: the first ones at once, more as the end comes near the screen. Pure logic (no React),
 * tests: scripts/test-portions.mjs
 */

/** How much of a list is drawn, kept per place in the browser's history: going back to a list draws as much as when it
 *  was left, so the browser finds the place where the user was. In memory, the last `keep` places. */
export function createDrawn(keep = 50) {
  const held = new Map<string, number>();
  return {
    get: (place: string, first: number) => held.get(place) ?? first,
    set: (place: string, count: number) => {
      held.delete(place); // the newest goes last
      held.set(place, count);
      if (held.size > keep) held.delete(held.keys().next().value!);
    },
  };
}

/** The first `count` items of a list in named parts; a part that has none of them is left out, unless it was empty. */
export function firstOf<T>(parts: readonly (readonly [string, readonly T[]])[], count: number): [string, readonly T[]][] {
  const out: [string, readonly T[]][] = [];
  let left = count;
  for (const [name, items] of parts) {
    if (items.length && left <= 0) break;
    out.push([name, items.length <= left ? items : items.slice(0, left)]);
    left -= items.length;
  }
  return out;
}

/** The pages of a list one after the other, each item once: a page read again can hold what the next one, read earlier,
 *  still has too. `starts`: where each page begins. */
export function joinPages<T extends { id: number }>(pages: readonly (readonly T[] | undefined)[]): { items: T[]; starts: number[] } {
  const items: T[] = [];
  const starts: number[] = [];
  const seen = new Set<number>();
  for (const page of pages) {
    starts.push(items.length);
    for (const item of page ?? []) {
      if (seen.has(item.id)) continue;
      seen.add(item.id);
      items.push(item);
    }
  }
  return { items, starts };
}

/** The pages with a part closer than `margin` to a screen of `height`, from the place of their first and last item. */
export function pagesNear(places: readonly { top: number; bottom: number }[], height: number, margin: number): number[] {
  return places.flatMap((p, i) => (p.bottom > -margin && p.top < height + margin ? [i] : []));
}
