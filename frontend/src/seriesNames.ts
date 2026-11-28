// 0.52: Admin -> Libraries -> "Tidy series names". The server proposes one name per series key
// (GET /admin/series-names: renames, merges, kept); this module turns the answer into the rows shown and the bodies of
// POST /admin/series-names/apply ("Rename" per row, "Rename all") and POST /series/merge (one merge per row: never
// all at once). Checked by scripts/test-series-names.mjs.

export interface SeriesRow {
  id: number;
  name: string;
  year: number | null;
  comics: number;
  library_id: number;
  library: string;
}

export type RenameWhy = "owner" | "dictionary" | "comicvine" | "style" | "common";

export interface RenameProposal extends SeriesRow {
  to: string;
  why: RenameWhy;
}

export interface MergeProposal {
  target: SeriesRow;
  sources: SeriesRow[];
  why: "same_run" | "line" | "masterworks" | "omnibus";
  /** the name the series has after the merge (the target's) */
  name: string;
  /** "line": the volume subtitle that leaked into the source's name */
  title?: string;
}

export interface KeptKey {
  key: string;
  names: string[];
  reason: "other_title" | "owner_names" | "line_pinned";
}

/** 0.56: one character's books in a series named only after a line ("Marvel Masterworks"). */
export interface SplitGroup {
  name: string;
  key: string;
  comic_ids: number[];
  /** the library series of that name the books join; null: a new series */
  joins: { id: number; name: string } | null;
}

export interface SplitProposal extends SeriesRow {
  groups: SplitGroup[];
}

/** 0.67: a series named "X Omnibus" that becomes "X" (no "X" series it would join is there). */
export interface OmnibusRename extends SeriesRow {
  to: string;
}

export interface SeriesNamesPlan {
  renames: RenameProposal[];
  merges: MergeProposal[];
  kept: KeptKey[];
  /** 0.56; missing in an answer of an older server */
  splits?: SplitProposal[];
  /** 0.67; missing in an answer of an older server */
  omnibus?: OmnibusRename[];
}

/** English keys of the "why" column (translated by the caller with t()). */
export const RENAME_WHY: Record<RenameWhy, string> = {
  owner: "Your name of this series elsewhere",
  dictionary: "Marvel/DC title",
  comicvine: "ComicVine name",
  style: "Better written spelling",
  common: "Most common spelling",
};

export const MERGE_WHY: Record<MergeProposal["why"], string> = {
  same_run: "Same name and start year",
  line: "A volume of the collection line",
  masterworks: "Same Masterworks line, the volume numbers do not overlap",
  omnibus: "“Omnibus” is the format, not part of the name",
};

export const KEPT_WHY: Record<KeptKey["reason"], string> = {
  other_title: "Different titles",
  owner_names: "You named them differently",
  line_pinned: "Named only after the line, but you named or merged it",
};

/** The rows still to do: the ones applied in this visit are left out. */
export function openRenames(plan: SeriesNamesPlan, done: ReadonlySet<number>): RenameProposal[] {
  return plan.renames.filter((r) => !done.has(r.id));
}

/** The body of POST /admin/series-names/apply for some rows (one row, or every open one for "Rename all"). */
export function renameBody(rows: RenameProposal[]): { items: { series_id: number; name: string }[] } {
  return { items: rows.map((r) => ({ series_id: r.id, name: r.to })) };
}

/** The body of POST /series/merge for one proposal: the user's merge (it pins the target, Undo on its page). */
export function mergeBody(m: MergeProposal): { target_id: number; source_ids: number[]; kind: "merge" } {
  return { target_id: m.target.id, source_ids: m.sources.map((s) => s.id), kind: "merge" };
}

export function mergeKey(m: MergeProposal): string {
  return `${m.target.id}:${m.sources.map((s) => s.id).join(",")}`;
}

/** Comics the renames touch (shown on "Rename all"). */
export function renameTotals(rows: RenameProposal[]): { series: number; comics: number } {
  return { series: rows.length, comics: rows.reduce((n, r) => n + r.comics, 0) };
}

/** 0.56: the body of POST /admin/series-names/split: the groups as the list showed them (a stale list gets 409). */
export function splitBody(p: SplitProposal): { series_id: number; groups: number[][] } {
  return { series_id: p.id, groups: p.groups.map((g) => g.comic_ids) };
}

/** 0.67: the body of POST /admin/series-names/omnibus for one row (the name the list showed; a stale list gets 409). */
export function omnibusBody(r: OmnibusRename): { series_id: number; name: string } {
  return { series_id: r.id, name: r.to };
}

