import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleCheck, CircleAlert, Upload } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, tooBigToUpload, uploadFile, type AuthStatus, type Format, type SeriesDetail } from "../api";
import { t } from "../i18n";
import { defaultDropAs, dropUrl, type DropAs, type DropGuess } from "../seriesDrop";
import { bytes, cx, formatLabel } from "../util";
import { ATTACHMENT_ONLY, BOOK_ARCHIVE } from "./BookFiles";
import { familyOf, MAX_FORMATS } from "../bookVersions";
import Modal from "./Modal";
import { useToast } from "./Toast";

/** 0.29: files dropped onto a series page (comics, variant covers; 0.48: as Issue / TPB / Omnibus / Special) or onto a
 * book (another format, attachment). */

export const SPECIAL_TYPES = [".cbz", ".cbr", ".cb7", ".pdf"];
export const VARIANT_TYPES = [".jpg", ".jpeg", ".png", ".webp", ".avif"];
/** e-book files that can be another format of a book (backend: books.BOOK_EXTS) */
export const EBOOK_TYPES = [".epub", ".kepub", ".pdf", ".mobi", ".azw", ".azw3", ".prc", ".pdb", ".fb2", ".fb2.zip", ".djvu", ".djv", ".txt", ".rtf", ".docx", ".odt", ".html", ".htm"];
/** 0.51: what can be another format of a book: an e-book or a comic archive (CBZ, CBR, CB7, CBT) */
export const BOOK_FORMAT_TYPES = [...EBOOK_TYPES, ...BOOK_ARCHIVE];
const ATTACHABLE = [...ATTACHMENT_ONLY, ".pdf"];

export function extOf(name: string): string {
  const lower = name.toLowerCase();
  if (lower.endsWith(".fb2.zip")) return ".fb2.zip";
  const i = lower.lastIndexOf(".");
  return i > 0 ? lower.slice(i) : "";
}

const stemOf = (name: string) => name.slice(0, name.length - extOf(name).length);

/** Files of a drop, folders opened (one level after another); hidden files ("._x", ".DS_Store") left out. */
async function droppedFiles(dt: DataTransfer): Promise<File[]> {
  const entries = Array.from(dt.items ?? [])
    .map((i) => (typeof i.webkitGetAsEntry === "function" ? i.webkitGetAsEntry() : null))
    .filter((e): e is FileSystemEntry => !!e);
  if (!entries.length) return Array.from(dt.files ?? []).filter((f) => !f.name.startsWith("."));
  const out: File[] = [];
  const walk = async (entry: FileSystemEntry): Promise<void> => {
    if (entry.name.startsWith(".")) return;
    if (entry.isFile) {
      out.push(await new Promise<File>((ok, fail) => (entry as FileSystemFileEntry).file(ok, fail)));
    } else if (entry.isDirectory) {
      const reader = (entry as FileSystemDirectoryEntry).createReader();
      for (;;) {
        const batch = await new Promise<FileSystemEntry[]>((ok, fail) => reader.readEntries(ok, fail));
        if (!batch.length) break;
        for (const child of batch) await walk(child);
      }
    }
  };
  for (const e of entries) await walk(e);
  return out;
}

/**
 * The whole page takes dropped files (desktop): while files are dragged over it an overlay says what a drop
 * does. `onFiles` gets the files (folders opened). Off when `enabled` is false (readers, other libraries).
 */
export function PageDrop({ enabled, hint, onFiles }: { enabled: boolean; hint: string; onFiles: (files: File[]) => void }) {
  const [over, setOver] = useState(false);
  const depth = useRef(0);
  const cb = useRef(onFiles);
  cb.current = onFiles;
  useEffect(() => {
    if (!enabled) return;
    const hasFiles = (e: DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes("Files");
    const enter = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      depth.current += 1;
      setOver(true);
    };
    const leave = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      depth.current = Math.max(0, depth.current - 1);
      if (!depth.current) setOver(false);
    };
    const overFn = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    };
    const drop = async (e: DragEvent) => {
      if (!hasFiles(e) || !e.dataTransfer) return;
      e.preventDefault();
      depth.current = 0;
      setOver(false);
      const files = await droppedFiles(e.dataTransfer);
      if (files.length) cb.current(files);
    };
    window.addEventListener("dragenter", enter);
    window.addEventListener("dragleave", leave);
    window.addEventListener("dragover", overFn);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragenter", enter);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("dragover", overFn);
      window.removeEventListener("drop", drop);
    };
  }, [enabled]);
  if (!enabled || !over) return null;
  return (
    <div className="drop-overlay" aria-live="polite">
      <div className="drop-overlay-box">
        <Upload size={36} />
        <strong>{hint}</strong>
      </div>
    </div>
  );
}

