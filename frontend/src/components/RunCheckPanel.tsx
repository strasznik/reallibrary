import { useQueryClient } from "@tanstack/react-query";
import { Pencil, Scissors, Sparkles, Undo2, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { api, ApiError, serverText, type RunCheckApplied, type RunCheckSkipped, type SeriesRunCheck } from "../api";
import { t, tn } from "../i18n";
import { appliedLine, moveLine, seriesChange, skippedLine } from "../runCheckSummary";
import { Confirm } from "./Modal";
import { useToast } from "./Toast";
import WebSources from "./WebSources";

/** 0.63: runs the split could not apply, each with the reason (nothing dropped silently) */
function Skipped({ items, title }: { items: RunCheckSkipped[]; title: string }) {
  if (!items.length) return null;
  return (
    <div className="small warn-text run-check-skipped">
      <div>{title}</div>
      <ul>
        {items.map((s, i) => (
          <li key={i}>{skippedLine(s, tn, serverText(s.reason))}</li>
        ))}
      </ul>
    </div>
  );
}

/**
 * 0.63 ("AI Assist" applies at once, "Edit" shows the change and can undo it): the one summary line of an
 * applied AI split; "Edit" lists every comic moved and every series made or changed, and "Undo" takes the whole
 * change back in one step (POST /series/{id}/run-check/{check}/undo).
 */
function AppliedSplit({ seriesId, applied, check, refresh }: { seriesId: number; applied: RunCheckApplied; check: SeriesRunCheck; refresh: () => void }) {
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const undo = async () => {
    setBusy(true);
    try {
      const res = await api.post<{ back: number; not_back: { id: number; reason: string }[] }>(`/series/${seriesId}/run-check/${applied.check_id}/undo`);
      toast(
        res.not_back.length
          ? t("Undone: {n} comic(s) back, {m} moved elsewhere since stay there", { n: res.back, m: res.not_back.length })
          : t("Undone: {n} comic(s) back in this series", { n: res.back }),
        res.not_back.length ? "error" : "success",
      );
      setOpen(false);
    } catch (err) {
      toast(err instanceof ApiError ? serverText(err.message) : t("Error"), "error");
    }
    setBusy(false);
    refresh();
  };
  return (
    <div className="run-check-panel run-check-applied">
      <div className="row gap-s wrap center-v">
        <Sparkles size={15} />
        <span className="strong grow">{appliedLine(applied, t, tn)}</span>
        {check.sources.length > 0 && <WebSources sources={check.sources} />}
        <button className="btn btn-small" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
          <Pencil size={14} /> {open ? t("Hide") : t("Edit")}
        </button>
      </div>
      <Skipped items={applied.skipped} title={t("Not applied:")} />
      {open && (
        <div className="run-check-changes small">
          {check.notes && <p className="muted">{check.notes}</p>}
          <div className="muted">{t("Comics moved:")}</div>
          <ul>
            {applied.moves.map((m) => (
              <li key={m.id}>
                <Link to={`/comic/${m.id}`}>{moveLine(m)}</Link>
                {!m.here && <span className="muted"> {t("(moved elsewhere since)")}</span>}
              </li>
            ))}
          </ul>
          <div className="muted">{t("Series:")}</div>
          <ul>
            {applied.series.map((s, i) => (
              <li key={i}>{s.id ? <Link to={`/series/${s.id}`}>{seriesChange(s, t)}</Link> : seriesChange(s, t)}</li>
            ))}
          </ul>
          <p className="muted">{t("Undo puts every comic back into this series and gives the series their names, start years and locks back.")}</p>
          <div className="row gap-s wrap">
            <button className="btn btn-small" disabled={busy} onClick={undo}>
              <Undo2 size={14} /> {t("Undo")}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

/**
 * 0.50 item A3: the AI's answer whether this library series is one run (services/run_check.series_view). Several
 * runs: "AI: this series is N runs (sources)" with the books of each run and one-click "Split" (the user's split:
 * every run but the one that stays gets a series of its own, start year locked). 0.63: the "AI Assist" click applies
 * a split by itself (``AppliedSplit``); this review stays for background answers and for a click that could not
 * apply (``not_applied``: why).
 */
export default function RunCheckPanel({ seriesId, check }: { seriesId: number; check: SeriesRunCheck | null | undefined }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["series-detail"] });
    qc.invalidateQueries({ queryKey: ["series"] });
  };
  if (!check) return null;
  const applied = check.applied;
  if (applied && !applied.undone && check.status !== "pending") return <AppliedSplit seriesId={seriesId} applied={applied} check={check} refresh={refresh} />;
  const undone =
    applied?.undone && applied.check_id === check.id ? (
      <div className="notice small">
        <Undo2 size={14} /> {t("AI change undone")}
        {applied.not_back.length > 0 && (
          <span className="warn-text"> {t("{n} comic(s) moved elsewhere since stayed there.", { n: applied.not_back.length })}</span>
        )}
      </div>
    ) : null;
  if (check.decided) return undone;
  if (check.status === "pending")
    return (
      <div className="notice small">
        <Sparkles size={14} /> {t("The AI is checking whether this series is one run…")}
      </div>
    );
  if (check.status === "failed")
    return <div className="notice small warn-text">{t("The AI run check failed: {error}", { error: serverText(check.error ?? "") })}</div>;
  if (check.verdict !== "several")
    return (
      <div className="notice small row gap-s wrap">
        <Sparkles size={14} />
        <span className="grow">
          {check.by && <span className="strong">{t("AI: no changes.")} </span>}
          {check.verdict === "one" ? t("AI: this series is one run.") : t("AI: not sure whether this series is one run.")}{" "}
          {check.notes && <span className="muted">{check.notes}</span>}
          {check.stale && <span className="muted"> {t("(checked before the series changed)")}</span>}
          {check.against_evidence && (
            <span className="warn-text">
              {" "}
              {t("But the files show otherwise (the same issue number twice with another volume or years far apart): nothing was changed, decide yourself.")}
            </span>
          )}
        </span>
        {check.sources.length > 0 && <WebSources sources={check.sources} />}
      </div>
    );
  const split = async () => {
    setBusy(true);
    try {
      const res = await api.post<{ series: { id: number; name: string; year: number | null; count: number }[] }>(
        `/series/${seriesId}/run-check/${check.id}/split`,
      );
      toast(t("Split: {n} run(s) moved to series of their own", { n: res.series.length }), "success");
    } catch (err) {
      toast(err instanceof ApiError ? serverText(err.message) : t("Error"), "error");
      setBusy(false);
      refresh();
      return false;
    }
    setBusy(false);
    refresh();
  };
  const dismiss = async () => {
    setBusy(true);
    try {
      await api.post(`/series/${seriesId}/run-check/${check.id}/dismiss`);
    } catch (err) {
      toast(err instanceof ApiError ? serverText(err.message) : t("Error"), "error");
    }
    setBusy(false);
    refresh();
  };
  return (
    <div className="run-check-panel">
      {undone}
      {check.not_applied && (
        <>
          <p className="small warn-text">{t("Not applied after your click: {reason}", { reason: serverText(check.not_applied.error) })}</p>
          <Skipped items={check.not_applied.skipped} title={t("Runs that could not be applied:")} />
        </>
      )}
      <div className="row gap-s wrap">
        <Sparkles size={15} />
        <span className="strong grow">{tn(check.runs.length, "AI: this series is 1 run", "AI: this series is {n} runs")}</span>
        {check.sources.length > 0 && <WebSources sources={check.sources} />}
      </div>
      {check.notes && <p className="muted small">{check.notes}</p>}
      <ul className="small">
        {check.runs.map((r, i) => (
          <li key={i}>
            <span className="strong">
              {r.name}
              {r.start_year ? ` (${r.start_year})` : ""}
            </span>
            {!!r.writers?.length && <span className="muted"> · {r.writers.join(", ")}</span>}
            {r.collects && <span className="muted"> — {t("collects {what}", { what: r.collects })}</span>}
            {r.evidence_url && (
              <>
                {" "}
                <a href={r.evidence_url} target="_blank" rel="noreferrer noopener">
                  {t("Source")}
                </a>
              </>
            )}
            <div className="muted">
              {r.books.map((b) => [b.number ? `#${b.number}` : null, b.title, b.year ? `(${b.year})` : null].filter(Boolean).join(" ")).join("; ")}
            </div>
          </li>
        ))}
      </ul>
      {check.stale ? (
        <p className="muted small">{t("The series changed since the AI looked at it: ask the AI again")}</p>
      ) : !check.splittable ? (
        <p className="muted small">{t("This series is pinned (you renamed it or set its start year): it is not split")}</p>
      ) : null}
      <div className="row gap-s wrap">
        {!check.stale && check.splittable && (
          <button className="btn btn-small btn-primary" disabled={busy} onClick={() => setConfirming(true)}>
            <Scissors size={14} /> {t("Split the series")}
          </button>
        )}
        <button className="btn btn-small btn-ghost" disabled={busy} onClick={dismiss}>
          <X size={14} /> {t("Keep as one series")}
        </button>
      </div>
      {confirming && (
        <Confirm
          title={t("Split this series?")}
          text={t("Every run but the one that stays moves to a series of its own, with its start year locked. Reading progress stays. You can merge them back later.")}
          confirmLabel="Split the series"
          onConfirm={split}
          onClose={() => setConfirming(false)}
        />
      )}
    </div>
  );
}
