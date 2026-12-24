// "Series and their runs" (Admin -> Tools): the series consistency report (backend services/series_report.py). A
// series is a run; the report lists, from the database only, where the library does not follow that, as groups
// with one target series each. Nothing changes until a group is accepted; accepted groups are logged and can be
// undone (except Back to the Dump, which moves files).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ChevronDown, ChevronRight, EyeOff, GitMerge, RefreshCw, RotateCcw, Sparkles } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { api } from "../api";
import { t } from "../i18n";
import { cx, dateTime } from "../util";
import { useRun, useToast } from "./Toast";
import { ApiError, serverText } from "../api";
import FoldedList from "./FoldedList";
import { useLog } from "./useLog";

type Action = "merge" | "move" | "new" | "back" | "check" | "creative";
interface Group {
  id: string;
  action: Action;
  confidence: "high" | "medium-high" | "medium";
  target: { series_id: number | null; name: string; year: number | null; run: number | null; new: boolean };
  sources: { series_id: number; name: string; year: number | null; items: number; total: number }[];
  count: number;
  items: { id: number; file_name: string; name: string; number: number | null; year: number | null; format: string; sure: boolean; why: string[] }[];
  evidence: [string, number][];
  notes: string[];
  typed: string[];
  files: "none" | "dump";
  skipped: boolean;
  /** it includes a series the user decided: accepted only on its own, never with "accept all certain groups" */
  by_hand?: boolean;
}
interface Report {
  generated_at: string | null;
  running: boolean;
  /** creative runs: pairs of volumes the AI could be asked about (only on a click), and whether an AI is on */
  ai_pairs?: number;
  ai_on?: boolean;
  groups: Group[];
  stats: Record<string, number>;
  owner: { comic_id: number; file_name: string; series_id: number; series: string; series_year: number | null; decision: string[]; run: number | null }[];
  owner_count: number;
}
/** an accepted group, newest first */
interface LogEntry {
  id: number;
  action: Action;
  summary: string;
  comics: number;
  by: string | null;
  created_at: string | null;
  undone: boolean;
  can_undo: boolean;
}

const ACTION: Record<Action, string> = {
  merge: "Merge",
  move: "Move",
  new: "New series",
  back: "Back to the Dump",
  check: "Check the series",
  creative: "Creative run",
};
const CONFIDENCE: Record<Group["confidence"], string> = { high: "certain", "medium-high": "likely", medium: "check first" };
const SHOWN = 25;

const named = (s: { name: string; year: number | null }) => (s.year ? `${s.name} (${s.year})` : s.name);

function GroupCard({ g, busy, onAccept, onSkip }: { g: Group; busy: boolean; onAccept: () => void; onSkip: () => void }) {
  const [open, setOpen] = useState(false);
  const acts = g.action !== "check";
  return (
    <li className={cx("runs-group", g.skipped && "runs-skipped")} data-action={g.action} data-testid="runs-group">
      <div className="runs-head">
        <span className={cx("fmt", `runs-${g.action}`)}>{t(ACTION[g.action])}</span>
        <span className={cx("fmt", `runs-conf-${g.confidence}`)}>{t(CONFIDENCE[g.confidence])}</span>
        <span className="strong runs-target">
          {g.action === "back" ? t("{n} files back to the Dump", { n: g.count })
            : g.action === "check" ? named(g.target)
            : g.target.series_id ? <Link to={`/series/${g.target.series_id}`}>{named(g.target)}</Link>
            : t("new: {name}", { name: named(g.target) })}
        </span>
      </div>
      <div className="small">
        {g.sources.map((s) => (
          <span key={s.series_id} className="runs-source">
            <Link to={`/series/${s.series_id}`}>{named(s)}</Link> <span className="muted">{s.items === s.total ? t("all {n}", { n: s.total }) : t("{n} of {total}", { n: s.items, total: s.total })}</span>
          </span>
        ))}
      </div>
      <div className="muted small">
        {g.evidence.map(([text, n]) => `${serverText(text)} ×${n}`).join(" · ")}
      </div>
      {g.notes.map((n) => (
        <div key={n} className="small runs-note">{serverText(n)}</div>
      ))}
      {!!g.typed.length && (
        <div className="muted small">{t("Kept as the line name on each file: {names}", { names: g.typed.join(", ") })}</div>
      )}
      <div className="muted small">
        {g.files === "dump" ? t("These files move to the Dump; you file them again there.")
          : g.action === "check" ? t("Nothing is proposed: most of this series contradicts its own year or ComicVine link. Open it and decide.")
          : g.action === "creative" ? t("These volumes become one series; every single issue keeps its volume's year with its number (\"2011 #1\", \"2014 #1\"). No file moves now; folders follow at the next \"Tidy up folders\".")
          : t("No file moves now: only the series changes. Folders follow at the next \"Tidy up folders\".")}
      </div>
      <button type="button" className="btn btn-small btn-ghost" onClick={() => setOpen(!open)} aria-expanded={open}>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />} {t("Files ({n})", { n: g.count })}
      </button>
      {open && (
        <ul className="runs-files small">
          {g.items.map((it) => (
            <li key={it.id}>
              <Link to={`/comic/${it.id}`}>{it.file_name}</Link>
              <span className="muted"> · {it.why.map((w) => serverText(w)).join("; ")}</span>
            </li>
          ))}
          {g.count > g.items.length && <li className="muted">{t("and {n} more", { n: g.count - g.items.length })}</li>}
        </ul>
      )}
      <div className="row gap-s wrap runs-actions">
        {acts && (
          <button className="btn btn-small btn-primary" disabled={busy} onClick={onAccept} data-testid="runs-accept">
            <Check size={14} /> {t("Accept group")}
          </button>
        )}
        <button className="btn btn-small" disabled={busy} onClick={onSkip}>
          <EyeOff size={14} /> {g.skipped ? t("Show again") : t("Skip")}
        </button>
      </div>
    </li>
  );
}

