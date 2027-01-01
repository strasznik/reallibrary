import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BadgeCheck,
  BookOpen,
  Check,
  Download,
  Layers,
  Link2,
  MonitorPlay,
  Paperclip,
  Pencil,
  RefreshCw,
  ScanLine,
  ScanText,
  SignalHigh,
  SignalLow,
  SignalMedium,
  Star,
  Unlink,
  X,
} from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { api, type BookFile, type BookFiles as BookFilesInfo, type VersionFamily } from "../api";
import { basisText, formatGroups, OWNER_CHOICES, qualityChips, qualityName, tone } from "../bookVersions";
import { t } from "../i18n";
import { fileUrl } from "../fileAddress";
import { bytes, cx } from "../util";
import { EpubCopyButton } from "./EpubCopy";
import Modal from "./Modal";
import { useRun } from "./Toast";

// the readable book formats live in readerChoice.ts (ReadRoute's rule, checked by a script test)
import { READABLE_BOOK } from "../readerChoice";
export { BOOK_ARCHIVE, READABLE_BOOK } from "../readerChoice";
/** File types that only ever go with a book (backend: books.ATTACHMENT_EXTS). */
export const ATTACHMENT_ONLY = [".zip", ".rar", ".7z", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp3", ".m4a", ".m4b", ".flac", ".ogg", ".opus"];

const typeLabel = (f: Pick<BookFile, "file_ext">) => f.file_ext.replace(/^\./, "").toUpperCase();

/** 0.59: the icon of a quality label (scan, OCR, conversion, resolution, the user's own low / medium / high) */
function QualityIcon({ label }: { label: string | null | undefined }) {
  const size = 14;
  switch (label) {
    case "scan":
    case "scan_hd":
      return <ScanLine size={size} aria-hidden />;
    case "ocr":
      return <ScanText size={size} aria-hidden />;
    case "converted":
      return <RefreshCw size={size} aria-hidden />;
    case "4k":
    case "hd":
    case "sd":
      return <MonitorPlay size={size} aria-hidden />;
    case "high":
      return <SignalHigh size={size} aria-hidden />;
    case "medium":
      return <SignalMedium size={size} aria-hidden />;
    case "low":
      return <SignalLow size={size} aria-hidden />;
    case "digital":
    case "retail":
      return <BadgeCheck size={size} aria-hidden />;
    default:
      return <Layers size={size} aria-hidden />;
  }
}

/** 0.59: a quality version's badge: icon + name, coloured by how good it is; the measured basis as its tooltip */
export function QualityBadge({ file }: { file: BookFile }) {
  const q = file.quality;
  const basis = basisText(q?.basis, t);
  const measured = [q?.owner ? t("Set by you") : q?.measured ? t("Measured automatically") : t("Not measured yet"), basis].filter(Boolean).join(" · ");
  // the user's own label alone; else the automatic one and, next to it, the size label (High / Medium / Low)
  const chips = qualityChips(q);
  if (!chips.length)
    return (
      <span className="quality-badge quality-unknown" title={measured}>
        <QualityIcon label={null} />
        {qualityName(null, t)}
      </span>
    );
  return (
    <>
      {chips.map((c) => (
        <span key={c.by} className={cx("quality-badge", `quality-${tone(c.label)}`)} title={c.by === "size" ? t("By file size among the versions of this format") : measured}>
          <QualityIcon label={c.label} />
          {qualityName(c.label, t)}
          {c.by === "owner" && <Pencil size={10} aria-label={t("Set by you")} />}
        </span>
      ))}
    </>
  );
}

/**
 * A book in the Books library can be several files: other formats of the same book and attachments
 * (extras ZIP, maps PDF, audio). Lists show the book once; this panel shows all its files.
 */
export default function BookFiles({ comicId, fileExt, info, isAdmin, canAddFiles = true }: { comicId: number; fileExt: string; info: BookFilesInfo; isAdmin: boolean; canAddFiles?: boolean }) {
  const qc = useQueryClient();
  const run = useRun();
  const [dialog, setDialog] = useState<null | "files" | "books" | { label: BookFile }>(null);
  const refresh = () => qc.invalidateQueries();
  const act = async (fn: () => Promise<unknown>, msg: string) => {
    if (await run(fn, msg)) refresh();
  };

  const navigate = useNavigate();
  const isPart = info.role !== "book" && info.files.length > 1; // this file is a format or an attachment of a book
  const groups = formatGroups(info.files, info.versions); // 0.59: quality versions of one format together
  const attachments = info.files.filter((f) => f.role === "attachment");
  const loose = info.files.length === 1;
  if (loose && !info.suggested.length && !info.suggested_for && !isAdmin) return null;

  const row = (f: BookFile) => (
    <li key={f.id} className={cx("book-file", f.id === comicId && "book-file-current")}>
      <span className="fmt">{typeLabel(f)}</span>
      <span className="grow book-file-name">
        {f.id === comicId ? <span className="strong">{f.label || f.file_name}</span> : <Link to={`/comic/${f.id}`}>{f.label || f.file_name}</Link>}
        <span className="muted small">
          {" "}
          {[f.label ? f.file_name : "", bytes(f.file_size), f.role === "book" && info.files.length > 1 ? t("main file") : ""].filter(Boolean).join(" · ")}
        </span>
      </span>
      <span className="row gap-s wrap book-file-actions">
        {f.role !== "attachment" && READABLE_BOOK.includes(f.file_ext) && (
          <Link className="btn btn-small" to={`/read/${f.id}?version=1`} title={t("Read this format")}>
            <BookOpen size={14} />
          </Link>
        )}
        <a className="btn btn-small" href={fileUrl(f)} download title={bytes(f.file_size)}>
          <Download size={14} /> {t("Download {type}", { type: typeLabel(f) })}
        </a>
        {isAdmin && canAddFiles && f.role !== "attachment" && f.file_ext === ".pdf" && <EpubCopyButton pdfId={f.id} />}
        {isAdmin && f.role === "attachment" && (
          <button className="btn btn-small" onClick={() => setDialog({ label: f })} title={t("Name this attachment")}>
            <Pencil size={14} />
          </button>
        )}
        {isAdmin && f.role === "format" && (
          <button
            className="btn btn-small"
            onClick={() => act(() => api.post(`/comics/${f.id}/book/main`), t("Main file changed"))}
            title={t("Show the book with this file in the lists")}
          >
            <Star size={14} />
          </button>
        )}
        {isAdmin && f.role !== "book" && (
          <button
            className="btn btn-small"
            onClick={() => act(() => api.del(`/comics/${f.id}/book`), t("The file stands on its own now"))}
            title={t("Detach from this book")}
          >
            <Unlink size={14} />
          </button>
        )}
      </span>
    </li>
  );

  return (
    <>
      {isPart && (
        <div className="alert alert-info book-files-note">
          {info.role === "format" ? t("Another format of") : t("An attachment of")}{" "}
          <Link to={`/comic/${info.book_id}`} className="strong">
            {info.book_title}
          </Link>
        </div>
      )}
      {info.suggested_for && (
        <div className="alert alert-info book-files-note row gap-s wrap">
          <span className="grow">
            {t("Looks like an attachment of")}{" "}
            <Link to={`/comic/${info.suggested_for.id}`} className="strong">
              {info.suggested_for.title}
            </Link>
          </span>
          {isAdmin && (
            <>
              <button className="btn btn-small btn-primary" onClick={() => act(() => api.post(`/comics/${comicId}/book/suggestion`, { accept: true }), t("Attached to the book"))}>
                <Check size={14} /> {t("Attach")}
              </button>
              <button className="btn btn-small" onClick={() => act(() => api.post(`/comics/${comicId}/book/suggestion`, { accept: false }), t("Suggestion dismissed"))}>
                <X size={14} /> {t("No")}
              </button>
            </>
          )}
        </div>
      )}
      <section className="panel book-files">
        <div className="row gap-s wrap">
          <div className="panel-title grow book-files-title" style={{ margin: 0 }}>
            {loose ? t("Files of this book") : t("Files of this book ({n})", { n: info.files.length })}
          </div>
          {isAdmin && !isPart && info.role !== "attachment" && (
            <button className="btn btn-small" onClick={() => setDialog("files")} title={t("Add another format or an attachment of this book")}>
              <Paperclip size={14} /> {t("Add a file")}
            </button>
          )}
          {isAdmin && loose && (
            <button className="btn btn-small" onClick={() => setDialog("books")} title={t("Make this file a format or an attachment of another book")}>
              <Link2 size={14} /> {t("Attach to a book")}
            </button>
          )}
        </div>
        {!loose && (
          <>
            <div className="muted small book-files-head">{t("Formats")}</div>
            <ul className="book-file-list">{groups.filter((g) => !g.info).flatMap((g) => g.files.map(row))}</ul>
            {groups
              .filter((g) => g.info)
              .map((g) => (
                <VersionGroup
                  key={g.family}
                  files={g.files}
                  info={g.info!}
                  comicId={comicId}
                  isAdmin={isAdmin}
                  canAddFiles={canAddFiles}
                  onRead={async (f) => {
                    await run(() => api.post(`/comics/${f.id}/version/choose`));
                    refresh();
                    navigate(`/read/${f.id}?version=1`);
                  }}
                  act={act}
                />
              ))}
            {attachments.length > 0 && (
              <>
                <div className="muted small book-files-head">{t("Attachments")}</div>
                <ul className="book-file-list">{attachments.map(row)}</ul>
              </>
            )}
          </>
        )}
        {loose && !info.suggested.length && <div className="muted small">{t("One file. Other formats and attachments of this book can be added here.")}</div>}
        {info.suggested.length > 0 && (
          <>
            <div className="muted small book-files-head">{t("Suggested attachments")}</div>
            <ul className="book-file-list">
              {info.suggested.map((f) => (
                <li key={f.id} className="book-file">
                  <span className="fmt">{typeLabel(f)}</span>
                  <span className="grow book-file-name">
                    <Link to={`/comic/${f.id}`}>{f.file_name}</Link> <span className="muted small">{bytes(f.file_size)}</span>
                  </span>
                  {isAdmin && (
                    <span className="row gap-s wrap book-file-actions">
                      <button className="btn btn-small btn-primary" onClick={() => act(() => api.post(`/comics/${f.id}/book/suggestion`, { accept: true }), t("Attached to the book"))}>
                        <Check size={14} /> {t("Attach")}
                      </button>
                      <button className="btn btn-small" onClick={() => act(() => api.post(`/comics/${f.id}/book/suggestion`, { accept: false }), t("Suggestion dismissed"))}>
                        <X size={14} />
                      </button>
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </>
        )}
      </section>
      {(dialog === "files" || dialog === "books") && (
        <AttachDialog comicId={comicId} fileExt={fileExt} bookId={info.book_id} want={dialog} onClose={() => setDialog(null)} onDone={refresh} />
      )}
      {dialog && typeof dialog === "object" && <LabelDialog file={dialog.label} onClose={() => setDialog(null)} onDone={refresh} />}
    </>
  );
}

/** 0.59: one format with two or more quality versions: badge, size, default / your choice, read, set as default, the
 *  user's own label. */
function VersionGroup({
  files,
  info,
  comicId,
  isAdmin,
  canAddFiles,
  onRead,
  act,
}: {
  files: BookFile[];
  info: VersionFamily;
  comicId: number;
  isAdmin: boolean;
  canAddFiles: boolean;
  onRead: (f: BookFile) => void;
  act: (fn: () => Promise<unknown>, msg: string) => Promise<void>;
}) {
  const type = files.map(typeLabel).filter((v, i, a) => a.indexOf(v) === i).join(" / ");
  return (
    <div className="book-versions">
      <div className="muted small book-files-head row gap-s wrap">
        <Layers size={14} aria-hidden />
        <span className="grow">{t("{type}: {n} quality versions (at most {max})", { type, n: files.length, max: info.max })}</span>
        {isAdmin && (
          <button className="btn btn-small btn-ghost" onClick={() => act(() => api.post(`/comics/${files[0].id}/version/measure`), t("Measuring the versions…"))}>
            <RefreshCw size={14} /> {t("Measure again")}
          </button>
        )}
      </div>
      <ul className="book-file-list">
        {files.map((f) => {
          const isDefault = f.id === info.default_id;
          const chosen = f.id === info.chosen_id;
          return (
            <li key={f.id} className={cx("book-file book-version", f.id === comicId && "book-file-current")}>
              <QualityBadge file={f} />
              <span className="grow book-file-name">
                {f.id === comicId ? <span className="strong">{f.file_name}</span> : <Link to={`/comic/${f.id}`}>{f.file_name}</Link>}
                <span className="muted small">
                  {" "}
                  {[bytes(f.file_size), typeLabel(f)].join(" · ")}
                </span>
                <span className="row gap-s wrap book-version-marks">
                  {isDefault && (
                    <span className="fmt fmt-read" title={info.auto_default ? t("The best quality: nobody picked a default") : t("Picked as the default")}>
                      <Star size={11} /> {info.auto_default ? t("Default (best)") : t("Default")}
                    </span>
                  )}
                  {chosen && <span className="fmt">{t("Your choice")}</span>}
                </span>
              </span>
              <span className="row gap-s wrap book-file-actions">
                {READABLE_BOOK.includes(f.file_ext) && (
                  <button className="btn btn-small" onClick={() => onRead(f)} title={t("Read this version")}>
                    <BookOpen size={14} /> {t("Read this version")}
                  </button>
                )}
                <a className="btn btn-small" href={fileUrl(f)} download title={t("Download {type}", { type: typeLabel(f) })}>
                  <Download size={14} />
                </a>
                {isAdmin && canAddFiles && f.file_ext === ".pdf" && <EpubCopyButton pdfId={f.id} />}
                {isAdmin && !(isDefault && !info.auto_default) && (
                  <button className="btn btn-small" onClick={() => act(() => api.post(`/comics/${f.id}/version/default`, { on: true }), t("Default version set"))}>
                    <Star size={14} /> {t("Set as default")}
                  </button>
                )}
                {isAdmin && isDefault && !info.auto_default && (
                  <button className="btn btn-small btn-ghost" onClick={() => act(() => api.post(`/comics/${f.id}/version/default`, { on: false }), t("The best version is the default again"))}>
                    {t("Automatic default")}
                  </button>
                )}
                {isAdmin && f.role !== "book" && (
                  <button className="btn btn-small" onClick={() => act(() => api.del(`/comics/${f.id}/book`), t("The file stands on its own now"))} title={t("Detach from this book")}>
                    <Unlink size={14} />
                  </button>
                )}
                {isAdmin && (
                  <select
                    className="quality-select"
                    aria-label={t("Quality of this version")}
                    value={f.quality?.owner ?? ""}
                    onChange={(e) => act(() => api.put(`/comics/${f.id}/version/quality`, { label: e.target.value || null }), t("Saved"))}
                  >
                    <option value="">{t("Automatic: {name}", { name: qualityName(f.quality?.auto ?? f.quality?.size, t) })}</option>
                    {OWNER_CHOICES.map((l) => (
                      <option key={l} value={l}>
                        {qualityName(l, t)}
                      </option>
                    ))}
                  </select>
                )}
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

interface Candidate extends BookFile {
  title: string | null;
  folder: string;
}

/** want=files: pick a loose file to join this book; want=books: pick the book this file joins. */
function AttachDialog({
  comicId,
  fileExt,
  bookId,
  want,
  onClose,
  onDone,
}: {
  comicId: number;
  /** this file's type: it is the one that joins when want=books */
  fileExt: string;
  bookId: number;
  want: "files" | "books";
  onClose: () => void;
  onDone: () => void;
}) {
  const run = useRun();
  const [q, setQ] = useState("");
  const [picked, setPicked] = useState<Candidate | null>(null);
  const [role, setRole] = useState<"format" | "attachment">("format");
  const [label, setLabel] = useState("");
  const [busy, setBusy] = useState(false);
  const { data: candidates } = useQuery({
    queryKey: ["book-candidates", comicId, want, q],
    queryFn: () => api.get<Candidate[]>(`/comics/${comicId}/book/candidates?want=${want}&q=${encodeURIComponent(q)}`),
  });
  // the file that joins: the picked one (want=files) or this one (want=books); ZIP, MP3, ... can only be an attachment
  const joiningExt = want === "files" ? picked?.file_ext : fileExt;
  const onlyAttachment = joiningExt ? ATTACHMENT_ONLY.includes(joiningExt) : false;
  const effectiveRole = onlyAttachment ? "attachment" : role;
  const save = async () => {
    if (!picked) return;
    setBusy(true);
    const body = { role: effectiveRole, label: effectiveRole === "attachment" ? label : null };
    const ok = await run(
      () => (want === "files" ? api.post(`/comics/${picked.id}/book`, { ...body, book_id: bookId }) : api.post(`/comics/${comicId}/book`, { ...body, book_id: picked.id })),
      effectiveRole === "format" ? t("Added as another format") : t("Attached to the book"),
    );
    setBusy(false);
    if (ok) {
      onDone();
      onClose();
    }
  };
  return (
    <Modal
      title={want === "files" ? t("Add a file to this book") : t("Attach to a book")}
      onClose={onClose}
      wide
      footer={
        <>
          <button className="btn" onClick={onClose} disabled={busy}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" onClick={save} disabled={!picked || busy}>
            {t("Save")}
          </button>
        </>
      }
    >
      <input type="search" className="grow" placeholder={want === "files" ? t("Search files in this library…") : t("Search books in this library…")} value={q} onChange={(e) => setQ(e.target.value)} autoFocus />
      <ul className="book-file-list book-candidates">
        {(candidates ?? []).map((f) => (
          <li key={f.id}>
            <label className="book-file">
              <input type="radio" name="book-candidate" checked={picked?.id === f.id} onChange={() => setPicked(f)} />
              <span className="fmt">{typeLabel(f)}</span>
              <span className="grow book-file-name">
                {f.title || f.file_name}
                <span className="muted small"> · {[f.folder, f.file_name, bytes(f.file_size)].filter(Boolean).join(" · ")}</span>
              </span>
            </label>
          </li>
        ))}
        {candidates && candidates.length === 0 && <li className="muted small">{t("Nothing found")}</li>}
      </ul>
      <div className="row gap wrap">
        <label className="row gap-s">
          <input type="radio" name="book-role" checked={effectiveRole === "format"} disabled={onlyAttachment} onChange={() => setRole("format")} />
          {t("Another format of the same book")}
        </label>
        <label className="row gap-s">
          <input type="radio" name="book-role" checked={effectiveRole === "attachment"} onChange={() => setRole("attachment")} />
          {t("Attachment")}
        </label>
      </div>
      {effectiveRole === "attachment" && (
        <label className="field">
          <span>{t("Attachment name (optional)")}</span>
          <input value={label} maxLength={120} placeholder={t("e.g. Maps, Audiobook, Extras")} onChange={(e) => setLabel(e.target.value)} />
        </label>
      )}
    </Modal>
  );
}

function LabelDialog({ file, onClose, onDone }: { file: BookFile; onClose: () => void; onDone: () => void }) {
  const run = useRun();
  const [label, setLabel] = useState(file.label ?? "");
  const save = async () => {
    if (await run(() => api.put(`/comics/${file.id}/book/label`, { label }), t("Saved"))) {
      onDone();
      onClose();
    }
  };
  return (
    <Modal
      title={t("Name this attachment")}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" onClick={save}>
            {t("Save")}
          </button>
        </>
      }
    >
      <div className="muted small">{file.file_name}</div>
      <label className="field">
        <span>{t("Attachment name (optional)")}</span>
        <input value={label} maxLength={120} placeholder={t("e.g. Maps, Audiobook, Extras")} onChange={(e) => setLabel(e.target.value)} autoFocus />
      </label>
    </Modal>
  );
}
