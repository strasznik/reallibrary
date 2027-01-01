// A Magazines library: series that are specials or single years of another magazine there ("Example Weekly The Book of
// Bikes" beside "Example Weekly"; backend services/magazines.py ``misfiled``). The list says what every file becomes;
// nothing changes without a click, each join has its Undo, "Keep separate" ends the question for good.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Undo2 } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { api, type JoinedFile, type MagazineToJoin } from "../api";
import { t, tn } from "../i18n";
import { issueFacts } from "../magazine";
import FoldedList from "./FoldedList";
import { LoadError } from "./LoadError";
import SelectAll from "./SelectAll";
import { useRun } from "./Toast";

/** "Special: The Book of Bikes · 2019", "Issue 187 · 2018": what a file is in its magazine. */
export function joinedAs(f: JoinedFile): string {
  const facts = issueFacts({ ...f, magazine: { hint: false, special: f.special, month: f.month } });
  if (!facts) return "";
  const what = facts.special
    ? facts.topic ? t("Special: {topic}", { topic: facts.topic }) : t("Special")
    : facts.number ? t("Issue {n}", { n: facts.number }) : t("Numbered issue");
  return [what, facts.date].filter(Boolean).join(" · ");
}

export default function MagazinesToJoin({ libraryId }: { libraryId: number }) {
  const run = useRun();
  const qc = useQueryClient();
  const key = ["magazines-to-join", libraryId];
  const { data, error, refetch, isFetching } = useQuery({ queryKey: key, queryFn: () => api.get<{ items: MagazineToJoin[]; joined: { merge_id: number; source: string; target: string }[] }>(`/libraries/${libraryId}/magazines-to-join`) });
  const [off, setOff] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const rows = data?.items ?? [];
  const done = data?.joined ?? [];
  if (error && !data) {
    return (
      <section className="panel magazines-to-join">
        <div className="panel-title">{t("Series that belong to another magazine")}</div>
        <LoadError error={error} onRetry={refetch} busy={isFetching} />
      </section>
    );
  }
  if (!rows.length && !done.length) return null;
  const picked = rows.filter((r) => !off.has(r.id));

  const act = async (work: () => Promise<void>) => {
    if (busy) return;
    setBusy(true);
    await run(work);
    await qc.invalidateQueries();
    setBusy(false);
  };
  const join = () =>
    act(async () => {
      for (const r of picked) {
        await api.post(`/series/${r.id}/into-magazine`);
      }
    });
  const undo = (id: number) =>
    act(async () => {
      await api.post(`/series-merges/${id}/undo`);
    });

  return (
    <section className="panel magazines-to-join" data-testid="magazines-to-join">
      {rows.length > 0 && (
        <>
          <div className="panel-title">{tn(rows.length, "{n} series belongs to another magazine", "{n} series belong to another magazine")}</div>
          <p className="muted small">
            {t("By their names these are specials or issues of a magazine you already have. Check what each file becomes, then join them. Every join can be undone; files stay where they are until you tidy up the folders.")}
          </p>
          {rows.length > 1 && (
            <div className="row gap-s wrap mb">
              <SelectAll count={rows.length} disabled={busy} onAll={() => setOff(new Set())} onNone={() => setOff(new Set(rows.map((r) => r.id)))} />
            </div>
          )}
          <FoldedList id="magazines-to-join" count={rows.length}>
            <div className="author-merge-list">
              {rows.map((r) => (
                <div key={r.id} className="author-merge-row">
                  <label className="row gap-s">
                    <input
                      type="checkbox"
                      checked={!off.has(r.id)}
                      onChange={(e) => setOff((prev) => { const n = new Set(prev); if (e.target.checked) n.delete(r.id); else n.add(r.id); return n; })}
                    />
                    <span className="grow break">
                      <Link to={`/series/${r.id}`}>{r.name}</Link> → <strong>{r.target.name}</strong>
                    </span>
                  </label>
                  <ul className="small magazines-to-join-files">
                    {r.items.map((f) => (
                      <li key={f.id} className="break">
                        <strong>{joinedAs(f)}</strong> <span className="muted">{f.file}</span>
                      </li>
                    ))}
                  </ul>
                  <div>
                    <button type="button" className="btn btn-small btn-ghost" disabled={busy}
                      onClick={() => void act(async () => { await api.post(`/series/${r.id}/own-magazine`); })}>
                      {t("Keep separate")}
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </FoldedList>
          <button type="button" className="btn btn-primary mt" disabled={busy || !picked.length} onClick={() => void join()}>
            {t("Join the selected ({n})", { n: picked.length })}
          </button>
        </>
      )}
      {done.length > 0 && (
        <FoldedList id="magazines-joined" at={0} count={done.length} summary={t("Joined in the last 30 days ({n})", { n: done.length })} className="mt">
          {done.map((d) => (
            <div key={d.merge_id} className="row gap-s wrap center-v small">
              <span className="grow break">{t("“{source}” joined “{target}”", { source: d.source, target: d.target })}</span>
              <button type="button" className="btn btn-small" disabled={busy} onClick={() => void undo(d.merge_id)}>
                <Undo2 size={14} aria-hidden /> {t("Undo")}
              </button>
            </div>
          ))}
        </FoldedList>
      )}
    </section>
  );
}
