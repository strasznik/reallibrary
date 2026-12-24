import { useQueryClient } from "@tanstack/react-query";
import { BookSearch, ExternalLink, ImageOff } from "lucide-react";
import { useState } from "react";
import { api, type ComicDetail } from "../api";
import { t } from "../i18n";
import { isbn13 } from "../util";
import { filledBySource, ISBN_CATALOGUES, ISBN_FIELD_LABELS, lookupStatus, onlineCover, otherBooks } from "../isbnLookup";
import { useRun, useToast } from "./Toast";

/** The book page's "From ISBN" row: what the catalogues filled, the user's "Fetch by ISBN" and "Use the file's cover". */
export function IsbnLookupRow({ c, admin }: { c: ComicDetail; admin: boolean }) {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const info = c.isbn_lookup;
  if (!info) return null;
  const byIssn = info.by === "issn"; // a magazine, looked up by its ISSN in the National Library
  const ident = byIssn ? c.issn : c.isbn;
  const online = onlineCover(info.cover_source);
  const groups = filledBySource(info.fields);
  const proposed = filledBySource(info.proposed);
  const other = otherBooks(info.other);
  const statusText = lookupStatus(ident, info.status, groups.length + proposed.length, !!other);
  // the English texts of lookupStatus, written out for the i18n check
  const STATUS: Record<string, string> = {
    "Add the ISBN (Edit) to look the book up online": t("Add the ISBN (Edit) to look the book up online"),
    "Found, nothing was missing": t("Found, nothing was missing"),
    "No catalogue knows this ISBN": t("No catalogue knows this ISBN"),
    "The catalogue has another book under this ISBN": t("The catalogue has another book under this ISBN"),
    "Nothing was missing": t("Nothing was missing"),
    "Not looked up yet": t("Not looked up yet"),
  };
  const status = statusText ? STATUS[statusText] ?? statusText : null;

  const fetchNow = async () => {
    setBusy(true);
    if (await run(() => api.post(`/comics/${c.id}/isbn-lookup`)))
      toast(byIssn ? t("Looking the ISSN up in the background…") : t("Looking the ISBN up in the background…"), "success");
    setBusy(false);
  };
  const fileCover = async () => {
    setBusy(true);
    if (await run(() => api.post(`/comics/${c.id}/cover/file`), t("The file's cover is back"))) {
      qc.invalidateQueries({ queryKey: ["comic", c.id] });
      qc.invalidateQueries({ queryKey: ["comics"] });
    }
    setBusy(false);
  };

  return (
    <div className="isbn-lookup">
      <dt
        title={
          byIssn
            ? t("Biblioteka Narodowa fills only empty fields of the issue and the magazine; your own edits are never changed")
            : info.kind === "comic"
              ? t("Open Library, Google Books and Biblioteka Narodowa fill only fields ComicVine and you left empty; a description waits as a proposal")
              : t("Open Library, Google Books and Biblioteka Narodowa fill only empty fields; your own edits are never changed")
        }
      >
        {byIssn ? t("From ISSN") : t("From ISBN")}
      </dt>
      <dd>
        {status && <span className="muted">{status}</span>}
        {other && <div className="muted small">{t("Left out, another book: {titles}", { titles: other })}</div>}
        {groups.map(([source, fields]) => (
          <div key={source} className="small">
            {info.links[source] ? (
              <a href={info.links[source]} target="_blank" rel="noreferrer">
                {ISBN_CATALOGUES[source]} <ExternalLink size={11} />
              </a>
            ) : (
              <span className="strong">{ISBN_CATALOGUES[source]}</span>
            )}
            : {fields.map((f) => t(ISBN_FIELD_LABELS[f])).join(", ")}
          </div>
        ))}
        {proposed.map(([source, fields]) => (
          <div key={`p-${source}`} className="muted small">
            {t("Proposed by {source} (Admin → Gaps after updates): {fields}", {
              source: ISBN_CATALOGUES[source],
              fields: fields.map((f) => t(ISBN_FIELD_LABELS[f])).join(", "),
            })}
          </div>
        ))}
        {info.record_isbn && (
          <div className="muted small">{t("Found under another ISBN of the file: {isbn}", { isbn: info.record_isbn })}</div>
        )}
        {info.print_pages != null && (
          <div className="muted small">{t("Printed edition: {n} pages", { n: String(info.print_pages) })}</div>
        )}
        {admin && (
          <div className="row gap-s wrap isbn-lookup-actions">
            <button
              className="btn btn-small"
              disabled={busy || (byIssn ? !c.issn : !c.isbn || !isbn13(c.isbn))}
              onClick={fetchNow}
            >
              <BookSearch size={14} /> {byIssn ? t("Fetch by ISSN") : t("Fetch by ISBN")}
            </button>
            {online && (
              <button className="btn btn-small" disabled={busy} onClick={fileCover} title={t("The cover comes from {source}", { source: ISBN_CATALOGUES[info.cover_source!] })}>
                <ImageOff size={14} /> {t("Use the file's cover")}
              </button>
            )}
          </div>
        )}
      </dd>
    </div>
  );
}

/** 0.56: the Dump's ISBN field for a book: saved on the file's own row (the editor's rule: the user's ISBN is locked) and
 *  looked up online once the book is in Books. */
export function DumpIsbnField({ comicId, value }: { comicId: number; value: string | null | undefined }) {
  const run = useRun();
  const [text, setText] = useState(value ?? "");
  const [saved, setSaved] = useState(value ?? "");
  const bad = !!text.trim() && isbn13(text) === null;
  const save = async () => {
    if (bad || text.trim() === saved.trim()) return;
    const ok = await run(() => api.patch(`/comics/${comicId}`, { isbn: text.trim() || null }), t("ISBN saved"));
    if (ok) {
      const clean = text.trim() ? (isbn13(text) ?? text.trim()) : "";
      setText(clean);
      setSaved(clean);
    }
  };
  return (
    <label className="field">
      <span>ISBN</span>
      <input
        value={text}
        inputMode="numeric"
        placeholder={t("ISBN-10 or ISBN-13, hyphens allowed")}
        aria-invalid={bad || undefined}
        onChange={(e) => setText(e.target.value)}
        onBlur={save}
        onKeyDown={(e) => {
          if (e.key === "Enter") (e.target as HTMLInputElement).blur();
        }}
      />
      {bad && <span className="warn-text small">{t("Not a valid ISBN: the check digit does not match")}</span>}
    </label>
  );
}
