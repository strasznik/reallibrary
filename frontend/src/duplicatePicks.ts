import type { DuplicateGroup } from "./api";
import { pagesShown } from "./bookPages";

type Member = Pick<DuplicateGroup["members"][number], "id" | "file_size" | "protected" | "refused" | "file_ext" | "page_count" | "est_pages">;
type Group = { id: number; reason: DuplicateGroup["reason"]; best_id?: number | null; members: Member[] };

const PAGES_APART = 0.05;
const PAGES_APART_MIN = 4; // covers and scanner's pages: the same issue often has a few more

/** Two files whose real page counts say they are not the same content (another volume, another split of a run). */
export function otherLength(a: Member, b: Member): boolean {
  const [x, y] = [pagesShown(a), pagesShown(b)];
  if (!x || !y || x.unit !== "pages" || y.unit !== "pages") return false;
  return Math.abs(x.n - y.n) > Math.max(PAGES_APART_MIN, PAGES_APART * Math.max(x.n, y.n));
}

/** "Select smaller files" in one group: every copy but the largest (of equal ones the best copy stays). Also in a group
 *  of two series, which "Select all" leaves alone: the user asks for exactly this. ``left``: smaller files that are not
 *  ticked, because their length differs too much or because they are the copy marked "Best quality" (a smaller file with
 *  sharper pages). A protected file (in a group of two series: one the server would refuse) is never ticked and never
 *  counts as the copy that stays, so another language or another format never replaces a file. */
export function smallerFiles(g: Group): { ids: number[]; left: number[] } {
  const pool = g.members.filter((m) => !(g.reason === "other_series" ? m.refused : m.protected));
  if (pool.length < 2) return { ids: [], left: [] };
  const keep = pool.reduce((a, b) => {
    const d = (b.file_size || 0) - (a.file_size || 0);
    return d > 0 || (d === 0 && b.id === g.best_id) ? b : a;
  });
  const rest = pool.filter((m) => m.id !== keep.id);
  const compare = (m: Member) => m.id === g.best_id || otherLength(m, keep);
  return { ids: rest.filter((m) => !compare(m)).map((m) => m.id), left: rest.filter(compare).map((m) => m.id) };
}

/** The same over the shown groups; a group with a tick already is decided by hand and stays as it is. */
export function smallerPicks(groups: Group[], choice: Record<number, Set<number>>) {
  const picks: Record<number, Set<number>> = {};
  let files = 0;
  let left = 0;
  for (const g of groups) {
    if (choice[g.id]?.size) continue;
    const s = smallerFiles(g);
    left += s.left.length ? 1 : 0;
    if (!s.ids.length) continue;
    picks[g.id] = new Set(s.ids);
    files += s.ids.length;
  }
  return { picks, files, left };
}

/** Groups in which the copy marked "Best quality" is ticked while another copy stays. */
export function bestTicked(groups: Group[], choice: Record<number, Set<number>>): number {
  return groups.filter((g) => {
    const s = choice[g.id];
    return !!s && g.best_id != null && s.has(g.best_id) && g.members.some((m) => !s.has(m.id));
  }).length;
}
