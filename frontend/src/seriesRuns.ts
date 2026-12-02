// The run picker: one row per series, so two runs of one name are told apart ("Example Hero (2011–2014) · issues:
// 36, editions: 7") and a pick carries the series id (backend GET /api/suggest/series). Pure (t is passed in):
// scripts/test-series-runs.mjs.
export interface SeriesRun {
  id: number;
  name: string;
  year: number | null;
  end_year?: number | null;
  ongoing?: boolean;
  count: number;
  issues: number;
  editions: number;
}

export interface ComboOption {
  /** what goes into the field */
  value: string;
  /** what the list shows */
  label: string;
  /** what tells two options of one value apart (a series id) */
  key: string;
}

type Translate = (text: string, params?: Record<string, string | number>) => string;

/** "2011–2014", "2019–ongoing", "2011", or "" without a start year */
export function runYears(s: SeriesRun, t: Translate): string {
  if (!s.year) return "";
  if (s.ongoing) return t("{year}–ongoing", { year: s.year });
  if (s.end_year && s.end_year > s.year) return `${s.year}–${s.end_year}`;
  return String(s.year);
}

export function runLabel(s: SeriesRun, t: Translate): string {
  const years = runYears(s, t);
  const holds = [s.issues ? t("issues: {n}", { n: s.issues }) : "", s.editions ? t("editions: {n}", { n: s.editions }) : ""].filter(Boolean).join(", ");
  return [years ? `${s.name} (${years})` : s.name, holds].filter(Boolean).join(" · ");
}

/** The rows as options: the field takes the series name, the list shows the run, the key is the series id. */
export function runOptions(rows: SeriesRun[], t: Translate): ComboOption[] {
  return rows.map((s) => ({ value: s.name, label: runLabel(s, t), key: String(s.id) }));
}

/** The series ids a typed name could mean (several: the user should pick the run from the list). */
export function runsNamed(rows: SeriesRun[], name: string): number[] {
  const folded = name.trim().toLowerCase();
  return folded ? rows.filter((s) => s.name.trim().toLowerCase() === folded).map((s) => s.id) : [];
}
