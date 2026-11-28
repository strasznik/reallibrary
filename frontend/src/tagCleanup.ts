// 0.53 (tag cleanup): the Tags page's "Tag cleanup proposals" (services/tag_cleanup.py). Groups by rule,
// each a tick-all; "Apply selected" sends the ticked rows as one job. Logic here, tested by
// scripts/test-tag-cleanup.mjs; the labels are English keys translated in locales/pl.ts.

export type CleanupAction = "merge" | "rename" | "delete";

export interface CleanupRow {
  name: string;
  kind: string;
  rule: string;
  action: CleanupAction;
  target: string | null;
  comics: number;
  books: number;
  source: string;
  note: string | null;
}

export interface CleanupGroup {
  rule: string;
  action: CleanupAction;
  rows: CleanupRow[];
}

export interface CleanupListing {
  groups: CleanupGroup[];
  tags: number;
  unreviewed: number;
  rejected: number;
  jobs: Record<string, string>;
}

/** What each group is, in plain words (English keys; Polish in locales/pl.ts). */
export const RULE_LABELS: Record<string, string> = {
  same_name: "Merge: the same name as a character, team or place",
  series_of: "Merge: a series of a character or team",
  named_after: "Merge: a title named after a character or team (check)",
  polish: "Merge: English book tags into Polish ones",
  ai_merge: "Merge: the AI's proposals",
  keep: "Turn into a proper tag (character, team, universe)",
  ai_keep: "Turn into a proper tag: the AI keeps these",
  marker: "Delete: markers of other programs",
  numbered: "Delete: issue numbers and scan notes",
  collection: "Delete: collected editions and runs by a creator",
  publisher: "Delete: publishers",
  creator: "Delete: creators",
  generic: "Delete: plain words",
  ai_delete: "Delete: the AI's proposals",
};

/** 0.53: the groups ticked when the list opens (clear-cut rules); the judgment groups (keep, series_of,
 * named_after), creators, plain words and the AI's proposals stay unticked until the user ticks them. */
export const SAFE_RULES = ["marker", "numbered", "collection", "publisher", "same_name", "polish"];

/** The rows of the safe groups: the selection the list opens with. */
export function defaultSelection(listing: CleanupListing): Set<string> {
  return new Set(listing.groups.filter((g) => SAFE_RULES.includes(g.rule)).flatMap((g) => g.rows.map((r) => rowKey(r))));
}

export const rowKey = (r: Pick<CleanupRow, "name">) => r.name;

/** The selected rows of a listing, in its order. */
export function selectedRows(listing: CleanupListing, selected: Set<string>): CleanupRow[] {
  return listing.groups.flatMap((g) => g.rows.filter((r) => selected.has(rowKey(r))));
}

/** The body of POST /tags/cleanup-proposals/apply. */
export function applyBody(rows: CleanupRow[]) {
  return { items: rows.map((r) => ({ name: r.name, action: r.action, target: r.action === "delete" ? null : r.target })) };
}

/** Ticks every row of a group, or unticks them all when all were ticked. */
export function toggleGroup(group: CleanupGroup, selected: Set<string>): Set<string> {
  const next = new Set(selected);
  const all = group.rows.length > 0 && group.rows.every((r) => next.has(rowKey(r)));
  for (const r of group.rows) {
    if (all) next.delete(rowKey(r));
    else next.add(rowKey(r));
  }
  return next;
}

export function groupState(group: CleanupGroup, selected: Set<string>): "all" | "some" | "none" {
  const n = group.rows.filter((r) => selected.has(rowKey(r))).length;
  return n === 0 ? "none" : n === group.rows.length ? "all" : "some";
}

/** Totals of a selection: tags per action and the comics they are on. */
export function totals(rows: CleanupRow[]) {
  const out = { merge: 0, delete: 0, comics: 0 };
  for (const r of rows) {
    if (r.action === "delete") out.delete += 1;
    else out.merge += 1;
    out.comics += r.comics;
  }
  return out;
}
