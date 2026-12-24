/**
 * The lists of the "Edit coverage" dialog: one text per collected edition, a range per line. Tests:
 * scripts/test-coverage-lists.mjs
 */
export type CoverageLists = Record<number, string>;

export function coverageLists(editions: { comic_id: number; ranges: string[]; other_ranges: string[] }[]): CoverageLists {
  return Object.fromEntries(editions.map((e) => [e.comic_id, [...e.ranges, ...e.other_ranges].join("\n")]));
}

/** What to save: only the lists that differ from the ones the dialog opened with. */
export function changedCoverage(opened: CoverageLists, now: CoverageLists): { comic_id: number; collected: string[] }[] {
  return Object.keys(now)
    .map(Number)
    .filter((id) => now[id] !== (opened[id] ?? ""))
    .map((id) => ({ comic_id: id, collected: now[id].split("\n").map((x) => x.trim()).filter(Boolean) }));
}
