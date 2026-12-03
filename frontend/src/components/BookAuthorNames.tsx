// Admin -> Tools -> "Book authors". The one-time pass puts the authors of books in order with the one rule
// (people, given name first, ", " between them); authors you locked are only listed here, with one click to apply.
// Backend: services/book_author_names.py.
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api, type BookAuthorsPlan } from "../api";
import { t } from "../i18n";
import { refreshLikeJob } from "../jobRefresh";
import { useRun, useToast } from "./Toast";
import FoldedList from "./FoldedList";

export default function BookAuthorNames() {
  const run = useRun();
  const toast = useToast();
  const qc = useQueryClient();
  const [plan, setPlan] = useState<BookAuthorsPlan | null>(null);

  const load = () =>
    run(async () => {
      setPlan(await api.get<BookAuthorsPlan>("/admin/book-authors"));
    });

  const apply = async (id: number) => {
    if (await run(() => api.post(`/admin/book-authors/${id}/apply`), t("Authors changed"))) {
      refreshLikeJob(qc, "book_authors_pass"); // 0.90: the book's pages and lists too, not only this panel
      await load();
    }
  };

  const runAgain = async () => {
    let already = false;
    const ok = await run(async () => {
      already = (await api.post<{ job_id: number; already: boolean }>("/admin/book-authors/run")).already;
    });
    if (ok) toast(already ? t("The book authors pass is already waiting or running.") : t("Book authors pass queued — progress in the jobs panel."), already ? "info" : "success");
  };

  return (
    <section className="panel" id="book-authors">
      <div className="panel-title">{t("Book authors")}</div>
      <p className="muted small">
        {t("Every source of a book's authors (file name, the file's metadata, the AI, catalogues, your Author field in the Dump) is read the same way: people one by one, given name first, a comma between them. “Family, Given” is turned round, names an old version split on their commas are paired again, life years, translators, duplicates and the publisher go. Authors you locked are only listed here.")}
      </p>
      <div className="row gap-s wrap center-v">
        <button className="btn" onClick={load}>
          {t("Show")}
        </button>
        <button className="btn" onClick={runAgain} title={t("Puts the authors of books in order again, never over authors you locked")}>
          {t("Run again")}
        </button>
        {plan?.pending && <span className="muted small">{t("The book authors pass has not finished yet")}</span>}
      </div>
      {plan && (
        <div className="mt">
          <p className="small"><strong>{t("Locked authors to review")}</strong></p>
          {plan.locked.length === 0 ? (
            <div className="muted">{t("Nothing to review.")}</div>
          ) : (
            <FoldedList id="book-authors-locked" defaultOpen count={plan.locked.length}>
              <div className="author-merge-list">
                {plan.locked.map((r) => (
                  <div key={r.comic_id} className="author-merge-row">
                    <div>
                      <Link to={`/comic/${r.comic_id}`} target="_blank" className="break">
                        {r.title}
                      </Link>
                      <div className="muted small break">{r.names.join(" | ")}</div>
                    </div>
                    <div>
                      <div className="muted small">{t("Proposed")}</div>
                      <div className="break">{r.proposed.join(", ")}</div>
                    </div>
                    <div className="row gap-s wrap">
                      <button className="btn btn-small btn-primary" onClick={() => apply(r.comic_id)}>
                        {t("Apply")}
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
