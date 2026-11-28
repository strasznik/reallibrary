import { useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { useState } from "react";
import { api } from "../api";
import { getLang, t, tn } from "../i18n";
import { bytes } from "../util";
import Modal from "./Modal";

type ExportStats = { books: number; skipped_no_epub: number; skipped_missing_file: number; bytes: number; file_name: string };
type ExportSummary = { all: ExportStats; epub: ExportStats };

/** every book as one ZIP, streamed by the server (GET /api/books/export.zip). A plain link with
 * `download`: the browser saves the stream itself (with its own progress bar), nothing is held in the tab. */
export function exportUrl(onlyEpub: boolean, lang = getLang()): string {
  return `/api/books/export.zip?lang=${lang}${onlyEpub ? "&only_epub=1" : ""}`;
}

function Mode({ stats, onlyEpub, label, hint, onPick }: { stats?: ExportStats; onlyEpub: boolean; label: string; hint: string; onPick: () => void }) {
  return (
    <div className="mt">
      <a className={onlyEpub ? "btn" : "btn btn-primary"} href={exportUrl(onlyEpub)} download={stats?.file_name ?? true} onClick={onPick}>
        <Download size={16} /> {t(label)}
      </a>
      <div className="small muted">
        {t(hint)}
        {stats && (
          <>
            {" "}
            {t("{books} · {size}", { books: tn(stats.books, "{n} book", "{n} books"), size: bytes(stats.bytes) })}
            {stats.skipped_no_epub > 0 && <> · {t("without this format: {n}", { n: stats.skipped_no_epub })}</>}
          </>
        )}
      </div>
    </div>
  );
}

export function BookExportButton() {
  const [open, setOpen] = useState(false);
  const lang = getLang();
  const { data } = useQuery({
    queryKey: ["book-export-summary", lang],
    queryFn: () => api.get<ExportSummary>(`/books/export/summary?lang=${lang}`),
    enabled: open,
  });
  const close = () => setOpen(false);
  return (
    <>
      <button className="btn" onClick={() => setOpen(true)} title={t("Every book as one ZIP: one file per book, in folders by type, author and cycle")}>
        <Download size={16} /> {t("Download all books (EPUB)")}
      </button>
      {open && (
        <Modal title={t("Download all books")} onClose={close}>
          <div className="prose">
            <p>{t("One ZIP with one file per book, in folders Type / Author / Cycle. It is big (several GB) and starts at once; the browser shows its progress.")}</p>
            <p className="small muted">{t("The files keep their contents but get new names: for progress sync on a reader keep document matching on “Binary”.")}</p>
          </div>
          <Mode stats={data?.all} onlyEpub={false} label="EPUB, else MOBI" hint="Each book's EPUB; a book without one comes as MOBI or AZW3." onPick={close} />
          <Mode stats={data?.epub} onlyEpub label="Only EPUB (Xteink)" hint="Only EPUB books, for readers like the Xteink X4 with CrossPoint." onPick={close} />
        </Modal>
      )}
    </>
  );
}
