// Admin -> Tools -> "Book
// names". Library books whose name the app would fix but cannot, because the name is locked (typed by you, or an AI
// suggestion you applied: the app cannot tell which), one "Apply" each; the renames the app made (the one-time pass
// after the update, the AI job, your clicks), each with "Undo"; and "Ask the AI" for the books only the AI can still
// name. Backend: services/book_titles.py.
import { useState } from "react";
import { Link } from "react-router";
import { api, type BookNameRow, type BookNamesPlan } from "../api";
import { t, tn } from "../i18n";
import { useRun, useToast } from "./Toast";
import FoldedList from "./FoldedList";

const SOURCES: Record<string, string> = {
  sibling: "another format of the book",
  bn: "Biblioteka Narodowa",
  openlibrary: "Open Library",
  google: "Google Books",
  ai: "AI",
  filename: "file name",
  clean: "title cleanup",
  cycle: "cycle in the titles",
  correction: "the corrections review",
};

function sourceLabel(source: string | null): string {
  return source ? t(SOURCES[source] ?? source) : "";
}

export default function BookNames() {
  const run = useRun();
  const toast = useToast();
  const [plan, setPlan] = useState<BookNamesPlan | null>(null);

  const load = () =>
    run(async () => {
      setPlan(await api.get<BookNamesPlan>("/admin/book-names"));
    });

  const apply = async (row: BookNameRow) => {
    if (await run(() => api.post("/admin/book-names/apply", { comic_id: row.comic_id, title: row.new_title, series: row.new_series }), t("Renamed"))) await load();
  };

  const undo = async (id: number) => {
    if (await run(() => api.post(`/admin/book-names/${id}/undo`), t("Rename undone"))) await load();
  };

  // the pass that ran once after the update, again on request (same rules: your locks and the
  // renames you undid stay as they are); never queued twice
  const runAgain = async () => {
    let already = false;
    const ok = await run(async () => {
      already = (await api.post<{ job_id: number; already: boolean }>("/admin/book-names/run")).already;
    });
    if (ok) toast(already ? t("The book names pass is already waiting or running.") : t("Book names pass queued — progress in the jobs panel."), already ? "info" : "success");
  };

  const askAi = async () => {
    let books = 0;
    const ok = await run(async () => {
      books = (await api.post<{ job_id: number | null; books: number }>("/admin/book-names/ask-ai")).books;
    });
    if (ok) toast(books ? tn(books, "The AI will be asked about 1 book", "The AI will be asked about {n} books") : t("No books for the AI"), "success");
  };

  return (
    <section className="panel" id="book-names">
      <div className="panel-title">{t("Book names")}</div>
      <p className="muted small">
        {t("Books named after a shop's web address (“przewodnik-ogrodnika-…-ebooksklep”), titles ending in “eBook. Pdf”, an edition in the title and cycles whose volumes were separate series are fixed by the app on its own, never over a name you typed. A locked name is only listed here: apply the proposal with one click. Every rename can be undone. Folders and file names follow at the next “Tidy up folders”.")}
      </p>
      <div className="row gap-s wrap center-v">
        <button className="btn" onClick={load}>
          {t("Show")}
        </button>
        <button className="btn" onClick={runAgain} title={t("Runs the book names pass again: names and cycles, never over a name you locked or a rename you undid")}>
          {t("Run again")}
        </button>
        <button className="btn" onClick={askAi}>
          {t("Ask the AI")}
        </button>
        {plan?.ai.job && <span className="muted small">{t("The AI is working on book names")}</span>}
      </div>
      {plan && (
        <div className="mt">
          <p className="small"><strong>{t("Locked names to review")}</strong></p>
          {plan.review.length === 0 ? (
            <div className="muted">{t("Nothing to review.")}</div>
          ) : (
            <FoldedList id="book-names-review" defaultOpen count={plan.review.length}>
              <div className="author-merge-list">
                {plan.review.map((r) => (
                  <div key={r.comic_id} className="author-merge-row">
                    <div>
                      <Link to={`/comic/${r.comic_id}`} target="_blank" className="break">
                        {r.title}
                      </Link>
                      {r.series && r.series !== r.title && <div className="muted small">{t("Series name")}: {r.series}</div>}
                      <div className="muted small break">{r.file_name}</div>
                    </div>
                    <div>
                      <div className="muted small">{t("Proposed")}</div>
                      <div className="break">{r.new_title}</div>
                      {(r.new_series !== r.new_title || r.new_series !== r.series) && (
                        <div className="muted small">{t("Series name")}: {r.new_series}</div>
                      )}
                      {r.edition && <div className="muted small">{t("Edition")}: {r.edition}</div>}
                      <div className="muted small">{t("From: {source}", { source: sourceLabel(r.source) })}</div>
                    </div>
                    <div className="row gap-s wrap">
                      <button className="btn btn-small btn-primary" onClick={() => apply(r)}>
                        {t("Apply")}
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </FoldedList>
          )}
          <p className="small mt"><strong>{t("Renamed books")}</strong></p>
          {plan.renames.length === 0 ? (
            <div className="muted">{t("No renames to undo.")}</div>
          ) : (
            <FoldedList id="book-names-renames" defaultOpen count={plan.renames.length}>
              <div className="author-merge-list">
                {plan.renames.map((r) => (
                  <div key={r.id} className="author-merge-row">
                    <div>
                      <Link to={`/comic/${r.comic_id}`} target="_blank" className="break">
                        {r.new_title}
                      </Link>
                      {r.new_series && r.new_series !== r.new_title && <div className="muted small">{t("Series name")}: {r.new_series}</div>}
                      <div className="muted small break">{t("Was: {name}", { name: r.old_title ?? "" })}</div>
                      <div className="muted small">{t("From: {source}", { source: sourceLabel(r.source) })}</div>
                    </div>
                    <div className="row gap-s wrap">
                      <button className="btn btn-small" onClick={() => undo(r.id)}>
                        {t("Undo")}
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </FoldedList>
          )}
        </div>
      )}
    </section>
  );
}