/** A button that opens the file picker (phones and tablets, where nothing can be dragged). */
export function PickFiles({ label, accept, onFiles }: { label: string; accept: string; onFiles: (files: File[]) => void }) {
  const ref = useRef<HTMLInputElement>(null);
  return (
    <>
      <button type="button" className="btn" onClick={() => ref.current?.click()}>
        <Upload size={16} /> {label}
      </button>
      <input
        ref={ref}
        type="file"
        multiple
        hidden
        accept={accept}
        data-testid="pick-files"
        onChange={(e) => {
          const files = Array.from(e.target.files ?? []);
          e.target.value = "";
          if (files.length) onFiles(files);
        }}
      />
    </>
  );
}

type RowState = { progress: number; done?: boolean; error?: string };

function useUploads() {
  const { data: auth } = useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status"), staleTime: 60_000 });
  const [state, setState] = useState<Record<number, RowState>>({});
  const [busy, setBusy] = useState(false);
  const set = (i: number, s: RowState) => setState((prev) => ({ ...prev, [i]: s }));
  /** uploads one after another (a disk writes one file at a time); returns how many failed */
  const run = async (jobs: { index: number; file: File; url: string }[]) => {
    setBusy(true);
    let failed = 0;
    for (const j of jobs) {
      const tooBig = tooBigToUpload(j.file, auth?.max_upload_gb);
      if (tooBig) {
        set(j.index, { progress: 0, error: t("Larger than the upload limit ({size}, Admin → Files and disks)", { size: tooBig }) });
        failed += 1;
        continue;
      }
      set(j.index, { progress: 0 });
      try {
        await uploadFile(`${j.url}&mtime=${j.file.lastModified / 1000}`, j.file, (p) => set(j.index, { progress: p }));
        set(j.index, { progress: 1, done: true });
      } catch (err) {
        set(j.index, { progress: 0, error: err instanceof ApiError ? err.message : t("Upload failed") });
        failed += 1;
      }
    }
    setBusy(false);
    return failed;
  };
  return { state, busy, run };
}

function RowStatus({ s }: { s?: RowState }) {
  if (!s) return null;
  if (s.error) return <span className="drop-row-status error small"><CircleAlert size={14} /> {s.error}</span>;
  if (s.done) return <span className="drop-row-status ok small"><CircleCheck size={14} /> {t("Added")}</span>;
  return <progress className="drop-row-progress" value={s.progress} max={1} />;
}

type SeriesKind = "comic" | "variant" | "skip";

const comicLabel = (c: { number: string | null; title: string | null; file_name: string }) =>
  c.number ? `#${c.number}${c.title ? ` – ${c.title}` : ""}` : c.title || c.file_name;

