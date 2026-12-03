// 0.90: "My notes": every series, item and video course with the user's own notes or files (the own folders), a
// text search over the notes (run on the server only when Search is pressed: it reads every note), and the notes
// whose entry is gone ("orphaned": re-attach or forget the record; the files stay) or whose lesson / chapter was
// renamed (attached on the course's page). Opening the page reads the own folders to count their files.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Clapperboard, FileText, Layers, MonitorPlay, NotebookPen, ScrollText, Search } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { api } from "../api";
import { Empty } from "../components/Cards";
import { LoadError } from "../components/LoadError";
import { Confirm } from "../components/Modal";
import FoldedList from "../components/FoldedList";
import { useRun } from "../components/Toast";
import { t, tn } from "../i18n";
import { notesLink, orphanTarget, type NotesRow, type NotesHit, type OwnNames } from "../ownNotes";
import { dateTime } from "../util";

function KindIcon({ kind }: { kind: string }) {
  if (kind === "video") return <Clapperboard size={16} />;
  if (kind === "series") return <Layers size={16} />;
  if (kind === "article") return <ScrollText size={16} />;
  if (kind === "watch_later") return <MonitorPlay size={16} />;
  return <FileText size={16} />;
}

const KIND_LABEL: Record<string, string> = { series: "A series", comic: "An item", video: "Video course", article: "An article", watch_later: "A saved video" };