export default function SeriesRuns() {
  const [open, setOpen] = useState(false);
  const [all, setAll] = useState(false);
  const [filter, setFilter] = useState<Action | "all" | "skipped">("all");
  const [busy, setBusy] = useState(false);
  const [showOwner, setShowOwner] = useState(false);
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const { data } = useQuery({
    queryKey: ["series-report"],
    queryFn: () => api.get<Report>("/admin/series-report"),
    enabled: open,
    refetchInterval: (q) => (q.state.data?.running ? 2000 : false),
  });
  const log = useLog<LogEntry>({ queryKey: ["series-report", "log"], url: "/admin/series-report/log", enabled: open });
  const refresh = () => {
    for (const k of ["series-report", "series", "series-detail", "comics", "home", "suggest"]) qc.invalidateQueries({ queryKey: [k] });
  };
  const start = async (askAi = false) => {
    await run(() => api.post("/admin/series-report/run", { ask_ai: askAi }), askAi ? t("The report is being made; the AI is asked about creative runs") : t("The report is being made"));
    refresh();
  };
  const accept = async (ids: string[]) => {
    setBusy(true);
    try {
      const res = await api.post<{ applied: unknown[]; failed: { id: string; reason: string }[] }>("/admin/series-report/apply", { ids });
      const failed = res.failed.length ? ` ${t("Not accepted: {n} ({reason})", { n: res.failed.length, reason: serverText(res.failed[0].reason) })}` : "";
      toast(t("Accepted groups: {n}.", { n: res.applied.length }) + failed, res.failed.length ? "error" : "success");
    } catch (err) {
      toast(err instanceof ApiError ? serverText(err.message) : t("Error"), "error");
    }
    setBusy(false);
    refresh();
  };
  const skip = async (g: Group) => {
    await run(() => api.post("/admin/series-report/skip", { id: g.id, skipped: !g.skipped }));
    refresh();
  };
  const undo = async (id: number) => {
    setBusy(true);
    await run(() => api.post(`/admin/series-report/undo/${id}`), t("Taken back"));
    setBusy(false);
    refresh();
  };
  const groups = data?.groups ?? [];
  const pending = groups.filter((g) => !g.skipped);
  const listed = filter === "skipped" ? groups.filter((g) => g.skipped) : pending.filter((g) => filter === "all" || g.action === filter);
  const shown = all ? listed : listed.slice(0, SHOWN);
  const certain = pending.filter((g) => g.confidence === "high" && g.action !== "check" && g.action !== "back" && !g.by_hand);
  const count = (a: Action) => pending.filter((g) => g.action === a).length;
  return (
    <details id="series-runs" className="panel admin-section" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="panel-title">
        <GitMerge size={16} /> {t("Series and their runs")} {data?.generated_at && <span className="muted small">({pending.length})</span>}
      </summary>
      <p className="muted small">
        {t("A series is a run: its issues and every edition that reprints them. This report reads the database only and lists where the library does not follow that: editions kept apart from their run, files in the wrong run, runs without a series. Nothing changes until you accept a group; accepted groups can be taken back below. What you decided yourself (merges, pins, start years, names set in the editor) is left alone and only listed.")}
      </p>
      <div className="row gap-s wrap center-v">
        <button className="btn btn-small" onClick={() => start()} disabled={data?.running}>
          <RefreshCw size={14} /> {data?.generated_at ? t("Make the report again") : t("Make the report")}
        </button>
        {!!data?.ai_pairs && data.ai_on && (
          // creative runs: volumes one writer may have continued. The AI is asked only on this click, one
          // question per pair, and every answer is remembered
          <button
            className="btn btn-small"
            disabled={data?.running}
            data-testid="runs-ask-ai"
            title={t("One short question per pair of volumes that may be one writer's continuous run. Only a sure yes confirms; the answers are remembered and counted in AI usage.")}
            onClick={() => start(true)}
          >
            <Sparkles size={14} /> {t("Ask the AI about creative runs ({n})", { n: data.ai_pairs })}
          </button>
        )}
        {data?.running && <span className="muted small">{t("Working…")}</span>}
        {data?.generated_at && <span className="muted small">{t("Made: {when}", { when: dateTime(data.generated_at + (data.generated_at.endsWith("Z") ? "" : "Z")) })}</span>}
      </div>
      {data?.generated_at && (
        <>
          <div className="row gap-s wrap runs-filters" role="tablist">
            {(["all", "creative", "merge", "move", "new", "back", "check", "skipped"] as const).map((f) => (
              <button key={f} type="button" role="tab" aria-selected={filter === f} className={cx("btn btn-small", filter === f ? "btn-primary" : "btn-ghost")} onClick={() => { setFilter(f); setAll(false); }}>
                {f === "all" ? t("All ({n})", { n: pending.length }) : f === "skipped" ? t("Skipped ({n})", { n: groups.length - pending.length }) : `${t(ACTION[f])} (${count(f)})`}
              </button>
            ))}
          </div>
          {!!certain.length && filter !== "skipped" && (
            <button
              className="btn btn-small"
              disabled={busy}
              data-testid="runs-accept-certain"
              onClick={() => {
                if (window.confirm(t("Accept the {n} certain groups (merge, move, new series)? Each can be taken back from the log below.", { n: certain.length }))) accept(certain.map((g) => g.id));
              }}
            >
              <Check size={14} /> {t("Accept all certain groups ({n})", { n: certain.length })}
            </button>
          )}
          {!listed.length && <p className="muted">{t("Nothing here.")}</p>}
          <ul className="runs-groups">
            {shown.map((g) => (
              <GroupCard key={g.id} g={g} busy={busy} onAccept={() => accept([g.id])} onSkip={() => skip(g)} />
            ))}
          </ul>
          {listed.length > SHOWN && (
            <button type="button" className="btn btn-small btn-ghost" onClick={() => setAll(!all)}>
              {all ? t("Show fewer") : t("Show all ({n})", { n: listed.length })}
            </button>
          )}
          {!!data.owner_count && (
            <div className="runs-owner">
              <button type="button" className="btn btn-small btn-ghost" onClick={() => setShowOwner(!showOwner)} aria-expanded={showOwner}>
                {showOwner ? <ChevronDown size={14} /> : <ChevronRight size={14} />} {t("Left alone because you decided them: {n}", { n: data.owner_count })}
              </button>
              {showOwner && (
                <ul className="runs-files small">
                  {data.owner.map((o) => (
                    <li key={o.comic_id}>
                      <Link to={`/comic/${o.comic_id}`}>{o.file_name}</Link> <span className="muted">· <Link to={`/series/${o.series_id}`}>{named({ name: o.series, year: o.series_year })}</Link> · {o.decision.map((d) => serverText(d)).join(", ")}{o.run ? ` · ${t("the report reads the {year} run", { year: o.run })}` : ""}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </>
      )}
      {log.total > 0 && (
        <>
          <div className="panel-subtitle small strong">{t("Accepted groups")}</div>
          <FoldedList id="series-runs-log" count={log.total}>
            <ul className="cleanup-rows">
              {log.rows.map((l) => (
                <li key={l.id} className="row gap-s center-v wrap" data-testid="runs-log">
                  <span className={cx("fmt", `runs-${l.action}`)}>{t(ACTION[l.action])}</span>
                  <span className={cx("small", l.undone && "muted")}>{l.summary}{l.undone ? ` (${t("taken back")})` : ""}</span>
                  {l.can_undo && (
                    <button className="btn btn-small btn-ghost" disabled={busy} onClick={() => undo(l.id)} data-testid="runs-undo">
                      <RotateCcw size={14} /> {t("Undo")}
                    </button>
                  )}
                </li>
              ))}
            </ul>
            {log.foot}
          </FoldedList>
        </>
      )}
    </details>
  );
}
