import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { useNavigate } from "react-router";
import { api } from "../api";
import { t, tn } from "../i18n";
import { defaultSources, defaultTarget, mergeSentence, mostComics } from "../mergeSummary";
import { cx } from "../util";
import Modal from "./Modal";
import SeriesRef, { type SeriesBrief } from "./SeriesRef";
import { useRun, useToast } from "./Toast";

/** 0.45: a series named "Name (start year) · #id · N comics · authors" (SeriesBrief) */
export interface MergeTarget extends SeriesBrief {
  key: string;
  comics: number;
  same_name: boolean;
  self?: boolean;
  /** 0.46: found by a writer or artist of its comics: the name that matched */
  author?: string;
}

/** 0.45: one merge per source series (each with its own undo) */
export interface MergeDone {
  merge_id: number;
  source_id: number;
  name: string;
  year: number | null;
  moved: number;
}

export interface MergeManyResult {
  target_id: number;
  merges: MergeDone[];
  failed: { source_id: number; name: string | null; year: number | null; error: string }[];
  moved: number;
}

/** After a merge (the series page and, 0.49, a library's series grid): to the series that stayed, with one Undo
 *  per merged series in the navigation state (``mergedMany``, the series page's banner) and the failures. */
export function useAfterMerge() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  return (r: MergeManyResult, target: Pick<MergeTarget, "name">) => {
    toast(t("Merged into {name}: {n} comics", { name: target.name, n: r.moved }), "success");
    const named = (x: { name: string | null; year: number | null }) => (x.year ? `${x.name ?? ""} (${x.year})` : x.name ?? "");
    // 0.45: away from a series that may be gone first, then refresh (no refetch of it answering 404)
    navigate(`/series/${r.target_id}`, {
      state: {
        mergedMany: r.merges.map((m) => ({ mergeId: m.merge_id, source: named(m), moved: m.moved })),
        mergeFailed: r.failed.map((f) => t("“{name}” was not merged: {reason}", { name: named(f) || `#${f.source_id}`, reason: t(f.error) })),
      },
    });
    // 0.46: the merged-away series and the dialog's list are gone: dropped once the page shows the target,
    // never refetched (they answered 404)
    const gone = new Set(r.merges.map((m) => String(m.source_id)));
    setTimeout(() => {
      qc.removeQueries({ queryKey: ["series-merge-targets"] });
      qc.removeQueries({ predicate: (q) => q.queryKey[0] === "series-detail" && gone.has(String(q.queryKey[1])) });
      qc.invalidateQueries();
    }, 0);
  };
}

/** 0.42: "Merge into…" on the series page; 0.45: several series at once; 0.46: two steps.
 *  Step 1 "Which series stays?" picks the one series that stays (default: the run of this name with the most
 *  comics), step 2 "What joins it?" ticks the series that go into it (default: this series). Both list the same
 *  candidates: the runs of this name first, then any series of the library found by name or by a writer or artist
 *  of its comics (the search box with its hint under the runs). A sentence at the bottom says what joins what.
 *  Every source is its own merge with its own undo; the target keeps its name and ComicVine link and is pinned.
 *  ``preset``: "Join runs" opens it filled in, at step 2, and sends ``kind: "join"`` (no pin).
 *  ``only`` (0.49, "Merge (N)" on a library's series grid): the selected series are the only candidates. Step 1
 *  lists just them (default: the one with the most comics), step 2 ticks all the others; its search box still
 *  adds series of the library. ``series`` is then the default target (the search runs in its library). */
