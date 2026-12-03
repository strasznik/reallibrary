// 0.56: Admin -> Libraries -> Naming -> "Authors to merge". Book authors that can be one person
// (initials of the same name, a surname alone) but were not joined automatically, because the app cannot be sure:
// one click per row merges (Undo right there and on the author page), "Different people" keeps them apart for
// good. Merges are the user's and stay until the user undoes them. Also the daily number of background AI author
// notes (setting author_bios_daily). Logic in ../authorMerge.ts (scripts/test-author-merge.mjs).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api, type AuthorMergeProposal } from "../api";
import { MERGE_WHY, afterMerge, mergeBody, openRows } from "../authorMerge";
import { t } from "../i18n";
import { useRun, useToast } from "./Toast";
import FoldedList from "./FoldedList";

function Who({ a }: { a: AuthorMergeProposal["target"] }) {
  return (
    <>
      <Link to={`/author?id=${a.id}`} target="_blank" className="break">
        {a.name}
      </Link>
      <div className="muted small">
        {t("{n} books", { n: a.books })}
        {a.spellings.length > 1 || a.spellings[0] !== a.name ? ` · ${a.spellings.join(", ")}` : ""}
      </div>
    </>
  );
}

export default function AuthorsToMerge() {
  const { data: settings } = useQuery({
    queryKey: ["settings"],
    queryFn: () => api.get<Record<string, unknown>>("/admin/settings"),
  });
  const dailyBios = typeof settings?.author_bios_daily === "number" ? settings.author_bios_daily : 20;
  const run = useRun();
  const toast = useToast();
  const qc = useQueryClient();
  const [rows, setRows] = useState<AuthorMergeProposal[] | null>(null);
  const [done, setDone] = useState<Set<string>>(new Set());
  const [swapped, setSwapped] = useState<Set<string>>(new Set());
  const [undo, setUndo] = useState<{ id: number; label: string } | null>(null);
  const [daily, setDaily] = useState<string | null>(null);

  const load = () =>
    run(async () => {
      setRows((await api.get<{ proposals: AuthorMergeProposal[] }>("/books/author-merges")).proposals);
      setDone(new Set());
    });

  const merge = async (row: AuthorMergeProposal) => {
    const body = mergeBody(row, swapped.has(row.key));
    let res: { merge_id: number } | null = null;
    const ok = await run(async () => {
      res = await api.post<{ merge_id: number }>("/books/authors/merge", body);
    });
    if (!ok || !res || !rows) return;
    const stays = body.target_id === row.target.id ? row.target : row.source;
    const joins = body.target_id === row.target.id ? row.source : row.target;
    setDone((prev) => new Set([...prev, ...afterMerge(rows, { ...row, target: stays, source: joins })]));
    setUndo({ id: (res as { merge_id: number }).merge_id, label: t("“{source}” merged into “{target}”", { source: joins.name, target: stays.name }) });
    qc.invalidateQueries({ queryKey: ["author"] });
  };

  const undoLast = async () => {
    if (!undo) return;
    if (await run(() => api.post(`/books/author-merges/${undo.id}/undo`), t("Merge undone"))) {
      setUndo(null);
      await load();
    }
  };

  const different = async (row: AuthorMergeProposal) => {
    if (await run(() => api.post("/books/authors/different", { a_id: row.target.id, b_id: row.source.id }))) {
      setDone((prev) => new Set([...prev, row.key]));
      toast(t("Kept apart: they will not be proposed again"), "success");
    }
  };

  const saveDaily = async () => {
    if (daily === null) return;
    const n = Math.max(0, Number(daily) || 0);
    if (await run(() => api.put("/admin/settings", { author_bios_daily: n }), t("Saved"))) qc.invalidateQueries({ queryKey: ["settings"] });
    setDaily(null);
  };

  const open = rows ? openRows(rows, done) : [];
  return (
    <section className="panel" id="authors-to-merge">
      <div className="panel-title">{t("Authors to merge")}</div>
      <p className="muted small">
        {t("Books write one author in many ways (“Sapkowski, Andrzej”, “A. Sapkowski”). The same name in another order, case or with other diacritics is one author by itself, and so are initials that fit only one author. When it could be two people (two authors with the same initials, a surname alone), nothing is merged: the pair is listed here. A merge stays until you undo it.")}
      </p>
      <div className="row gap-s wrap center-v">
        <button className="btn" onClick={load}>
          {t("Show proposals")}
        </button>
        {undo && (
          <span className="small">
            {undo.label}{" "}
            <button className="btn btn-small" onClick={undoLast}>
              {t("Undo")}
            </button>
          </span>
        )}
      </div>
      {rows && (
        <div className="mt">
          {open.length === 0 ? (
            <div className="muted">{t("No authors to merge.")}</div>
          ) : (
            <FoldedList id="authors-to-merge" defaultOpen count={open.length}>
              <div className="author-merge-list">
                {open.map((r) => {
                  const flip = swapped.has(r.key);
                  return (
                    <div key={r.key} className="author-merge-row">
                      <div className="author-merge-pair">
                        <div>
                          <div className="muted small">{t("Stays")}</div>
                          <Who a={flip ? r.source : r.target} />
                        </div>
                        <div>
                          <div className="muted small">{t("Joins it")}</div>
                          <Who a={flip ? r.target : r.source} />
                        </div>
                      </div>
                      <div className="muted small">
                        {t(MERGE_WHY[r.why])}
                        {r.ambiguous && <div className="warn-text">{t("Could also be another author on this list")}</div>}
                      </div>
                      <div className="row gap-s wrap">
                        <button className="btn btn-small btn-primary" onClick={() => merge(r)}>
                          {t("Merge")}
                        </button>
                        <button
                          className="btn btn-small"
                          title={t("The other one stays")}
                          aria-label={t("The other one stays")}
                          onClick={() => setSwapped((prev) => { const n = new Set(prev); if (n.has(r.key)) n.delete(r.key); else n.add(r.key); return n; })}
                        >
                          ⇄
                        </button>
                        <button className="btn btn-small" onClick={() => different(r)}>
                          {t("Different people")}
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </FoldedList>
          )}
        </div>
      )}
      <label className="field mt" id="set-author_bios_daily-tools">
        <span>{t("Author notes by the AI in the background, per day")}</span>
        <input
          inputMode="numeric"
          value={daily ?? String(dailyBios)}
          onChange={(e) => setDaily(e.target.value)}
          onBlur={saveDaily}
          onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLElement).blur()}
        />
        <span className="muted small">{t("0 = only when you click “Write with AI” on an author's page")}</span>
      </label>
    </section>
  );
}
