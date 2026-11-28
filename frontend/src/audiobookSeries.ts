// an audiobook's series and its volume (backend services/audiobook_series.py). Pure helpers of the
// card, the audiobook page and the Dump row. Tests: scripts/test-audiobook-series.mjs

/** The volume as written: 1 -> "1", 2.5 -> "2.5"; null for none. */
export function volumeText(index: number | null | undefined): string | null {
  if (index === null || index === undefined || !Number.isFinite(index)) return null;
  return Number.isInteger(index) ? String(index) : String(Math.round(index * 100) / 100);
}

/** What the volume field holds: "" = no volume (null), "2" / "2,5" / "2.5" = a number; undefined = not a number. */
export function parseVolume(text: string): number | null | undefined {
  const s = text.trim().replace(",", ".");
  if (!s) return null;
  if (!/^\d{1,4}(\.\d{1,2})?$/.test(s)) return undefined;
  const n = Number(s);
  return n <= 9999 ? n : undefined;
}

/** The fields to send when the user changed the series or the volume (nothing when both are as they were). */
export function seriesChanges(
  item: { series: string | null; series_index: number | null },
  series: string,
  volume: string,
): { series?: string; series_index?: number | null } | null {
  const out: { series?: string; series_index?: number | null } = {};
  if (series.trim() !== (item.series ?? "")) out.series = series.trim();
  const v = parseVolume(volume);
  if (v !== undefined && v !== item.series_index) out.series_index = v;
  return Object.keys(out).length ? out : null;
}
