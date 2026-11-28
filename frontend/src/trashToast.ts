// 0.45: the toast after "Move to trash" (a comic's button and the selection bar): what went to the trash, what
// waits as a job because another job is moving files, and what was skipped. Pure (``t`` is passed in), so
// scripts/test-trash-toast.mjs checks it with Node.

type Translate = (text: string, params?: Record<string, string | number | null | undefined>) => string;

/** 0.43: the answer of POST /comics/trash (a few comics at once) or of the job it queued (many) */
export interface BulkTrashResult {
  trashed?: number;
  queued?: number;
  skipped?: { comic_id: number; reason: string }[];
  series_ids?: number[];
  job_id?: number;
  queued_files?: number;
}

/** The answer of POST /comics/{id}/trash: 200 {trash_id}, or 202 {queued: true} (a Dump file waiting for the
 *  Dump) or 202 {queued: true, job_id} (a job is moving library files: the trash runs as a job right after it). */
export interface TrashResult {
  ok?: boolean;
  queued?: boolean;
  job_id?: number;
  trash_id?: number | null;
  /** 0.46: the comic was the last of its series, which is gone now */
  series_gone?: boolean;
}

export interface TrashToast {
  text: string;
  kind: "success" | "error";
}

export function singleTrashToast(res: TrashResult | null | undefined, t: Translate): TrashToast {
  if (res?.queued && res.job_id) return { text: t("Queued for the trash (another job is moving files)"), kind: "success" };
  return { text: t("Moved to trash"), kind: "success" };
}

export function bulkTrashToast(res: BulkTrashResult, sent: number, t: Translate): TrashToast {
  const done = (res.trashed ?? 0) + (res.queued ?? 0);
  const skipped = res.skipped ?? [];
  const reasons = [...new Set(skipped.map((x) => t(x.reason)))].join("; ");
  if (res.job_id) {
    const waiting = res.queued_files ?? Math.max(sent - done - skipped.length, 0);
    if (!done && !skipped.length) {
      return { text: t("Moving {n} comics to the trash in the background", { n: waiting }), kind: "success" };
    }
    // a few at once: part moved, then a job started moving files and the rest waits for it as a job
    return skipped.length
      ? { text: t("Moved {n} to the trash, {q} queued (another job is moving files), skipped {m}: {reasons}",
            { n: done, q: waiting, m: skipped.length, reasons }), kind: "error" }
      : { text: t("Moved {n} to the trash, {q} queued (another job is moving files)", { n: done, q: waiting }),
          kind: "success" };
  }
  return skipped.length
    ? { text: t("Moved {n} to the trash, skipped {m}: {reasons}", { n: done, m: skipped.length, reasons }), kind: "error" }
    : { text: t("Moved {n} to the trash", { n: done }), kind: "success" };
}
