// 1.4: "Make an EPUB copy" of a book's PDF (backend services/pdf_epub.py). Admins of a managed Books library: the
// button on the book page (with the job's progress line, Stop, and the result) and an icon on each PDF in the book's
// files. The dialog says what happens (a new EPUB next to the PDF, another format of the book; the PDF stays as it is),
// asks before the copy becomes another quality version of an existing EPUB, and offers "Improve the structure with
// AI" only while an AI provider is switched on. Nothing starts without the click; the state is read from the database
// only (GET /comics/{id}/epub-copy), polled while a job waits or runs.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpen, CircleCheck, FileOutput, LoaderCircle } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { api } from "../api";
import { t } from "../i18n";
import { jobMessage } from "../jobMessages";
import { serverText } from "../api";
import Modal from "./Modal";
import StopJobButton from "./StopJobButton";
import { useRun } from "./Toast";

export interface EpubCopyJob {
  id: number;
  type: "pdf_epub" | "pdf_epub_ai";
  status: string;
  progress: number;
  total: number;
  message: string | null;
  ai: boolean;
  result_id: number | null;
  finished_at: string | null;
  stop_requested: boolean;
}

export interface EpubCopyState {
  plan: { ok: boolean; reason: string | null; book_id: number | null; pdf_id: number; as_version: boolean; versions: number; ai: boolean; scan: boolean };
  active: EpubCopyJob | null;
  last: EpubCopyJob | null;
}

export function useEpubCopy(pdfId: number, enabled = true) {
  const qc = useQueryClient();
  const query = useQuery({
    queryKey: ["epub-copy", pdfId],
    queryFn: () => api.get<EpubCopyState>(`/comics/${pdfId}/epub-copy`),
    enabled,
    refetchInterval: (q) => (q.state.data?.active ? 2000 : false),
  });
  const active = query.data?.active?.id ?? null;
  const was = useRef<number | null>(null);
  useEffect(() => {
    // a job ended: the book has a new file (its files panel, the lists)
    if (was.current !== null && active === null) qc.invalidateQueries({ queryKey: ["comic"] });
    was.current = active;
  }, [active, qc]);
  return query;
}

/** The dialog: what happens, the version question, the AI option. */
function EpubCopyDialog({ pdfId, state, onClose }: { pdfId: number; state: EpubCopyState; onClose: () => void }) {
  const qc = useQueryClient();
  const run = useRun();
  const [ai, setAi] = useState(false);
  const [busy, setBusy] = useState(false);
  const plan = state.plan;
  const start = async () => {
    setBusy(true);
    const ok = await run(() => api.post(`/comics/${pdfId}/epub-copy`, { ai, as_version: plan.as_version }), t("Making the EPUB copy…"));
    setBusy(false);
    if (ok) {
      qc.invalidateQueries({ queryKey: ["epub-copy", pdfId] });
      onClose();
    }
  };
  return (
    <Modal
      title={t("Make an EPUB copy")}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose} disabled={busy}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" onClick={start} disabled={busy || !plan.ok} data-testid="epub-copy-start">
            <FileOutput size={14} /> {plan.as_version ? t("Make it as another version") : t("Make the EPUB")}
          </button>
        </>
      }
    >
      <p>{t("The text of this PDF is rebuilt into a reflowing e-book: paragraphs, chapters with a table of contents, footnotes as end notes, pictures and the cover. Running headers and page numbers are left out.")}</p>
      <p className="muted small">{t("The EPUB is saved next to the PDF in the book's folder and becomes the book's main file, unless you made another file the main one yourself. The PDF stays as it is, among the book's files.")}</p>
      {plan.as_version && (
        <div className="alert alert-info" data-testid="epub-copy-version">
          {t("This book already has an EPUB. The copy is added as another quality version of the EPUB format; the existing file is not changed.")}
        </div>
      )}
      {plan.ai && (
        <label className="check" data-testid="epub-copy-ai">
          <input type="checkbox" checked={ai} onChange={(e) => setAi(e.target.checked)} /> {t("Improve the structure with AI")}
          <div className="muted small">{t("Short excerpts of the text go to your AI provider, which only marks headings and paragraphs; it never rewrites the text. Counted in the AI usage.")}</div>
        </label>
      )}
      <p className="muted small">{t("Scanned PDFs (pictures of pages without a text layer) cannot be converted. Layouts with several columns, tables or formulas come out simplified.")}</p>
    </Modal>
  );
}

