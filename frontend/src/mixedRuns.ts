// "Series with mixed runs" (components/MixedRuns.tsx) while the AI checks run: the server is asked which series still
// wait, and only the rows that got their answer are loaded again. Pure: scripts/test-mixed-runs.mjs.
import type { MixedRunsPage } from "./api";

/** more answered rows than this at once (the tab was hidden for an hour): the whole list is loaded instead */
const MOST_ROWS = 50;

/** The listed series whose check has been answered since the list was loaded. */
export const answered = (page: MixedRunsPage, waiting: readonly number[]): number[] =>
  page.series.filter((r) => r.check?.status === "pending" && !waiting.includes(r.id)).map((r) => r.id);

/** The last check was answered (a split can have made series that belong in the list), or many at once. */
export const loadAll = (page: MixedRunsPage, ids: readonly number[]): boolean =>
  ids.length >= page.pending || ids.length > MOST_ROWS;

/** The list with the rows of these series as they are now; one that is no longer mixed is gone from it. */
export function withRows(page: MixedRunsPage, ids: readonly number[], now: MixedRunsPage): MixedRunsPage {
  const rows = new Map(now.series.map((r) => [r.id, r]));
  const series = page.series.flatMap((r) => (ids.includes(r.id) ? (rows.get(r.id) ?? []) : r));
  return { series, pending: series.filter((r) => r.check?.status === "pending").length };
}
