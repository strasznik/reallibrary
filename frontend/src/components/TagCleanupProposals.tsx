// 0.53: the Tags page's "Tag cleanup proposals" (admins). Rules propose, the AI may
// judge what the rules keep by default, nothing changes before "Apply selected" (one job: merges logged with Undo in
// Admin -> Updates, deletes remembered under Deleted tags). Logic in ../tagCleanup.ts.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Sparkles } from "lucide-react";
import { useState } from "react";
import { api } from "../api";
import { getLang, t } from "../i18n";
import {
  applyBody,
  defaultSelection,
  groupState,
  RULE_LABELS,
  rowKey,
  selectedRows,
  toggleGroup,
  totals,
  type CleanupListing,
} from "../tagCleanup";
import { useAiProvider } from "./AiProviderChooser";
import { Confirm } from "./Modal";
import { useRun, useToast } from "./Toast";

export default function TagCleanupProposals() {
  const [open, setOpen] = useState(false);
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const pickAi = useAiProvider();
  const { data, isFetching } = useQuery({
    queryKey: ["tag-cleanup"],
    queryFn: () => api.get<CleanupListing>("/tags/cleanup-proposals"),
    enabled: open,
  });
  const [selected, setSelected] = useState<Set<string>>(new Set());
  // 0.53: the clear-cut groups start ticked when the list opens (and after an apply or "Not these");
  // judgment rows never do. A refetch in between keeps the user's ticks.
  // ``stale``: the list as it was when the selection was cleared; the next list (refetched) seeds it again
  const [seed, setSeed] = useState<{ pending: boolean; stale: CleanupListing | null }>({ pending: true, stale: null });
  if (data && seed.pending && data !== seed.stale) {
    setSeed({ pending: false, stale: null });
    setSelected(defaultSelection(data));
  }
  const [confirm, setConfirm] = useState(false);
  const rows = data ? selectedRows(data, selected) : [];
  const sum = totals(rows);
  const busy = !!data?.jobs?.tag_cleanup_apply;

  const apply = async () => {
    const res = await api.post<{ items: number }>("/tags/cleanup-proposals/apply", applyBody(rows));
    toast(t("Tag cleanup queued: {n} tags — progress in the jobs panel", { n: res.items }), "success");
    setSelected(new Set());
    setSeed({ pending: true, stale: data ?? null });
    qc.invalidateQueries({ queryKey: ["jobs"] });
    qc.invalidateQueries({ queryKey: ["tag-cleanup"] });
  };
  const reject = () =>
    run(async () => {
      await api.post("/tags/cleanup-proposals/reject", { names: rows.map((r) => r.name) });
      setSelected(new Set());
      setSeed({ pending: true, stale: data ?? null });
      qc.invalidateQueries({ queryKey: ["tag-cleanup"] });
    });
  const askAi = async () => {
    const provider = await pickAi();
    if (!provider) return;
    await run(async () => {
      const res = await api.post<{ tags: number }>("/tags/cleanup-proposals/ai", { provider, lang: getLang() });
      toast(t("The AI reviews {n} tags — progress in the jobs panel", { n: res.tags }), "success");
      qc.invalidateQueries({ queryKey: ["jobs"] });
    });
  };

  return (
    <details className="panel tag-cleanup" open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary className="panel-title">{t("Tag cleanup proposals")}</summary>
      <p className="muted small">
        {t("Tags made from file and series names (“iron-man”, “night-courier-omnibus”, “NOADS”) checked against the characters, teams and places the library knows. Nothing changes until you apply: merges can be undone in Admin → Updates, deleted tags stay on the Deleted tags list. ComicVine characters, teams, places and arcs are never proposed.")}
      </p>
      {!data ? (
        open && <div className="page-loading" />
      ) : (
        <>
          <div className="row gap-s wrap center-v sticky-actions">
            <button className="btn btn-primary" disabled={!rows.length || busy} onClick={() => setConfirm(true)}>
              {t("Apply selected ({n})", { n: rows.length })}
            </button>
            <button className="btn" disabled={!rows.length} onClick={reject}>
              {t("Not these")}
            </button>
            {data.unreviewed > 0 && (
              <button className="btn" onClick={askAi} disabled={!!data.jobs?.tag_review_ai}>
                <Sparkles size={16} /> {t("Ask the AI about {n} uncertain tags", { n: data.unreviewed })}
              </button>
            )}
            {data.rejected > 0 && (
              <button className="btn btn-ghost" onClick={() => run(async () => { await api.post("/tags/cleanup-proposals/allow-again"); qc.invalidateQueries({ queryKey: ["tag-cleanup"] }); })}>
                {t("Show the {n} set aside again", { n: data.rejected })}
              </button>
            )}
            {(busy || isFetching) && <span className="muted small">{busy ? t("Applying…") : t("Loading…")}</span>}
          </div>
          {!data.groups.length && <p className="muted">{t("Nothing to clean up.")}</p>}
          {data.groups.map((g) => {
            const state = groupState(g, selected);
            return (
              <section key={g.rule} className="cleanup-group">
                <label className="check cleanup-group-head">
                  <input
                    type="checkbox"
                    checked={state === "all"}
                    ref={(el) => {
                      if (el) el.indeterminate = state === "some";
                    }}
                    onChange={() => setSelected(toggleGroup(g, selected))}
                  />
                  <b>{t(RULE_LABELS[g.rule] ?? g.rule)}</b> <span className="muted small">({g.rows.length})</span>
                </label>
                <ul className="cleanup-rows">
                  {g.rows.map((r) => (
                    <li key={rowKey(r)}>
                      <label className="check">
                        <input
                          type="checkbox"
                          checked={selected.has(rowKey(r))}
                          onChange={() => {
                            const next = new Set(selected);
                            if (next.has(rowKey(r))) next.delete(rowKey(r));
                            else next.add(rowKey(r));
                            setSelected(next);
                          }}
                        />
                        <span className="mono">{r.name}</span>
                        {r.target && r.action !== "delete" && <> → <b>{r.target}</b></>}
                        <span className="muted small"> · {t("{n} comics", { n: r.comics })}</span>
                        {r.source !== "rule" && <span className="muted small"> · AI{r.note ? `: ${r.note}` : ""}</span>}
                      </label>
                    </li>
                  ))}
                </ul>
              </section>
            );
          })}
        </>
      )}
      {confirm && (
        <Confirm
          title={t("Apply {n} tag changes?", { n: rows.length })}
          text={
            <p>
              {t("{merge} tags merged or renamed, {del} deleted, on {comics} comics. Sidecars are rewritten; comic files are not moved.", { merge: sum.merge, del: sum.delete, comics: sum.comics })}
            </p>
          }
          confirmLabel="Apply"
          onConfirm={apply}
          onClose={() => setConfirm(false)}
        />
      )}
    </details>
  );
}
