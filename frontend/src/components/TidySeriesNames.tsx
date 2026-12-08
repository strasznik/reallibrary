// 0.52: Admin -> Libraries -> Naming -> "Tidy series names". One name per series key: the list
// proposes renames (current -> the key's name, with why) and merges of one run kept in two series; nothing changes
// before a click. Renames go one by one or all at once; merges only one by one (the Merge series path, with Undo
// on the series page). 0.56: a series named only after a line ("Marvel Masterworks") is offered a split by character.
// 0.67: a series named "X Omnibus" becomes "X" (one click each, Undo in the row), or is merged into the "X" it joins.
// Logic in ../seriesNames.ts (scripts/test-series-names.mjs).
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { t } from "../i18n";
import {
  KEPT_WHY,
  MERGE_WHY,
  RENAME_WHY,
  mergeBody,
  mergeKey,
  omnibusBody,
  openRenames,
  renameBody,
  renameTotals,
  splitBody,
  type MergeProposal,
  type OmnibusRename,
  type RenameProposal,
  type SeriesNamesPlan,
  type SeriesRow,
  type SplitProposal,
} from "../seriesNames";
import { useAfterMerge, type MergeManyResult } from "./MergeSeriesDialog";
import OmnibusFormatFixes from "./OmnibusFormatFixes";
import AnnualFormatFixes from "./AnnualFormatFixes";
import { Confirm } from "./Modal";
import { useRun, useToast } from "./Toast";
import FoldedList from "./FoldedList";

function Name({ s }: { s: SeriesRow }) {
  return (
    <a href={`/series/${s.id}`} target="_blank" rel="noreferrer" className="break">
      {s.name}
      {s.year ? ` (${s.year})` : ""}
    </a>
  );
}

