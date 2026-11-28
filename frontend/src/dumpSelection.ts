/**
 * the Dump's ticked files must stay a subset of the files shown. A file that left the list
 * (accepted on another device, moved by a job, gone from the page after a poll) stayed ticked and "Accept selected (n)"
 * still sent it. Returns the pruned set, or null when nothing has to change (the caller keeps its state as it is).
 */
export function pruneSelection(selected: ReadonlySet<number>, shown: Iterable<number>): Set<number> | null {
  if (!selected.size) return null;
  const visible = new Set(shown);
  const kept = [...selected].filter((id) => visible.has(id));
  return kept.length === selected.size ? null : new Set(kept);
}
