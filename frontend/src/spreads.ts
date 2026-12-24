/**
 * Which pages stand on the screen together in the comic reader. Two in the double page mode, except the cover and
 * wide pages (a spread drawn as one picture), which stand alone. Which pages are wide is known only once their
 * pictures came, so a pair may split while it is on the screen.
 */
export function spreadsOf(count: number, double: boolean, wide: (page: number) => boolean): number[][] {
  if (!double) return Array.from({ length: count }, (_, n) => [n]);
  const out: number[][] = [];
  if (count > 0) out.push([0]);
  let k = 1;
  while (k < count) {
    if (wide(k) || k + 1 >= count || wide(k + 1)) {
      out.push([k]);
      k += 1;
    } else {
      out.push([k, k + 1]);
      k += 2;
    }
  }
  return out;
}

/** The page to go to for the spread before or after. Going back it is the spread's last page: when the pair splits,
 *  that one stays on the screen and the other is next, so no page is passed over. */
export function pageOf(spread: number[], delta: 1 | -1): number {
  return delta > 0 ? spread[0] : spread[spread.length - 1];
}