/** The job's line while it waits or runs: message, pages, Stop. */
function JobLine({ job, pdfId }: { job: EpubCopyJob; pdfId: number }) {
  const qc = useQueryClient();
  const share = job.total > 0 ? Math.min(1, job.progress / job.total) : null;
  return (
    <div className="epub-copy-job small" data-testid="epub-copy-job">
      <div className="row gap-s center-v">
        <LoaderCircle size={14} className="spin" />
        <span className="grow">
          {job.status === "queued" ? t("EPUB copy: waiting for its turn…") : job.message ? jobMessage(job.message, t, serverText) : t("Making the EPUB copy…")}
        </span>
        {job.total > 0 && (
          <span className="muted">
            {job.progress}/{job.total}
          </span>
        )}
        <StopJobButton jobId={job.id} stopping={job.stop_requested} onStopped={() => qc.invalidateQueries({ queryKey: ["epub-copy", pdfId] })} />
      </div>
      {share !== null && (
        <div className="progress-line">
          <div style={{ width: `${share * 100}%` }} />
        </div>
      )}
    </div>
  );
}

/** The result of the last job: a link to the new EPUB, or why there is none. */
function LastResult({ job }: { job: EpubCopyJob }) {
  if (job.status === "done" && job.result_id)
    return (
      <div className="epub-copy-result epub-copy-ok" data-testid="epub-copy-done">
        <div className="row gap-s">
          <CircleCheck size={16} className="epub-copy-ok-icon" aria-hidden />
          <span className="grow">{job.message ? jobMessage(job.message, t, serverText) : t("The EPUB copy is ready")}</span>
        </div>
        <div className="row gap-s wrap">
          <Link className="btn btn-small" to={`/read/${job.result_id}`}>
            <BookOpen size={14} /> {t("Read the EPUB")}
          </Link>
          <Link className="btn btn-small" to={`/comic/${job.result_id}`}>
            {t("Show")}
          </Link>
        </div>
      </div>
    );
  if (job.status === "failed" || job.status === "interrupted")
    return (
      <div className="alert alert-error epub-copy-result" data-testid="epub-copy-failed">
        {job.message ? serverText(job.message) : t("The EPUB copy could not be made")}
      </div>
    );
  if (job.status === "stopped") return <div className="muted small epub-copy-result">{t("The EPUB copy was stopped; nothing was added.")}</div>;
  return null;
}

/** The book page: the button, the running job, the last result. */
export function EpubCopyPanel({ pdfId }: { pdfId: number }) {
  const { data } = useEpubCopy(pdfId);
  const [open, setOpen] = useState(false);
  if (!data) return null;
  const { plan, active, last } = data;
  // a file type or a library where it can never work: nothing to offer
  if (!plan.ok && !plan.scan && !active && !last && !plan.book_id) return null;
  return (
    <section className="epub-copy" data-testid="epub-copy">
      <div className="row gap-s wrap center-v">
        <button className="btn" onClick={() => setOpen(true)} disabled={!plan.ok || !!active} data-testid="epub-copy-open"
                title={plan.ok ? t("Make a reflowing EPUB from the text of this PDF") : plan.reason ? serverText(plan.reason) : undefined}>
          <FileOutput size={16} /> {t("Make an EPUB copy")}
        </button>
        {!plan.ok && plan.reason && !active && <span className="muted small grow epub-copy-reason">{serverText(plan.reason)}</span>}
      </div>
      {active && <JobLine job={active} pdfId={pdfId} />}
      {!active && last && <LastResult job={last} />}
      {open && <EpubCopyDialog pdfId={pdfId} state={data} onClose={() => setOpen(false)} />}
    </section>
  );
}

/** A PDF's row in the book's files: an icon that opens the same dialog (a spinner while its copy is made). */
export function EpubCopyButton({ pdfId }: { pdfId: number }) {
  const [want, setWant] = useState(false);
  const { data } = useEpubCopy(pdfId, want);
  const [open, setOpen] = useState(false);
  const busy = !!data?.active;
  return (
    <>
      <button
        className="btn btn-small"
        onClick={() => {
          setWant(true);
          setOpen(true);
        }}
        title={t("Make an EPUB copy")}
        aria-label={t("Make an EPUB copy")}
        data-testid={`epub-copy-file-${pdfId}`}
      >
        {busy ? <LoaderCircle size={14} className="spin" /> : <FileOutput size={14} />}
      </button>
      {open && data && (data.plan.ok ? (
        <EpubCopyDialog pdfId={pdfId} state={data} onClose={() => setOpen(false)} />
      ) : (
        <Modal title={t("Make an EPUB copy")} onClose={() => setOpen(false)}>
          {data.active ? <JobLine job={data.active} pdfId={pdfId} /> : <p>{data.plan.reason ? serverText(data.plan.reason) : t("The EPUB copy could not be made")}</p>}
        </Modal>
      ))}
    </>
  );
}
