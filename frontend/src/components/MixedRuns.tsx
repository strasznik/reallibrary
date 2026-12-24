// 0.64: Admin -> Libraries -> Naming -> "Series with mixed runs". Library series of single
// issues that look like several runs (services/mixed_runs.py: the same number twice with another volume or year,
// two minis, issues out of order, ...). Per row "Fix with AI" (the series page's AI Assist: a split is applied by
// itself, with Undo) and on top "Fix all with AI" (one AI job per series on the AI lane, one at a time). An AI "one
// run" against strong evidence is shown and never applied; a start year the split leaves wrong is the user's click.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, type MixedRunsPage, type MixedRunsRow } from "../api";
import { t, tn } from "../i18n";
import { answered, loadAll, withRows } from "../mixedRuns";
import { Confirm } from "./Modal";
import { useRun } from "./Toast";
import FoldedList from "./FoldedList";

const REASONS: Record<string, string> = {
  repeats: "the same number twice (another volume, year or book)",
  minis: "the same number from two different minis",
  issue_order: "a lower number dated much later",
  issue_spread: "years far apart for the numbers",
  ai_years_far: "years from the AI long before the start year",
  start_late: "start year later than most issues",
  order: "a lower volume dated much later",
  spread: "books of years far apart",
  unnumbered: "unnumbered books",
  titles: "titles that suggest different runs",
};

function Status({ row, onUndo }: { row: MixedRunsRow; onUndo: () => void }) {
  const c = row.check;
  if (!c) return null;
  if (c.status === "pending") return <div className="muted small">{t("The AI is checking whether this is one series run…")}</div>;
  if (c.status === "failed") return <div className="warn-text small">{t("The AI run check failed: {error}", { error: c.error ?? "" })}</div>;
  if (c.applied && !c.applied.undone)
    return (
      <div className="small row gap-s wrap center-v">
        <span className="badge badge-ok">{tn(c.applied.made.length + 1, "AI: 1 run", "AI: split into {n} runs")}</span>
        <button className="btn btn-small btn-ghost" onClick={onUndo}>
          {t("Undo")}
        </button>
      </div>
    );
  if (row.against_evidence)
    return (
      <div className="warn-text small">
        {t("AI: one run, but the files show otherwise. Nothing was changed: decide on the series page.")}
      </div>
    );
  if (c.verdict === "one") return <div className="muted small">{t("AI: one run.")}</div>;
  if (c.not_applied) return <div className="warn-text small">{t("Not applied: {error}", { error: c.not_applied.error })}</div>;
  return null;
}

export default function MixedRuns() {
  const run = useRun();
  const qc = useQueryClient();
  const [page, setPage] = useState<MixedRunsPage | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmAll, setConfirmAll] = useState(false);

  const load = async () => {
    setPage(await api.get<MixedRunsPage>("/admin/mixed-runs"));
  };
  // while AI checks wait or run (hours for a large library), only their state is asked for: the list itself is slow
  const { data: waiting, dataUpdatedAt: asked } = useQuery({
    queryKey: ["mixed-runs", "waiting"],
    queryFn: () => api.get<number[]>("/admin/mixed-runs/waiting"),
    enabled: !!page?.pending,
    refetchInterval: 5000,
  });
  useEffect(() => {
    const ids = page && waiting ? answered(page, waiting) : [];
    if (!page || !ids.length) return;
    const work = loadAll(page, ids) ? load()
      : api.get<MixedRunsPage>(`/admin/mixed-runs?${ids.map((id) => `series=${id}`).join("&")}`)
        .then((now) => setPage((p) => p && withRows(p, ids, now)));
    work.catch(() => undefined); // the next answer tries again
    // once per answer about the state, never because the list changed
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [asked]);

  const act = async (fn: () => Promise<unknown>, done?: string) => {
    setBusy(true);
    if (await run(fn, done)) qc.invalidateQueries();
    await run(load);
    setBusy(false);
  };
  const open = (page?.series ?? []).filter((r) => r.splittable && (!r.check || r.check.stale || r.check.status === "failed"));

  return (
    <div className="settings">
      <section className="panel" id="mixed-runs">
        <div className="panel-title">{t("Series with mixed runs")}</div>
        <p className="muted small">
          {t("Series that look like several runs: the same issue number twice with another volume or year, a volume number twice as two different books, two minis, issues out of order. “Fix with AI” asks the AI with a web search and applies its split at once (Undo takes it back). When the AI says one run against clear evidence, nothing changes.")}
        </p>
        <div className="row gap-s wrap center-v">
          <button className="btn" onClick={() => run(load)} disabled={busy}>
            {t("Show series")}
          </button>
          {open.length > 0 && (
            <button className="btn btn-primary" onClick={() => setConfirmAll(true)} disabled={busy}>
              {t("Fix all with AI ({n})", { n: open.length })}
            </button>
          )}
          {!!page?.pending && <span className="muted small">{t("{n} AI check(s) waiting or running", { n: page.pending })}</span>}
        </div>
        {page && (
          <div className="mt mixed-runs">
            {page.series.length === 0 && <div className="muted">{t("No series with mixed runs.")}</div>}
            <FoldedList id="mixed-runs" defaultOpen count={page.series.length}>
              {page.series.map((r) => (
                <div key={r.id} className="mixed-run">
                  <div className="row gap-s wrap center-v">
                    <a href={`/series/${r.id}`} target="_blank" rel="noreferrer" className="strong break">
                      {r.name}
                      {r.year ? ` (${r.year})` : ""}
                    </a>
                    <span className="muted small">
                      {r.library} · {tn(r.count, "{n} issue", "{n} issues")}
                    </span>
                    {r.strong && <span className="badge badge-warn">{t("clear evidence")}</span>}
                  </div>
                  <ul className="small mixed-run-reasons">
                    {r.reasons.map((reason) => (
                      <li key={reason}>
                        {t(REASONS[reason] ?? reason)}
                        {r.examples[reason]?.length ? <span className="muted break">: {r.examples[reason].join(" · ")}</span> : null}
                      </li>
                    ))}
                  </ul>
                  <Status
                    row={r}
                    onUndo={() => r.check?.applied && act(() => api.post(`/series/${r.id}/run-check/${r.check!.applied!.check_id}/undo`), t("Undone"))}
                  />
                  <div className="row gap-s wrap">
                    {r.splittable && r.check?.status !== "pending" && !(r.check?.applied && !r.check.applied.undone) && (
                      <button className="btn btn-small" disabled={busy} onClick={() => act(() => api.post(`/series/${r.id}/run-check`))}>
                        {t("Fix with AI")}
                      </button>
                    )}
                    {r.year_hint && (
                      <button
                        className="btn btn-small btn-ghost"
                        disabled={busy}
                        onClick={() => act(() => api.patch(`/series/${r.id}`, { year: r.year_hint!.year }), t("Start year set to {year}", { year: r.year_hint!.year }))}
                      >
                        {t("Set start year to {year}", { year: r.year_hint.year })}
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </FoldedList>
          </div>
        )}
      </section>
      {confirmAll && (
        <Confirm
          title={t("Fix all with AI")}
          text={t("The AI checks {n} series one after another (a web search each, within today's share for series checks) and applies each split at once; every one can be undone here or on its series page.", { n: open.length })}
          confirmLabel="Fix all with AI"
          onConfirm={() =>
            act(async () => {
              const res = await api.post<{ queued: number; skipped: number }>("/admin/mixed-runs/fix-all");
              return res;
            }, t("Queued"))
          }
          onClose={() => setConfirmAll(false)}
        />
      )}
    </div>
  );
}
