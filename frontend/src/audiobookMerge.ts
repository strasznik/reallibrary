// merging Dump audiobooks into one (backend services/audiobook_merge.py). Pure helpers of the
// Dump's tick boxes and the merge dialog. Tests: scripts/test-audiobook-merge.mjs

/** One part one step up (-1) or down (+1); out of range = unchanged. */
export function stepPart<T>(list: T[], index: number, delta: -1 | 1): T[] {
  const to = index + delta;
  if (index < 0 || index >= list.length || to < 0 || to >= list.length) return list;
  const out = list.slice();
  [out[index], out[to]] = [out[to], out[index]];
  return out;
}

/** The tick boxes: one more or one less. */
export function toggleId(ticked: number[], id: number): number[] {
  return ticked.includes(id) ? ticked.filter((x) => x !== id) : [...ticked, id];
}

/** Only the ids still listed (a merge, an accept or a trash took the others away). */
export function stillListed(ticked: number[], listed: { id: number }[]): number[] {
  const ids = new Set(listed.map((x) => x.id));
  const out = ticked.filter((x) => ids.has(x));
  return out.length === ticked.length ? ticked : out;
}

/** The merge button: at least two ticked. */
export function canMerge(ticked: number[]): boolean {
  return new Set(ticked).size >= 2;
}

/** Where a row's "parts of one audiobook" hint goes: on the first row of its group only (one hint per folder). */
export function hintLead(item: { id: number; suggest: { ids: number[] } | null }): boolean {
  return !!item.suggest && item.suggest.ids[0] === item.id;
}

/** The part titles sent to the server: only the ones the user changed, keyed by audiobook id. */
export function changedTitles(parts: { id: number; title: string }[], edited: Record<number, string>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const p of parts) {
    const v = edited[p.id];
    if (v !== undefined && v.trim() && v.trim() !== p.title) out[String(p.id)] = v.trim();
  }
  return out;
}
