// "Back to the Dump" (backend services/back_to_dump.py): the toast after the item page's button or the selection
// bar's. Pure (``t`` is passed in), so scripts/test-back-to-dump.mjs checks it with Node.

type Translate = (text: string, params?: Record<string, string | number | null | undefined>) => string;

/** The answer of POST /comics/back-to-dump (202): the job that moves the items, how many go, which may not */
export interface BackToDumpResult {
  job_id?: number | null;
  queued?: number;
  skipped?: { comic_id: number; reason: string }[];
}

/** The library kinds whose items go through the Dump as comics rows (audiobooks, videos, podcasts and articles
 *  have their own intake) */
export const DUMP_KINDS = ["comic", "manga", "artbook", "book", "magazine"];

export function canGoBackToDump(item: { is_dump?: boolean; library_kind?: string | null }, canMove: boolean): boolean {
  return !item.is_dump && canMove && DUMP_KINDS.includes(item.library_kind ?? "");
}

export function backToDumpToast(res: BackToDumpResult, t: Translate): { text: string; kind: "success" | "error" } {
  const n = res.queued ?? 0;
  const skipped = res.skipped ?? [];
  if (!skipped.length) return { text: t("Going back to the Dump: {n}", { n }), kind: "success" };
  const reasons = [...new Set(skipped.map((x) => t(x.reason)))].join("; ");
  return { text: t("Going back to the Dump: {n}; not possible for {m}: {reasons}", { n, m: skipped.length, reasons }), kind: "error" };
}
