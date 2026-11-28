/** 0.63 ("AI Assist" on a series applies at once, "Edit" shows the change and "Undo"): the texts of the
 *  series page's AI run check result, apart from React so `scripts/test-run-check-summary.mjs` checks them. */

import type { RunCheckApplied, RunCheckSeries } from "./api";

type Tr = (text: string, params?: Record<string, string | number | null | undefined>) => string;
type Tn = (n: number, one: string, other: string) => string;

/** "Clix (2016)"; a series without a name (gone) as "#id". */
export function seriesLabel(s: RunCheckSeries | null | undefined): string {
  if (!s) return "—";
  const name = s.name || (s.id != null ? `#${s.id}` : "—");
  return s.year ? `${name} (${s.year})` : name;
}

/** "AI: split into 2 runs: Clix (2010), Clix (2016)" (Polish: "AI: podzielono na 2 runy: …"); after Undo: "AI change undone". */
export function appliedLine(applied: RunCheckApplied, t: Tr, tn: Tn): string {
  if (applied.undone) return t("AI change undone");
  const runs = [applied.stays, ...applied.made].map(seriesLabel);
  return tn(runs.length, "AI: split into 1 run: {list}", "AI: split into {n} runs: {list}").replace("{list}", runs.join(", "));
}

/** A book as the page lists it: "v3 Third (2016)" for collected editions, "#3 Third (2016)" for issues. */
export function bookLabel(b: { number: string | null; title: string | null; year: number | null; format: string | null }): string {
  const volume = b.format === "tpb" || b.format === "omnibus" || b.format === "manga";
  return [b.number ? `${volume ? "v" : "#"}${b.number}` : null, b.title, b.year ? `(${b.year})` : null].filter(Boolean).join(" ") || "—";
}

const FIELDS: Record<string, string> = {
  name: "Name",
  year: "Start year",
  year_locked: "Start year locked",
  year_locked_by: "Start year set by",
  name_locked: "Name pinned",
  name_locked_by: "Name pinned by",
  cv_volume_id: "ComicVine volume",
  publisher_id: "Publisher",
};

const DECIDERS: Record<string, string> = { owner: "you", merge: "a merge", rule: "the run rule" };

function value(field: string, v: unknown, t: Tr): string {
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "boolean") return v ? t("Yes") : t("No");
  if (field.endsWith("_by") && typeof v === "string") return t(DECIDERS[v] ?? v);
  return String(v);
}

/** "Start year: — → 2016" / "Start year set by: the run rule → you" (a field the split changed in a series it joined). */
export function fieldChange(c: { field: string; before: unknown; after: unknown }, t: Tr): string {
  return `${t(FIELDS[c.field] ?? c.field)}: ${value(c.field, c.before, t)} → ${value(c.field, c.after, t)}`;
}

/** One line per series the split made or changed: "Clix (2016): new series, start year set by you". */
export function seriesChange(s: RunCheckApplied["series"][number], t: Tr): string {
  if (s.created) return t("{series}: new series, start year set by you", { series: seriesLabel(s) });
  if (!s.fields.length) return t("{series}: joined, nothing else changed", { series: seriesLabel(s) });
  return `${seriesLabel(s)}: ${s.fields.map((c) => fieldChange(c, t)).join("; ")}`;
}

/** One line per moved comic: "v3 Third (2016): Clix (2010) → Clix (2016)". */
export function moveLine(m: RunCheckApplied["moves"][number]): string {
  return `${bookLabel(m)}: ${seriesLabel(m.from)} → ${seriesLabel(m.to)}`;
}

/** "Clix Again: 1 book not moved — The AI gave this run no start year" (the reason as the server sent it, translated). */
export function skippedLine(s: { name: string | null; year: number | null; comic_ids: number[] }, tn: Tn, reason: string): string {
  const run = seriesLabel({ id: null, name: s.name, year: s.year });
  return `${run}: ${tn(s.comic_ids.length, "1 book not moved", "{n} books not moved")} — ${reason}`;
}