export default function TidySeriesNames() {
  const run = useRun();
  const toast = useToast();
  const qc = useQueryClient();
  const [plan, setPlan] = useState<SeriesNamesPlan | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<Set<number>>(new Set());
  const [merged, setMerged] = useState<Set<string>>(new Set());
  const [confirmAll, setConfirmAll] = useState(false);
  const [merging, setMerging] = useState<MergeProposal | null>(null);
  const [splitting, setSplitting] = useState<SplitProposal | null>(null);
  // 0.67: "X Omnibus" rows renamed in this visit: series id -> the rename's id (its Undo)
  const [omnibusDone, setOmnibusDone] = useState<Map<number, number>>(new Map());
  const afterMerge = useAfterMerge();

  const load = async () => {
    setBusy(true);
    await run(async () => {
      setPlan(await api.get<SeriesNamesPlan>("/admin/series-names"));
      setDone(new Set());
      setMerged(new Set());
      setOmnibusDone(new Map());
    });
    setBusy(false);
  };

  const rename = async (rows: RenameProposal[]) => {
    const res = await api.post<{ applied: number[]; skipped: number[] }>("/admin/series-names/apply", renameBody(rows));
    setDone((prev) => new Set([...prev, ...res.applied, ...res.skipped]));
    if (res.skipped.length) toast(t("{n} series changed meanwhile and were left out: show the list again.", { n: res.skipped.length }), "info");
    if (res.applied.length) toast(t("Renamed {n} series", { n: res.applied.length }), "success");
    qc.invalidateQueries();
    // the merge rows name the series as they are now
    setPlan(await api.get<SeriesNamesPlan>("/admin/series-names"));
    setDone(new Set());
  };

  const renameOmnibus = async (r: OmnibusRename) => {
    const res = await api.post<{ rename_id: number }>("/admin/series-names/omnibus", omnibusBody(r));
    setOmnibusDone((prev) => new Map(prev).set(r.id, res.rename_id));
    toast(t("Renamed to “{name}”", { name: r.to }), "success");
    qc.invalidateQueries();
  };

  const undoOmnibus = async (r: OmnibusRename, renameId: number) => {
    await api.post(`/admin/series-names/omnibus/${renameId}/undo`, {});
    setOmnibusDone((prev) => {
      const next = new Map(prev);
      next.delete(r.id);
      return next;
    });
    toast(t("Name “{name}” is back", { name: r.name }), "success");
    qc.invalidateQueries();
  };

  const renames = plan ? openRenames(plan, done) : [];
  const omnibus = plan?.omnibus ?? [];
  const merges = plan ? plan.merges.filter((m) => !merged.has(mergeKey(m))) : [];
  const splits = plan?.splits ?? [];

  const split = async (p: SplitProposal) => {
    const res = await api.post<{ series: { id: number }[] }>("/admin/series-names/split", splitBody(p));
    toast(t("Split done: {n} series", { n: res.series.length }), "success");
    qc.invalidateQueries();
    setPlan(await api.get<SeriesNamesPlan>("/admin/series-names"));
  };
  const totals = renameTotals(renames);

  return (
    <div className="settings">
      <section className="panel" id="series-names">
        <div className="panel-title">{t("Tidy series names")}</div>
        <p className="muted small">
          {t("One name for every series, whatever spelling its files had (“Marvel-Verse - Thor” and “Marvel-Verse: Thor”): your own names first, then Marvel and DC titles, ComicVine, then the best written spelling. A rename changes only the name shown; files and folders stay (Tidy up folders below moves them). Series you named or merged are never renamed, and merges are only proposed. The Dump takes these names by itself.")}
        </p>
        <div className="row gap-s wrap center-v">
          <button className="btn" onClick={load} disabled={busy}>
            {t("Show proposals")}
          </button>
          {renames.length > 0 && (
            <button className="btn btn-primary" onClick={() => setConfirmAll(true)}>
              {t("Rename all ({n})", { n: renames.length })}
            </button>
          )}
        </div>
        {plan && (
          <div className="mt">
            {renames.length === 0 && merges.length === 0 && splits.length === 0 && omnibus.length === 0 && <div className="muted">{t("Every series has its name.")}</div>}
            {renames.length > 0 && (
              <FoldedList id="series-names-renames" defaultOpen count={renames.length}>
                <div className="table-wrap">
                  <table className="table small">
                    <thead>
                      <tr>
                        <th>{t("Now")}</th>
                        <th>{t("New name")}</th>
                        <th>{t("Comics")}</th>
                        <th>{t("Why")}</th>
                        <th />
                      </tr>
                    </thead>
                    <tbody>
                      {renames.map((r) => (
                        <tr key={r.id}>
                          <td className="col-title">
                            <Name s={r} />
                            <div className="muted small">{r.library}</div>
                          </td>
                          <td className="break col-title">{r.to}</td>
                          <td>{r.comics}</td>
                          <td className="muted">{t(RENAME_WHY[r.why])}</td>
                          <td>
                            <button className="btn btn-small" onClick={() => run(() => rename([r]))}>
                              {t("Rename")}
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </FoldedList>
            )}
            {omnibus.length > 0 && (
              <>
                <div className="settings-subtitle mt">{t("“Omnibus” in the name")}</div>
                <p className="muted small">
                  {t("“Omnibus” is the format, not part of the series name: an omnibus belongs to the series of its TPBs. Each rename goes by itself and can be undone here; files and folders stay.")}
                </p>
                <FoldedList id="series-names-omnibus" defaultOpen count={omnibus.length}>
                  <div className="table-wrap">
                    <table className="table small">
                      <thead>
                        <tr>
                          <th>{t("Now")}</th>
                          <th>{t("New name")}</th>
                          <th>{t("Comics")}</th>
                          <th />
                        </tr>
                      </thead>
                      <tbody>
                        {omnibus.map((r) => {
                          const renameId = omnibusDone.get(r.id);
                          return (
                            <tr key={r.id}>
                              <td className="col-title">
                                <Name s={r} />
                                <div className="muted small">{r.library}</div>
                              </td>
                              <td className="break col-title">{r.to}</td>
                              <td>{r.comics}</td>
                              <td>
                                {renameId === undefined ? (
                                  <button className="btn btn-small" onClick={() => run(() => renameOmnibus(r))}>
                                    {t("Rename")}
                                  </button>
                                ) : (
                                  <button className="btn btn-small" onClick={() => run(() => undoOmnibus(r, renameId))}>
                                    {t("Undo")}
                                  </button>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </FoldedList>
              </>
            )}
            {merges.length > 0 && (
              <>
                <div className="settings-subtitle mt">{t("Proposed merges")}</div>
                <FoldedList id="series-names-merges" defaultOpen count={merges.length}>
                  <div className="table-wrap">
                    <table className="table small">
                      <thead>
                        <tr>
                          <th>{t("Stays")}</th>
                          <th>{t("Joins it")}</th>
                          <th>{t("Why")}</th>
                          <th />
                        </tr>
                      </thead>
                      <tbody>
                        {merges.map((m) => (
                          <tr key={mergeKey(m)}>
                            <td className="col-title">
                              <Name s={m.target} />
                              <div className="muted small">
                                {m.target.library} · {t("{n} comics", { n: m.target.comics })}
                              </div>
                            </td>
                            <td>
                              {m.sources.map((s) => (
                                <div key={s.id}>
                                  <Name s={s} /> <span className="muted small">· {t("{n} comics", { n: s.comics })}</span>
                                </div>
                              ))}
                            </td>
                            <td className="muted">
                              {t(MERGE_WHY[m.why])}
                              {m.title ? `: ${m.title}` : ""}
                            </td>
                            <td>
                              <button className="btn btn-small" onClick={() => setMerging(m)}>
                                {t("Merge")}
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </FoldedList>
              </>
            )}
            {splits.length > 0 && (
              <>
                <div className="settings-subtitle mt">{t("Proposed splits")}</div>
                <p className="muted small">{t("A line's name alone is no series: its books go to one series per character, as their file names say.")}</p>
                <FoldedList id="series-names-splits" defaultOpen count={splits.length}>
                  <div className="table-wrap">
                    <table className="table small">
                      <thead>
                        <tr>
                          <th>{t("Now")}</th>
                          <th>{t("Into")}</th>
                          <th />
                        </tr>
                      </thead>
                      <tbody>
                        {splits.map((p) => (
                          <tr key={p.id}>
                            <td className="col-title">
                              <Name s={p} />
                              <div className="muted small">
                                {p.library} · {t("{n} comics", { n: p.comics })}
                              </div>
                            </td>
                            <td>
                              {p.groups.map((g) => (
                                <div key={g.key} className="break">
                                  {g.name} <span className="muted small">· {t("{n} comics", { n: g.comic_ids.length })} · {g.joins ? t("joins the library series") : t("new series")}</span>
                                </div>
                              ))}
                            </td>
                            <td>
                              <button className="btn btn-small" onClick={() => setSplitting(p)}>
                                {t("Split")}
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </FoldedList>
              </>
            )}
            {plan.kept.length > 0 && (
              <details className="mt">
                <summary className="muted small">{t("Left as they are ({n})", { n: plan.kept.length })}</summary>
                <ul className="small">
                  {plan.kept.map((k) => (
                    <li key={k.key + k.names.join("|")}>
                      {k.names.join(" · ")} <span className="muted">— {t(KEPT_WHY[k.reason])}</span>
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </div>
        )}
        {confirmAll && (
          <Confirm
            title={t("Rename {n} series?", { n: totals.series })}
            text={t("{n} series ({c} comics) take the names shown. Only the names change; no file moves.", { n: totals.series, c: totals.comics })}
            confirmLabel="Rename all"
            onConfirm={() => rename(renames)}
            onClose={() => setConfirmAll(false)}
          />
        )}
        {splitting && (
          <Confirm
            title={t("Split “{name}”?", { name: splitting.name })}
            text={t("Its comics move into {n} series, one per character, as the list shows. Files and folders stay where they are.", { n: splitting.groups.length })}
            confirmLabel="Split"
            onConfirm={() => run(() => split(splitting))}
            onClose={() => setSplitting(null)}
          />
        )}
        {merging && (
          <Confirm
            title={t("Merge into “{name}”?", { name: merging.target.name })}
            text={t("The comics of {names} move into “{name}”, which keeps its name and is pinned, like Merge series. Its page opens next, with Undo.", {
              names: merging.sources.map((s) => `“${s.name}”`).join(", "),
              name: merging.target.name,
            })}
            confirmLabel="Merge"
            onConfirm={async () => {
              const r = await api.post<MergeManyResult>("/series/merge", mergeBody(merging));
              setMerged((prev) => new Set([...prev, mergeKey(merging)]));
              // like every merge: to the series that stayed, whose page offers the Undo
              afterMerge(r, merging.target);
            }}
            onClose={() => setMerging(null)}
          />
        )}
      </section>
      <OmnibusFormatFixes />
      <AnnualFormatFixes />
    </div>
  );
}
