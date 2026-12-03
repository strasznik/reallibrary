// 1.3: "Series to put right" (Admin -> Tools): series made under older rules, one click each (backend
// services/series_fixes.py): annuals of several years split by year, an annual's start year, annual series filed
// twice joined, collected editions joined to the run of issues they reprint. Nothing changes until a click.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, RotateCcw, Wrench } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { api } from "../api";
import { t } from "../i18n";
import { useRun } from "./Toast";
import FoldedList from "./FoldedList";

interface Brief {
  id: number;
  name: string;
  year: number | null;
  comics: number;
}
interface Fix {
  id: string;
  kind: "annual_split" | "annual_year" | "annual_join" | "collected_join";
  series: Brief;
  year?: number;
  groups?: { year: number; comics: number }[];
  target?: Brief;
  sources?: Brief[];
}
interface Listing {
  items: Fix[];
  skipped_decided: number;
  undo: { id: string; series_id: number; name: string | null }[];
}

const SHOWN = 30;

function label(s: Brief): string {
  return s.year ? `${s.name} (${s.year})` : s.name;
}

function describe(f: Fix): string {
  switch (f.kind) {
    case "annual_split":
      return t("Annuals of {n} years in one series: each year becomes a series of its own ({years})", {
        n: f.groups?.length ?? 0,
        years: (f.groups ?? []).map((g) => g.year).join(", "),
      });
    case "annual_year":
      return t("Annual of {year}: set the start year to {year}", { year: f.year ?? "" });
    case "annual_join":
      return t("The same annual year in {n} series: join them", { n: (f.sources?.length ?? 0) + 1 });
    default:
      return t("Collected editions of the run {target}: join that series", { target: f.target ? label(f.target) : "" });
  }
}

export default function SeriesFixes() {
  const [open, setOpen] = useState(false);
  const [all, setAll] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const qc = useQueryClient();
  const run = useRun();
  const { data } = useQuery({ queryKey: ["series-fixes"], queryFn: () => api.get<Listing>("/series-fixes"), enabled: open });
  const refresh = () => {
    for (const k of ["series-fixes", "series", "series-detail", "comics", "home"]) qc.invalidateQueries({ queryKey: [k] });
  };
  const apply = async (f: Fix) => {
    setBusy(f.id);
    await run(() => api.post("/series-fixes/apply", { id: f.id }), t("Done: {what}", { what: label(f.series) }));
    setBusy(null);
    refresh();
  };
  const undo = async (id: string) => {
    setBusy(id);
    await run(() => api.post(`/series-fixes/undo/${encodeURIComponent(id)}`), t("Split taken back"));
    setBusy(null);
    refresh();
  };
  const items = data?.items ?? [];
  const shown = all ? items : items.slice(0, SHOWN);
  return (
    <details id="series-fixes" className="panel admin-section" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="panel-title">
        <Wrench size={16} /> {t("Series to put right")} {data && <span className="muted small">({items.length})</span>}
      </summary>
      <p className="muted small">
        {t("Series made by older rules: annuals of several years in one series (every year is a series of its own now), collected editions kept apart from the issues of the run they reprint. Nothing changes until you click; splits can be undone here, joins under Recent merges. Series you named, dated or merged yourself are left out.")}
      </p>
      {data && !items.length && <p className="muted">{t("Nothing to put right.")}</p>}
      {!!data?.skipped_decided && (
        <p className="muted small">{t("Left out because you decided them: {n}", { n: data.skipped_decided })}</p>
      )}
      <ul className="cleanup-rows">
        {shown.map((f) => (
          <li key={f.id} className="row gap-s center-v wrap">
            <Link to={`/series/${f.series.id}`}>{label(f.series)}</Link>
            <span className="muted small">{describe(f)}</span>
            <button className="btn btn-small" disabled={busy !== null} onClick={() => apply(f)}>
              <Check size={14} /> {t("Apply")}
            </button>
          </li>
        ))}
        {items.length > SHOWN && (
          <li>
            <button type="button" className="btn btn-small btn-ghost" onClick={() => setAll(!all)}>
              {all ? t("Show fewer") : t("Show all ({n})", { n: items.length })}
            </button>
          </li>
        )}
      </ul>
      {!!data?.undo.length && (
        <FoldedList id="series-fixes-undo" count={data.undo.length} summary={t("Splits you can undo ({n})", { n: data.undo.length })}>
          <ul className="cleanup-rows">
            {data.undo.map((u) => (
              <li key={u.id} className="row gap-s center-v">
                <span>{t("Split: {name}", { name: u.name ?? `#${u.series_id}` })}</span>
                <button className="btn btn-small btn-ghost" disabled={busy !== null} onClick={() => undo(u.id)}>
                  <RotateCcw size={14} /> {t("Undo")}
                </button>
              </li>
            ))}
          </ul>
        </FoldedList>
      )}
    </details>
  );
}