/** "Ztest #5 variant.jpg", "X 005 (Virgin Variant).jpg": the issue a variant cover names, if the series has it. */
export function hintedIssue(name: string, comics: { id: number; number: string | null }[]): number {
  const stem = stemOf(name);
  const found = stem.match(/#\s*(\d+(?:\.\d+)?)/) ?? stem.match(/(?:^|[\s_-])0*(\d{1,4})(?=[\s_).-]|$)/);
  if (!found) return 0;
  const n = parseFloat(found[1]);
  return comics.find((c) => c.number != null && parseFloat(c.number) === n)?.id ?? 0;
}

/** "Venom (2022) · #512": the series the files join, with its id (several series may share a name). */
export function seriesTag(s: { id: number; name: string; year: number | null }): string {
  return `${s.name}${s.year ? ` (${s.year})` : ""} · #${s.id}`;
}

/**
 * Dropped onto a series. 0.48: comic archives join THIS series as the user chooses for all of them
 * (Issue / TPB / Omnibus / Manga volume / Special, defaults from the names), each with its number and year
 * (prefilled from its name, editable); images are variant covers (optionally of one issue). Then uploaded.
 */
export function SeriesDropDialog({ series, files, onClose }: { series: SeriesDetail; files: File[]; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const issues = [...series.comics, ...(series.specials ?? [])];
  const isArchive = (f: File) => SPECIAL_TYPES.includes(extOf(f.name));
  const allowedKinds = (f: File): SeriesKind[] => {
    const ext = extOf(f.name);
    return [...(SPECIAL_TYPES.includes(ext) ? (["comic"] as const) : []), ...(VARIANT_TYPES.includes(ext) ? (["variant"] as const) : [])];
  };
  const [rows, setRows] = useState(() =>
    files.map((file) => {
      const kinds = allowedKinds(file);
      return {
        file,
        kind: (kinds[0] ?? "skip") as SeriesKind,
        comicId: VARIANT_TYPES.includes(extOf(file.name)) ? hintedIssue(file.name, issues) : 0,
        number: "",
        year: "",
      };
    }),
  );
  const archiveNames = files.filter(isArchive).map((f) => f.name);
  const guess = useQuery({
    queryKey: ["upload-guess", series.id, archiveNames],
    queryFn: () => api.post<{ choices: string[]; guesses: DropGuess[] }>(`/series/${series.id}/upload-guess`, { names: archiveNames }),
    enabled: archiveNames.length > 0,
    staleTime: Infinity,
  });
  const choices = guess.data?.choices ?? [];
  const [as, setAs] = useState<DropAs | null>(null);
  // the defaults arrive once: the choice for all files and each file's number and year (never over the user's typing)
  useEffect(() => {
    if (!guess.data) return;
    const byName = new Map(guess.data.guesses.map((g) => [g.name, g]));
    setAs((cur) => cur ?? defaultDropAs(guess.data.guesses, guess.data.choices));
    setRows((rs) =>
      rs.map((r) => {
        const g = isArchive(r.file) ? byName.get(r.file.name) : undefined;
        return g ? { ...r, number: r.number || g.number || "", year: r.year || (g.year ? String(g.year) : "") } : r;
      }),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [guess.data]);
  const { state, busy, run } = useUploads();
  const [finished, setFinished] = useState(false);
  const update = (i: number, change: Partial<(typeof rows)[number]>) => setRows((r) => r.map((x, j) => (j === i ? { ...x, ...change } : x)));
  const setAll = (kind: SeriesKind) => setRows((r) => r.map((x) => (kind === "skip" || allowedKinds(x.file).includes(kind) ? { ...x, kind } : x)));
  const chosen = rows.filter((r) => r.kind !== "skip").length;
  const comicsChosen = rows.some((r) => r.kind === "comic");
  const waiting = comicsChosen && (guess.isLoading || !as);
  const asLabel = (k: DropAs) => (k === "special" ? t("Special") : formatLabel(k as Format, series.library_kind));

  const start = async () => {
    const jobs = rows
      .map((r, index) => ({ r, index }))
      .filter(({ r }) => r.kind !== "skip")
      .map(({ r, index }) => ({
        index,
        file: r.file,
        url:
          r.kind === "comic"
            ? dropUrl(series.id, r.file.name, as ?? "special", r.number, r.year)
            : `/api/series/${series.id}/upload?name=${encodeURIComponent(r.file.name)}&kind=variant${r.comicId ? `&comic_id=${r.comicId}` : ""}`,
      }));
    const failed = await run(jobs);
    setFinished(true);
    await qc.invalidateQueries();
    if (!failed) {
      toast(t("Added {n} files to the series", { n: jobs.length }), "success");
      onClose();
    }
  };

  return (
    <Modal
      title={t("Add to the series “{name}”", { name: series.name })}
      onClose={busy ? () => undefined : onClose}
      wide
      footer={
        <>
          <button className="btn" onClick={onClose} disabled={busy}>
            {finished ? t("Close") : t("Cancel")}
          </button>
          {!finished && (
            <button className="btn btn-primary" onClick={start} disabled={busy || !chosen || waiting}>
              {t("Add {n} files", { n: chosen })}
            </button>
          )}
        </>
      }
    >
      {archiveNames.length > 0 && (
        <div className="drop-as mb" data-testid="drop-as">
          <div className="small strong drop-as-title">{t("Add to the series “{name}” as:", { name: seriesTag(series) })}</div>
          {guess.isError ? (
            <p className="warn-text small">{guess.error instanceof ApiError ? guess.error.message : t("Could not read the file names")}</p>
          ) : !as ? (
            <p className="muted small">{t("Reading the file names…")}</p>
          ) : (
            <div className="segmented" role="radiogroup" aria-label={t("Add as")}>
              {[...choices, "special"].map((k) => (
                <button
                  key={k}
                  type="button"
                  role="radio"
                  aria-checked={as === k}
                  className={cx(as === k && "active")}
                  disabled={busy || finished}
                  onClick={() => setAs(k)}
                >
                  {asLabel(k)}
                </button>
              ))}
            </div>
          )}
          <p className="muted small drop-as-note">
            {as === "special"
              ? t("Specials (annuals, one-shots, #0) are listed apart from the numbered issues.")
              : t("They join the numbering of this series. Format, number and year are kept as you set them: rescans, ComicVine and the AI do not change them.")}
          </p>
        </div>
      )}
      <p className="muted small">
        {t("Comic archives always join this series. Variant covers are images kept in the series' “Variant covers” folder. Nothing is overwritten: a taken name gets “(2)”.")}
      </p>
      {rows.length > 1 && (
        <div className="row gap-s wrap center-v mb">
          <span className="small">{t("All files:")}</span>
          <button type="button" className="btn btn-small" onClick={() => setAll("comic")} disabled={busy}>{t("Comic")}</button>
          <button type="button" className="btn btn-small" onClick={() => setAll("variant")} disabled={busy}>{t("Variant cover")}</button>
          <button type="button" className="btn btn-small btn-ghost" onClick={() => setAll("skip")} disabled={busy}>{t("Skip")}</button>
        </div>
      )}
      <ul className="drop-rows">
        {rows.map((r, i) => {
          const kinds = allowedKinds(r.file);
          return (
            <li key={i} className="drop-row" data-testid="drop-row">
              <div className="drop-row-name">
                <span className="strong">{r.file.name}</span> <span className="muted small">{bytes(r.file.size)}</span>
                {!kinds.length && <div className="muted small">{t("Not a comic archive (CBZ, CBR, CB7, PDF) or an image (JPEG, PNG, WebP, AVIF): skipped")}</div>}
              </div>
              <div className="row gap-s wrap center-v">
                <div className="segmented small" role="radiogroup" aria-label={t("Add as")}>
                  {(["comic", "variant", "skip"] as const).map((k) => (
                    <button
                      key={k}
                      type="button"
                      role="radio"
                      aria-checked={r.kind === k}
                      className={cx(r.kind === k && "active")}
                      disabled={busy || finished || (k !== "skip" && !kinds.includes(k))}
                      onClick={() => update(i, { kind: k })}
                    >
                      {k === "comic" ? (as ? asLabel(as) : t("Comic")) : k === "variant" ? t("Variant cover") : t("Skip")}
                    </button>
                  ))}
                </div>
                {r.kind === "comic" && (
                  <>
                    <label className="drop-num small">
                      <span>{t("Number")}</span>
                      <input
                        value={r.number}
                        inputMode="decimal"
                        maxLength={20}
                        aria-label={t("Number of {name}", { name: r.file.name })}
                        disabled={busy || finished}
                        onChange={(e) => update(i, { number: e.target.value })}
                      />
                    </label>
                    <label className="drop-num small">
                      <span>{t("Year")}</span>
                      <input
                        value={r.year}
                        inputMode="numeric"
                        maxLength={4}
                        aria-label={t("Year of {name}", { name: r.file.name })}
                        disabled={busy || finished}
                        onChange={(e) => update(i, { year: e.target.value })}
                      />
                    </label>
                  </>
                )}
                {r.kind === "variant" && (
                  <select
                    aria-label={t("Variant cover of")}
                    value={r.comicId}
                    disabled={busy || finished}
                    onChange={(e) => update(i, { comicId: Number(e.target.value) })}
                  >
                    <option value={0}>{t("The whole series")}</option>
                    {issues.map((c) => (
                      <option key={c.id} value={c.id}>
                        {comicLabel(c)}
                      </option>
                    ))}
                  </select>
                )}
                <RowStatus s={state[i]} />
              </div>
            </li>
          );
        })}
      </ul>
    </Modal>
  );
}

type BookRole = "attachment" | "format" | "version" | "skip";

/** Dropped onto a book: each file is an Attachment or Another format of this book (max. 4 formats), or 0.59 another
 *  quality version of a format the book has (max. 3 per format). */
export function BookDropDialog({
  books,
  bookId,
  files,
  onClose,
}: {
  /** the books the files may go to (a book page: one; a series of books: each of them) */
  books: { id: number; title: string; file_name: string; formats: string[] }[];
  bookId: number;
  files: File[];
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [target, setTarget] = useState(bookId);
  const book = books.find((b) => b.id === target) ?? books[0];
  // 0.59: the book's format families ("EPUB" and "KEPUB" are one): a file of one of them is another quality version
  const families = (book?.formats ?? []).map((f) => familyOf(`.${f.toLowerCase()}`));
  const allowed = (f: File): BookRole[] => {
    const ext = extOf(f.name);
    const isBookType = BOOK_FORMAT_TYPES.includes(ext);
    const same = families.includes(familyOf(ext));
    return [
      ...(ATTACHABLE.includes(ext) ? (["attachment"] as const) : []),
      ...(isBookType && !same ? (["format"] as const) : []),
      ...(isBookType && same ? (["version"] as const) : []),
    ];
  };
  const guess = (f: File): BookRole => {
    const kinds = allowed(f);
    if (!kinds.length) return "skip";
    if (kinds.length === 1) return kinds[0];
    if (kinds.includes("version") && !ATTACHMENT_ONLY.includes(extOf(f.name)) && extOf(f.name) !== ".pdf") return "version";
    // a PDF: another format when it carries the book's name, else an attachment ("maps.pdf")
    const named = stemOf(f.name).toLowerCase().startsWith(stemOf(book?.file_name ?? "").toLowerCase());
    return named ? (kinds.includes("version") ? "version" : "format") : "attachment";
  };
  const [rows, setRows] = useState(() => files.map((file) => ({ file, role: guess(file), label: "" })));
  const { state, busy, run } = useUploads();
  const [finished, setFinished] = useState(false);
  const update = (i: number, change: Partial<(typeof rows)[number]>) => setRows((r) => r.map((x, j) => (j === i ? { ...x, ...change } : x)));
  const setAll = (role: BookRole) => setRows((r) => r.map((x) => (role === "skip" || allowed(x.file).includes(role) ? { ...x, role } : x)));
  const chosen = rows.filter((r) => r.role !== "skip").length;
  const newFormats = rows.filter((r) => r.role === "format").length;
  const tooMany = new Set(families).size + newFormats > MAX_FORMATS;
  // 0.59: versions per format family: what the book has plus what is added here
  const perFamily = new Map<string, number>();
  for (const f of families) perFamily.set(f, (perFamily.get(f) ?? 0) + 1);
  for (const r of rows) if (r.role === "version") perFamily.set(familyOf(extOf(r.file.name)), (perFamily.get(familyOf(extOf(r.file.name))) ?? 0) + 1);
  const tooManyVersions = [...perFamily.values()].some((n) => n > 3);

  const start = async () => {
    const jobs = rows
      .map((r, index) => ({ r, index }))
      .filter(({ r }) => r.role !== "skip")
      .map(({ r, index }) => ({
        index,
        file: r.file,
        url: `/api/comics/${target}/book/upload?name=${encodeURIComponent(r.file.name)}&role=${r.role}${r.role === "attachment" && r.label.trim() ? `&label=${encodeURIComponent(r.label.trim())}` : ""}`,
      }));
    const failed = await run(jobs);
    setFinished(true);
    await qc.invalidateQueries();
    if (!failed) {
      toast(t("Added {n} files to the book", { n: jobs.length }), "success");
      onClose();
    }
  };

  return (
    <Modal
      title={t("Add to the book “{name}”", { name: book?.title ?? "" })}
      onClose={busy ? () => undefined : onClose}
      wide
      footer={
        <>
          <button className="btn" onClick={onClose} disabled={busy}>
            {finished ? t("Close") : t("Cancel")}
          </button>
          {!finished && (
            <button className="btn btn-primary" onClick={start} disabled={busy || !chosen}>
              {t("Add {n} files", { n: chosen })}
            </button>
          )}
        </>
      }
    >
      {books.length > 1 && (
        <label className="field">
          <span>{t("Book")}</span>
          <select value={target} onChange={(e) => setTarget(Number(e.target.value))} disabled={busy || finished}>
            {books.map((b) => (
              <option key={b.id} value={b.id}>
                {b.title}
              </option>
            ))}
          </select>
        </label>
      )}
      <p className="muted small">
        {t("An attachment (extras ZIP, maps PDF, audio, images) goes with the book; another format (EPUB, MOBI, AZW3, PDF...) is the same book in another file type, named like the book. One book keeps at most 4 formats. Nothing is overwritten.")}
      </p>
      <p className="muted small">{t("Another quality version is the same book in a format it already has (a retail and a scanned EPUB, a digital and a scanned PDF); it keeps its own name, at most 3 per format.")}</p>
      {book && <p className="small">{t("Formats now: {list}", { list: book.formats.join(", ") || "–" })}</p>}
      <div className="row gap-s wrap center-v mb">
        <span className="small">{t("All files:")}</span>
        <button type="button" className="btn btn-small" onClick={() => setAll("attachment")} disabled={busy}>{t("Attachment")}</button>
        <button type="button" className="btn btn-small" onClick={() => setAll("format")} disabled={busy}>{t("Another format")}</button>
        <button type="button" className="btn btn-small" onClick={() => setAll("version")} disabled={busy}>{t("Another quality version")}</button>
        <button type="button" className="btn btn-small btn-ghost" onClick={() => setAll("skip")} disabled={busy}>{t("Skip")}</button>
      </div>
      {tooMany && !finished && <p className="warn-text small">{t("A book keeps at most 4 formats: the server refuses the extra ones.")}</p>}
      {tooManyVersions && !finished && <p className="warn-text small">{t("A format keeps at most 3 quality versions: the server refuses the extra ones.")}</p>}
      <ul className="drop-rows">
        {rows.map((r, i) => {
          const kinds = allowed(r.file);
          return (
            <li key={i} className="drop-row">
              <div className="drop-row-name">
                <span className="strong">{r.file.name}</span> <span className="muted small">{bytes(r.file.size)}</span>
                {!kinds.length && <div className="muted small">{t("This file type cannot go with a book: skipped")}</div>}
              </div>
              <div className="row gap-s wrap center-v">
                <div className="segmented small" role="radiogroup" aria-label={t("Add as")}>
                  {(["attachment", "format", "version", "skip"] as const).map((k) => (
                    <button
                      key={k}
                      type="button"
                      role="radio"
                      aria-checked={r.role === k}
                      className={cx(r.role === k && "active")}
                      disabled={busy || finished || (k !== "skip" && !kinds.includes(k))}
                      onClick={() => update(i, { role: k })}
                    >
                      {k === "attachment" ? t("Attachment") : k === "format" ? t("Another format") : k === "version" ? t("Another quality version") : t("Skip")}
                    </button>
                  ))}
                </div>
                {r.role === "attachment" && (
                  <input
                    className="drop-label"
                    value={r.label}
                    placeholder={t("Name (optional), e.g. Maps")}
                    aria-label={t("Name of the attachment")}
                    disabled={busy || finished}
                    onChange={(e) => update(i, { label: e.target.value })}
                  />
                )}
                <RowStatus s={state[i]} />
              </div>
            </li>
          );
        })}
      </ul>
    </Modal>
  );
}
