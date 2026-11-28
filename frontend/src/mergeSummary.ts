/** 0.46 (two steps): the defaults and the closing sentence of the two-step Merge series dialog, apart from
 *  React so `scripts/test-merge-summary.mjs` checks them. */

type Tr = (text: string, params?: Record<string, string | number | null | undefined>) => string;
type Tn = (n: number, one: string, other: string) => string;

export interface Candidate {
  id: number;
  name: string;
  year: number | null;
  comics: number;
  same_name: boolean;
}

/** The run of this name with the most comics (the first on a tie: the list comes in year order). */
export function defaultTarget(rows: Candidate[]): number | null {
  let best: Candidate | null = null;
  for (const r of rows) if (r.same_name && (!best || r.comics > best.comics)) best = r;
  return best ? best.id : null;
}

/** What joins by default: this series; when this series stays, the other runs of its name. */
export function defaultSources(rows: Candidate[], selfId: number, targetId: number): number[] {
  if (targetId !== selfId) return [selfId];
  return rows.filter((r) => r.same_name && r.id !== targetId).map((r) => r.id);
}

const label = (s: { name: string; year: number | null }) => (s.year ? `${s.name} (${s.year})` : s.name);

/** "Joining “X (2023) · #268”: Y (2023, #358), Z (#12) — 7 comics in all" (Polish: "Do „…” dołączą: … — 7 komiksów"). */
export function mergeSentence(target: Candidate, picked: Candidate[], t: Tr, tn: Tn): string {
  const name = `${label(target)} · #${target.id}`;
  if (!picked.length) return t("Nothing joins “{target}” yet: tick at least one series.", { target: name });
  const sources = picked.map((r) => (r.year ? `${r.name} (${r.year}, #${r.id})` : `${r.name} (#${r.id})`)).join(", ");
  const comics = picked.reduce((n, r) => n + (r.comics ?? 0), 0);
  return `${t("Joining “{target}”: {sources}", { target: name, sources })} — ${tn(comics, "1 comic", "{n} comics in all")}`;
}

/** 0.49: "Merge (N)" on a library's series grid. The selected series (in the grid's order) become the
 *  dialog's only candidates: the one with the most comics stays (the first on a tie), every other one joins.
 *  null when fewer than two are selected or they come from different libraries (those cannot be merged). */
export function selectionPreset(rows: { id: number; comics: number; library_id: number }[]): { targetId: number; sourceIds: number[] } | null {
  if (rows.length < 2 || new Set(rows.map((r) => r.library_id)).size > 1) return null;
  const targetId = mostComics(rows) as number;
  return { targetId, sourceIds: rows.filter((r) => r.id !== targetId).map((r) => r.id) };
}

/** The series with the most comics (the first on a tie), null for an empty list. */
export function mostComics(rows: { id: number; comics: number }[]): number | null {
  let best: { id: number; comics: number } | null = null;
  for (const r of rows) if (!best || r.comics > best.comics) best = r;
  return best ? best.id : null;
}
