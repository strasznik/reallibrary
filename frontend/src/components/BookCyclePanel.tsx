// 0.56 (books part 1): a Books series as a book cycle: volumes owned of the total, the missing ones, the next
// unread one, and (admins) the number of volumes in all ("" = unknown; the user's number is never overwritten by
// the AI or another source). Data: GET /series/{id} -> cycle (services/book_cycles.view).
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api, type BookCycle } from "../api";
import { t } from "../i18n";
import { useRun } from "./Toast";

export default function BookCyclePanel({ seriesId, cycle, canEdit }: { seriesId: number; cycle: BookCycle; canEdit: boolean }) {
  const run = useRun();
  const qc = useQueryClient();
  const [draft, setDraft] = useState<string | null>(null);
  const next = cycle.volumes.find((v) => v.id === cycle.next_id);
  const value = draft ?? (cycle.total != null ? String(cycle.total) : "");
  const save = async () => {
    if (draft === null) return;
    const total = draft.trim() === "" ? null : Number(draft.trim());
    const ok = await run(() => api.put(`/books/cycles/${seriesId}/total`, { total }), t("Saved"));
    setDraft(null);
    if (ok) qc.invalidateQueries({ queryKey: ["series-detail"] });
  };
  return (
    <section className="panel book-cycle" aria-label={t("Book cycle")}>
      <div className="panel-title">{t("Book cycle")}</div>
      <div className="row gap-s wrap center-v small">
        <span>
          {cycle.total
            ? t("{n} of {total} volumes", { n: cycle.owned, total: cycle.total })
            : t("{n} volumes, total unknown", { n: cycle.owned })}
          {cycle.total_source && cycle.total_source !== "owner" && (
            <span className="muted"> · {t("total from {source}", { source: cycle.total_source === "ai" ? t("the AI") : cycle.total_source })}</span>
          )}
        </span>
        {cycle.missing.length > 0 && (
          <span className="muted">· {t("missing: {list}", { list: cycle.missing.join(", ") })}</span>
        )}
      </div>
      {next ? (
        <div className="small mt-s">
          {t("Next unread:")}{" "}
          <Link to={`/comic/${next.id}`}>
            {next.number ? `${t("Vol. {n}", { n: next.number })} · ` : ""}
            {next.title ?? ""}
          </Link>
        </div>
      ) : (
        cycle.volumes.length > 0 && <div className="small muted mt-s">{t("Every volume you have is read.")}</div>
      )}
      {canEdit && (
        <label className="field mt-s cycle-total">
          <span>{t("Volumes in all")}</span>
          <input
            value={value}
            inputMode="numeric"
            placeholder={t("unknown")}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={save}
            onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLElement).blur()}
          />
        </label>
      )}
    </section>
  );
}