export default function MergeSeriesDialog({
  series,
  preset,
  only,
  onClose,
  onMerged,
}: {
  series: { id: number; name: string; year: number | null };
  preset?: { targetId: number; sourceIds: number[] };
  only?: MergeTarget[];
  onClose: () => void;
  onMerged: (result: MergeManyResult, target: MergeTarget) => void;
}) {
  const run = useRun();
  const [step, setStep] = useState<1 | 2>(preset ? 2 : 1);
  const [query, setQuery] = useState("");
  /** null: the default (the run of this name with the most comics), until the user picks one */
  const [targetId, setTargetId] = useState<number | null>(preset?.targetId ?? null);
  /** null: the defaults for the target, until the user ticks or unticks a row */
  const [sources, setSources] = useState<Set<number> | null>(preset ? new Set(preset.sourceIds) : null);
  const [busy, setBusy] = useState(false);
  /** 0.45: every source failed: the reasons, shown here (the dialog stays open) */
  const [failed, setFailed] = useState<string[]>([]);
  const q = query.trim();
  // 0.49: with ``only`` the list needs no request until the user searches
  const { data, isFetching, isError, refetch } = useQuery({
    queryKey: ["series-merge-targets", series.id, q, "self"],
    queryFn: () => api.get<MergeTarget[]>(`/series/${series.id}/merge-targets?self=1&q=${encodeURIComponent(q)}`),
    placeholderData: (prev) => prev,
    enabled: !only || !!q,
  });
  const onlyIds = new Set((only ?? []).map((r) => r.id));
  const rows = only && !q ? [] : data ?? [];
  // rows seen so far stay known when a search hides them (a ticked source, the picked target); the selected
  // series keep the rows they came with
  const seen = useRef(new Map<number, MergeTarget>((only ?? []).map((r) => [r.id, r])));
  rows.forEach((r) => !onlyIds.has(r.id) && seen.current.set(r.id, r));
  const known = seen.current;
  const runs = [...known.values()].filter((r) => r.same_name);
  const tid = targetId ?? (only ? mostComics(only) : defaultTarget(runs));
  const target = tid != null ? known.get(tid) ?? null : null;
  const defaults = only ? only.map((r) => r.id) : tid != null ? defaultSources(runs, series.id, tid) : [];
  const chosen = new Set((sources ? [...sources] : defaults).filter((id) => id !== tid));
  const pickTarget = (id: number) => {
    setTargetId(id);
    if (!sources) return;
    const next = new Set([...sources].filter((s) => s !== id));
    // 0.49: a selected series that stayed until now joins again (it could not be ticked as the target)
    if (only && tid != null && tid !== id && onlyIds.has(tid)) next.add(tid);
    setSources(next);
  };
  const toggle = (id: number) => {
    const next = new Set(chosen);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setSources(next);
  };
  const label = (s: { name: string; year: number | null }) => (s.year ? `${s.name} (${s.year})` : s.name);
  const merge = async () => {
    if (!target || !chosen.size) return;
    setBusy(true);
    setFailed([]);
    let result: MergeManyResult | null = null;
    const ok = await run(async () => {
      result = await api.post<MergeManyResult>(`/series/merge`, { target_id: target.id, source_ids: [...chosen], kind: preset ? "join" : "merge" });
    });
    setBusy(false);
    if (!ok || !result) return;
    const r = result as MergeManyResult;
    if (!r.merges.length && r.failed.length) {
      // nothing was merged: say why and stay here (the user may pick other series)
      setFailed(r.failed.map((f) => t("“{name}” was not merged: {reason}", { name: label({ name: f.name ?? `#${f.source_id}`, year: f.year }), reason: t(f.error) })));
      return;
    }
    onMerged(r, target);
  };
  const folded = q.toLocaleLowerCase();
  const listedRuns = only ? only : rows.filter((r) => r.same_name);
  // 0.49: with ``only``, the other runs of the default target's name show only when the search names them
  const found = only
    ? rows.filter((r) => !onlyIds.has(r.id) && (!r.same_name || r.name.toLocaleLowerCase().includes(folded)))
    : rows.filter((r) => !r.same_name);
  // a ticked source or the target found by an earlier search stays listed
  const listedIds = new Set(listedRuns.map((r) => r.id));
  const kept = [...known.values()].filter(
    (r) => !listedIds.has(r.id) && (only || !r.same_name) && !found.some((f) => f.id === r.id) && (r.id === tid || chosen.has(r.id)),
  );
  const others = [...kept, ...found];
  const row = (r: MergeTarget) => {
    const isTarget = tid === r.id;
    const extra = (
      <>
        {r.self ? <span className="muted small"> · {t("this series")}</span> : null}
        {r.author && !r.authors?.includes(r.author) ? <span className="muted small"> · {t("author: {name}", { name: r.author })}</span> : null}
      </>
    );
    if (step === 1) {
      return (
        <label key={r.id} className={cx("merge-row check", isTarget && "picked")}>
          <input type="radio" name="merge-target" checked={isTarget} onChange={() => pickTarget(r.id)} />
          <span className="grow">
            <SeriesRef s={r} link={false} />
            {extra}
          </span>
        </label>
      );
    }
    return (
      <label key={r.id} className={cx("merge-row check", chosen.has(r.id) && "picked", isTarget && "stays")}>
        <input type="checkbox" checked={chosen.has(r.id)} disabled={isTarget} onChange={() => toggle(r.id)} />
        <span className="grow">
          <SeriesRef s={r} link={false} />
          {extra}
          {isTarget ? <span className="badge merge-stays">{t("stays")}</span> : null}
        </span>
      </label>
    );
  };
  const picked = [...chosen].map((id) => known.get(id)).filter((r): r is MergeTarget => !!r);
  const count = chosen.size;
  return (
    <Modal
      title={t("Merge series")}
      onClose={onClose}
      wide
      footer={
        step === 1 ? (
          <>
            <button className="btn" onClick={onClose}>
              {t("Cancel")}
            </button>
            <button className="btn btn-primary" disabled={!target} onClick={() => setStep(2)}>
              {t("Next step")}
            </button>
          </>
        ) : (
          <>
            <button className="btn" onClick={() => setStep(1)} disabled={busy}>
              {t("Back")}
            </button>
            <button className="btn btn-primary" disabled={!target || !count || busy} onClick={merge}>
              {count > 1
                ? t("Merge {n} series into “{name}”", { n: count, name: target ? label(target) : "…" })
                : t("Merge into “{name}”", { name: target ? label(target) : "…" })}
            </button>
          </>
        )
      }
    >
      <ol className="merge-steps small" aria-label={t("Steps")}>
        <li className={cx(step === 1 && "current")}>
          <button type="button" className="linkish" onClick={() => setStep(1)} disabled={busy} aria-current={step === 1 ? "step" : undefined}>
            {t("1. Which series stays?")}
          </button>
        </li>
        <li className={cx(step === 2 && "current")}>
          <button type="button" className="linkish" onClick={() => target && setStep(2)} disabled={!target || busy} aria-current={step === 2 ? "step" : undefined}>
            {t("2. What joins it?")}
          </button>
        </li>
      </ol>
      <h3 className="merge-question">{step === 1 ? t("Which series stays?") : t("What joins it?")}</h3>
      <p className="muted small">
        {step === 1
          ? t("The series that stays keeps its name and ComicVine link and is locked, so scans and ComicVine do not split it again.")
          : t("Every comic of a ticked series moves into the series that stays. Files stay where they are. Each merged series can be undone on its own right after.")}
      </p>
      {failed.length > 0 && (
        <div className="alert alert-error mb" role="alert">
          <div className="strong">{t("Nothing was merged.")}</div>
          {failed.map((f) => (
            <div key={f} className="small">
              {f}
            </div>
          ))}
        </div>
      )}
      {isError && (
        <div className="alert alert-error mb row gap-s center-v" role="alert">
          <span className="grow">{t("The series could not be loaded.")}</span>
          <button className="btn btn-small" onClick={() => refetch()}>
            {t("Try again")}
          </button>
        </div>
      )}
      <div className="merge-list">
        {listedRuns.length > 0 && <div className="muted small">{only ? t("Selected series") : t("Runs of this name")}</div>}
        {listedRuns.map(row)}
        {/* 0.49: step 1 of a selection offers only the selected series */}
        {!(only && step === 1) && (
          <>
            <div className="merge-search">
              <label className="small" htmlFor="merge-search">
                {t("Other series (e.g. under another title): search by name or author")}
              </label>
              <input id="merge-search" type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t("Series name or author…")} />
            </div>
            {others.length > 0 && <div className="muted small">{t("Other series")}</div>}
            {others.map(row)}
            {q && found.length === 0 && !isFetching && !isError && <p className="muted small">{t("No series found.")}</p>}
          </>
        )}
      </div>
      {target && (
        <p className="merge-sentence" aria-live="polite">
          {mergeSentence(target, picked, t, tn)}
        </p>
      )}
    </Modal>
  );
}
