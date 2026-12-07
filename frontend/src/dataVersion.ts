// 1.7: the library's data changed by something other than this page: an AI client's write through the MCP endpoint
// (backend services/data_version.py). Every /api/ answer carries the header X-Data-Version; the jobs dock polls
// /api/jobs/active every 15 s on every page, so an open tab sees a new value within seconds and refreshes what such a
// write can change: items, series, tags, Home, the read-later queue, favourites, shelves and reading state. The first
// value a tab sees is only remembered. Pure (no React), checked by scripts/test-data-version.mjs.
import type { QueryClient } from "@tanstack/react-query";

export const DATA_VERSION_HEADER = "X-Data-Version";
export const DATA_CHANGED_EVENT = "rc:data-changed";

/** the query roots an AI client's write can change (the write tools: metadata, tags, reading state, lists) */
export const DATA_QUERIES: readonly string[] = [
  "comics", "comic", "series", "series-detail", "home", "libraries", "tags", "authors", "author", "next", "publishers",
  "missing", "stats-kinds", "lists", "list-marks", "shelves", "book-shelves", "reading-stats", "suggest",
];

let last: string | null = null;

/** Remembers the value of an answer; true when it differs from the one seen before (a change to refresh for). */
export function noteDataVersion(value: string | null | undefined): boolean {
  if (!value) return false;
  const changed = last !== null && value !== last;
  last = value;
  return changed;
}

/** tests: forget the value seen */
export function resetDataVersion(): void {
  last = null;
}

/** Refreshes the queries an AI client's write can have changed (never the sign-in state). */
export function refreshAfterDataChange(qc: Pick<QueryClient, "invalidateQueries">): void {
  const roots = new Set(DATA_QUERIES);
  qc.invalidateQueries({ predicate: (q) => roots.has(String(q.queryKey[0])) });
}