export default function NotesPage() {
  const qc = useQueryClient();
  const run = useRun();
  const { data, error, isLoading, refetch, isFetching } = useQuery({
    queryKey: ["own-notes"],
    queryFn: () => api.get<{ items: NotesRow[]; names?: OwnNames }>("/own-notes"),
    refetchOnWindowFocus: false,
  });
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<NotesHit[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [forget, setForget] = useState<NotesRow | null>(null);
  const [targets, setTargets] = useState<Record<number, string>>({});

  const search = async (e: FormEvent) => {
    e.preventDefault();
    if (!q.trim()) return;
    setSearching(true);
    try {
      await run(async () => setHits((await api.post<{ items: NotesHit[] }>("/own-notes/search", { q: q.trim() })).items));
    } finally {
      setSearching(false);
    }
  };
  const attach = async (row: NotesRow) => {
    const id = orphanTarget(targets[row.id] ?? "");
    if (!id) return;
    if (await run(() => api.post(`/own-notes/orphans/${row.id}/attach`, { kind: row.base_kind, id }), t("Attached"))) {
      void qc.invalidateQueries({ queryKey: ["own-notes"] });
      void qc.invalidateQueries({ queryKey: ["own"] });
    }
  };

  const items = data?.items ?? [];
  const live = items.filter((r) => !r.orphan && !r.gone);
  const orphans = items.filter((r) => r.orphan || r.gone);
  const strays = live.filter((r) => (r.stray ?? 0) > 0);
  return (
    <div className="page notes-page" data-testid="notes-page">
      <div className="page-head">
        <div>
          <h1>{t("My notes")}</h1>
          <div className="muted">
            {data?.names
              ? t("Series, items and video courses with your own notes or files (the “{folder}” folders).", { folder: data.names.own })
              : t("Series, items and video courses with your own notes or files.")}
          </div>
        </div>
      </div>
      <form className="row gap-s wrap center-v notes-search" onSubmit={(e) => void search(e)}>
        <input className="grow" type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("Text in the notes")}
               aria-label={t("Text in the notes")} maxLength={200} data-testid="notes-search" />
        <button className="btn" type="submit" disabled={!q.trim() || searching}><Search size={16} /> {t("Search")}</button>
      </form>
      {hits && (
        <section className="notes-section" data-testid="notes-hits">
          <h2>{tn(hits.length, "{n} note found", "{n} notes found")}</h2>
          <ul className="notes-list">
            {hits.map((h, i) => (
              <li key={`${h.id}-${h.level}-${i}`}>
                <KindIcon kind={h.base_kind} />
                <div className="grow notes-item">
                  {notesLink(h) ? <Link to={notesLink(h)!}>{h.name || t("(no name)")}</Link> : <span>{h.name || t("(no name)")}</span>}
                  {h.level && <span className="small muted"> · {h.level}</span>}
                  <div className="small muted notes-snippet">{h.snippet}</div>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}
      {isLoading ? (
        <div className="page-loading" />
      ) : error && !data ? (
        <LoadError error={error} onRetry={refetch} busy={isFetching} />
      ) : !items.length ? (
        <Empty>{t("No notes yet: open “My notes and files” on a series, an item or a video course.")}</Empty>
      ) : (
        <>
          <section className="notes-section">
            <ul className="notes-list" data-testid="notes-list">
              {live.map((r) => (
                <li key={r.id} data-testid="notes-row">
                  <KindIcon kind={r.kind} />
                  <div className="grow notes-item">
                    <Link to={notesLink(r)!}>{r.name || t("(no name)")}</Link>
                    <div className="small muted">
                      {[t(KIND_LABEL[r.kind] ?? r.kind), r.library, r.has_note ? t("note") : null,
                        r.files ? tn(r.files, "{n} file", "{n} files") : null, dateTime(r.updated_at)].filter(Boolean).join(" · ")}
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          </section>
          {(orphans.length > 0 || strays.length > 0) && (
            <section className="notes-section" data-testid="notes-orphans">
              <h2><NotebookPen size={18} /> {t("Orphaned notes")}</h2>
              <p className="small muted">{t("Notes and files whose series, item or lesson is no longer in the library. The files stay where they are.")}</p>
              <FoldedList id="notes-orphans" count={orphans.length + strays.length}>
                <ul className="notes-list">
                  {strays.map((r) => (
                    <li key={`stray-${r.id}`}>
                      <Clapperboard size={16} />
                      <div className="grow notes-item">
                        <Link to={notesLink(r)!}>{r.name}</Link>
                        <div className="small muted">
                          {tn(r.stray ?? 0, "{n} lesson or chapter no longer in this course: attach it in the course's “My notes and files”",
                            "{n} lessons or chapters no longer in this course: attach them in the course's “My notes and files”")}
                        </div>
                      </div>
                    </li>
                  ))}
                  {orphans.map((r) => (
                    <li key={r.id} data-testid="notes-orphan">
                      <KindIcon kind={r.base_kind} />
                      <div className="grow notes-item">
                        <span>{r.name || t("(no name)")}</span>
                        <div className="small muted notes-path" title={r.path}>
                          {[t(KIND_LABEL[r.base_kind] ?? r.base_kind), r.exists ? tn(r.files, "{n} file", "{n} files") : t("folder gone"), r.path].join(" · ")}
                        </div>
                        {r.orphan && r.exists && (
                          <div className="row gap-s wrap center-v">
                            <input value={targets[r.id] ?? ""} onChange={(e) => setTargets((m) => ({ ...m, [r.id]: e.target.value }))}
                                   placeholder={r.base_kind === "series" ? t("Address of a series (…/series/123)") : r.base_kind === "video" ? t("Address of a course (…/video/123)") : r.base_kind === "article" ? t("Address of an article (…/article/123)") : t("Address of an item (…/comic/123)")}
                                   aria-label={t("Attach to")} data-testid="orphan-target" />
                            <button className="btn btn-small" disabled={!orphanTarget(targets[r.id] ?? "")} onClick={() => void attach(r)} data-testid="orphan-attach">
                              {t("Attach")}
                            </button>
                          </div>
                        )}
                      </div>
                      {r.orphan && (
                        <button className="btn btn-small" onClick={() => setForget(r)} data-testid="orphan-forget">{t("Forget")}</button>
                      )}
                    </li>
                  ))}
                </ul>
              </FoldedList>
            </section>
          )}
        </>
      )}
      {forget && (
        <Confirm title={t("Forget these notes")} confirmLabel="Forget" onClose={() => setForget(null)}
                 text={<p>{t("The app stops listing them. The folder and its files stay on the disk: {path}", { path: forget.path })}</p>}
                 onConfirm={async () => {
                   await api.del(`/own-notes/orphans/${forget.id}`);
                   void qc.invalidateQueries({ queryKey: ["own-notes"] });
                 }} />
      )}
    </div>
  );
}
