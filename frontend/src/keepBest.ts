// 0.51: "Keep the best, trash the rest" on the Duplicates page. The server plans each group
// (POST /duplicates/keep-best/preview: the best version stays, protected copies stay, the rest goes to the trash); the
// preview lets the user untick groups. This module turns the plan and the unticked groups into the totals shown and
// the body of POST /duplicates/keep-best. Checked by scripts/test-keep-best.mjs.

export interface KeepBestEntry {
  comic_id: number;
  file_size: number;
  /** why a copy stays (another format of a book, an attachment, another language, ...); null for the best one */
  reason: string | null;
}

export interface KeepBestPlan {
  group_id: number;
  reason: string;
  best_id: number | null;
  /** no copy beats another: the first one stays (a library copy before a Dump copy) */
  tie: boolean;
  keep: KeepBestEntry[];
  trash: KeepBestEntry[];
  size: number;
}

export interface KeepBestPreview {
  groups: KeepBestPlan[];
  files: number;
  size: number;
  with_work: number;
}

export interface KeepBestTotals {
  /** groups ticked that send at least one file to the trash */
  groups: number;
  files: number;
  size: number;
  /** copies that stay although they are not the best (protected), in the ticked groups */
  protectedKept: number;
}

/** Groups with nothing to move (every other copy protected) are never sent; unticked ones neither. */
export function chosenPlans(plans: KeepBestPlan[], unticked: ReadonlySet<number>): KeepBestPlan[] {
  return plans.filter((p) => p.trash.length > 0 && !unticked.has(p.group_id));
}

export function keepBestTotals(plans: KeepBestPlan[], unticked: ReadonlySet<number>): KeepBestTotals {
  const chosen = chosenPlans(plans, unticked);
  return {
    groups: chosen.length,
    files: chosen.reduce((n, p) => n + p.trash.length, 0),
    size: chosen.reduce((n, p) => n + p.trash.reduce((k, x) => k + (x.file_size || 0), 0), 0),
    protectedKept: chosen.reduce((n, p) => n + p.keep.filter((x) => x.reason).length, 0),
  };
}

/** The body of POST /duplicates/keep-best: per ticked group the copies the preview showed going (never the best). */
export function keepBestBody(plans: KeepBestPlan[], unticked: ReadonlySet<number>) {
  return {
    groups: chosenPlans(plans, unticked).map((p) => ({
      group_id: p.group_id,
      comic_ids: p.trash.map((x) => x.comic_id).filter((id) => id !== p.best_id),
    })),
  };
}

/** Ticks or unticks one group (a new set: React state). */
export function toggleGroup(unticked: ReadonlySet<number>, groupId: number): Set<number> {
  const next = new Set(unticked);
  if (next.has(groupId)) next.delete(groupId);
  else next.add(groupId);
  return next;
}

/** "Untick all" / "Tick all" over the groups with something to move. */
export function setAllGroups(plans: KeepBestPlan[], ticked: boolean): Set<number> {
  return ticked ? new Set() : new Set(plans.filter((p) => p.trash.length > 0).map((p) => p.group_id));
}

type T = (text: string, params?: Record<string, string | number>) => string;

/** The toast after the user's yes: the job queued, and how many files changed since the preview (they stay). */
export function keepBestToast(res: { queued: number; dropped?: unknown[] }, t: T): string {
  const queued = t("Moving {n} file(s) to the trash — progress in the jobs panel", { n: res.queued });
  const dropped = res.dropped?.length ?? 0;
  return dropped ? `${queued}. ${t("{n} file(s) changed since the preview and stay", { n: dropped })}` : queued;
}
