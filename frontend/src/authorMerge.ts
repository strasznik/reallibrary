// 0.56: "Authors to merge" (Admin -> Libraries -> Naming). Pure helpers, checked by
// scripts/test-author-merge.mjs.
import type { AuthorMergeProposal } from "./api";

/** Why two authors can be one person (English keys of locales/pl.ts). */
export const MERGE_WHY: Record<AuthorMergeProposal["why"], string> = {
  same: "The same name written another way",
  initials: "Initials of the same name",
  surname: "The same surname, one name has no given name",
};

/** The rows still open: not merged, not marked "different people" in this view. Clear rows first. */
export function openRows(rows: AuthorMergeProposal[], done: Set<string>): AuthorMergeProposal[] {
  return rows.filter((r) => !done.has(r.key)).sort((a, b) => Number(a.ambiguous) - Number(b.ambiguous));
}

/** After a merge, rows naming the source (gone now) leave the list too. */
export function afterMerge(rows: AuthorMergeProposal[], merged: AuthorMergeProposal): Set<string> {
  const gone = merged.source.id;
  return new Set(rows.filter((r) => r.key === merged.key || r.source.id === gone || r.target.id === gone).map((r) => r.key));
}

/** The merge body: the suggested target stays, unless the user swapped the row. */
export function mergeBody(row: AuthorMergeProposal, swapped: boolean): { target_id: number; source_id: number } {
  return swapped ? { target_id: row.source.id, source_id: row.target.id } : { target_id: row.target.id, source_id: row.source.id };
}
