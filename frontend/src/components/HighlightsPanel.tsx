// 0.56: highlights and notes imported from KOReader and Kindle. On a book page (comicId) the book's own; on the
// account page every book's, with the books that matched nothing. Import (a file read in the browser, sent as text),
// search, Markdown export, delete one.
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Highlighter, Trash2, Upload } from "lucide-react";
import { useRef, useState } from "react";
import { Link } from "react-router";
import { api } from "../api";
import { t } from "../i18n";
import {
  HIGHLIGHT_FILES,
  HIGHLIGHT_MAX_BYTES,
  highlightWhere,
  importSummary,
  type HighlightList,
  type ImportResult,
} from "../sendToReader";
import { dateTime } from "../util";
import { LoadError } from "./LoadError";
import { Confirm } from "./Modal";
import { useRun, useToast } from "./Toast";

export default function HighlightsPanel({ comicId, title }: { comicId?: number; title?: string }) {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const input = useRef<HTMLInputElement>(null);
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [result, setResult] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);
  const timer = useRef<number | null>(null);
  const params = new URLSearchParams();
  if (comicId) params.set("comic_id", String(comicId));
  if (query) params.set("q", query);
  const { data, error, refetch, isFetching } = useQuery({
    queryKey: ["highlights", comicId ?? 0, query],
    queryFn: () => api.get<HighlightList>(`/highlights?${params}`),
    placeholderData: keepPreviousData,
  });
  const typed = (value: string) => {
    setQ(value);
    if (timer.current) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setQuery(value.trim()), 300);
  };

  const upload = async (file: File) => {
    if (file.size > HIGHLIGHT_MAX_BYTES) return toast(t("The file is too big for highlights"), "error");
    const text = await file.text();
    await run(async () => {
      const res = await api.post<ImportResult>("/highlights/import", { file_name: file.name, text, comic_id: comicId ?? null });
      setResult(importSummary(res, t));
      qc.invalidateQueries({ queryKey: ["highlights"] });
      qc.invalidateQueries({ queryKey: ["send-info"] });
    });
  };
  const remove = (id: number) =>
    run(async () => {
      await api.del(`/highlights/${id}`);
      qc.invalidateQueries({ queryKey: ["highlights"] });
      qc.invalidateQueries({ queryKey: ["send-info"] });
    });

  const items = data?.items ?? [];
  const exportHref = `/api/highlights/export?${params}`;
  // a book page without highlights and no search: one line with the import button, no empty panel
  const empty = !query && (data?.total ?? 0) === 0;
  return (
    <section className="panel highlights" id="highlights">
      <div className="row gap-s wrap center-v">
        <div className="panel-title grow" style={{ margin: 0 }}>
          <Highlighter size={16} /> {title ?? t("Highlights and notes")}
          {data && data.total > 0 && <span className="muted small"> · {data.total}</span>}
        </div>
        <button className="btn btn-small" onClick={() => input.current?.click()}>
          <Upload size={14} /> {t("Import highlights")}
        </button>
        {!empty && (
          <a className="btn btn-small" href={exportHref} download>
            <Download size={14} /> {t("Export as Markdown")}
          </a>
        )}
        <input
          ref={input}
          type="file"
          hidden
          accept={HIGHLIGHT_FILES}
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = "";
            if (file) upload(file);
          }}
        />
      </div>
      <p className="small muted">
        {t("From KOReader: Export highlights as JSON or Markdown, or the book's metadata.*.lua file from its .sdr folder. From a Kindle: documents/My Clippings.txt (over USB). Importing again adds only what is new.")}
      </p>
      {result && <div className="small strong mb">{result}</div>}
      {!empty && (
        <input
          className="input mb"
          type="search"
          value={q}
          onChange={(e) => typed(e.target.value)}
          placeholder={t("Search highlights and notes")}
          aria-label={t("Search highlights and notes")}
        />
      )}
      {error && !data && <LoadError error={error} onRetry={refetch} busy={isFetching} />}
      {query && data && items.length === 0 && <div className="small muted">{t("Nothing found")}</div>}
      <ul className="highlight-list">
        {items.map((h) => (
          <li key={h.id} className="highlight">
            {!comicId && (
              <div className="small strong">
                {h.comic_id ? <Link to={`/comic/${h.comic_id}`}>{h.book_title}</Link> : <span title={t("Not found in the library")}>{h.book_title} ({t("not in the library")})</span>}
              </div>
            )}
            {h.text && <blockquote>{h.text}</blockquote>}
            {h.note && (
              <div className="highlight-note">
                <span className="strong">{t("Note")}:</span> {h.note}
              </div>
            )}
            <div className="row gap-s center-v small muted">
              <span className="grow">
                {[highlightWhere(h, t), h.created_at ? dateTime(h.created_at) : "", h.source === "kindle" ? "Kindle" : h.source === "crosspoint" ? "CrossPoint" : "KOReader"].filter(Boolean).join(" · ")}
              </span>
              <button className="icon-btn small" onClick={() => setDeleting(h.id)} aria-label={t("Delete")} title={t("Delete")}>
                <Trash2 size={14} />
              </button>
            </div>
          </li>
        ))}
      </ul>
      {deleting !== null && (
        <Confirm
          title={t("Delete this highlight?")}
          text={t("It is deleted from the library for good. What is on your e-reader stays: importing its file again brings the highlight back.")}
          confirmLabel="Delete"
          danger
          onConfirm={() => remove(deleting)}
          onClose={() => setDeleting(null)}
        />
      )}
      {data && data.total > items.length && <div className="small muted">{t("Showing {n} of {total}; search to narrow it down.", { n: items.length, total: data.total })}</div>}
    </section>
  );
}
