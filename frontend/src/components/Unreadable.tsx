import { useQuery, useQueryClient } from "@tanstack/react-query";
import { FileWarning, RefreshCw, Trash2, Upload } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router";
import { api, tooBigToUpload, uploadFile, type AuthStatus, type UnreadableFile } from "../api";
import { pageRanges } from "../damagedPages";
import { locale, t } from "../i18n";
import { bytes } from "../util";
import { Confirm } from "./Modal";
import FoldedList from "./FoldedList";
import { useRun, useToast } from "./Toast";

/** 0.39: why a file cannot be read (services/unreadable.py reason codes), in plain words, with what helps. */
export const UNREADABLE_REASONS: Record<string, string> = {
  empty: "The file is empty (0 bytes): the copy or download never finished. Replace it with a good copy.",
  error_page:
    "A web page (a server error) was saved instead of the archive: the download failed. Download it again and replace the file.",
  not_archive: "Not a valid archive: the file is cut short, damaged or of another type. Replace it with a good copy.",
  rar_unsupported: "A RAR archive this version could not unpack (solid or old RAR compression). Try again: it may read now.",
  rar_damaged: "The RAR archive is damaged (a checksum does not match or a part is missing). Replace it with a good copy.",
  pdf_damaged: "The PDF is damaged or incomplete. Replace it with a good copy.",
  no_pages: "There are no pages (images) inside: the archive holds other files only, e.g. one PDF. Unpack it by hand or replace it.",
  image: "A page is not an image this app can read. Try again: it may read now, otherwise replace the file.",
  too_large: "A page is too large for a thumbnail. Try again: this version scales such pages down.",
  partly: "Damaged pages: {pages}. The other pages can be read; replace the file with a good copy when you have one.",
  other: "The file could not be read.",
};

/** 0.39: which reader failed (services/unreadable.py) */
export const UNREADABLE_WHERE: Record<string, string> = {
  scan: "while scanning",
  language: "in language detection",
  collected: "in collected-issue detection (OCR)",
  previews: "while building page previews",
  isbn: "while reading the ISBN",
  content_hash: "while reading the page list",
  cover_size: "while reading the cover",
  reader: "while opening it for reading",
  pages: "while reading every page (Try again)",
};

/** ``pages``: the damaged ones of a file that is damaged in part */
export const reasonText = (reason: string | null | undefined, pages: number[] = []) =>
  t(UNREADABLE_REASONS[reason ?? "other"] ?? UNREADABLE_REASONS.other, { pages: pageRanges(pages) });

/** The Dump card's note: the file cannot be read, why, and where to deal with it. */
export function UnreadableBadge({ reason }: { reason: string }) {
  return (
    <div className="warn-text small unreadable-note">
      <FileWarning size={14} aria-hidden /> <span className="unreadable-tag">{t("Unreadable file")}</span>{" "}
      <span>{reasonText(reason)}</span>{" "}
      <Link to="/admin/diagnostics#unreadable">{t("Fix it in Diagnostics")}</Link>
    </div>
  );
}

/** The Dump card's note on a file of which only some pages are damaged. */
export function DamagedPagesNote({ pages }: { pages: number[] }) {
  return (
    <div className="warn-text small unreadable-note">
      <FileWarning size={14} aria-hidden /> <span>{reasonText("partly", pages)}</span>
    </div>
  );
}

const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString(locale()) : "—");

/** Diagnostics -> "Unreadable files": every file that cannot be read, never forgotten, with what the user can do. */
export function UnreadablePanel() {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const { data } = useQuery({
    queryKey: ["unreadable"],
    queryFn: () => api.get<{ items: UnreadableFile[]; count: number; retry_job: number | null }>("/admin/unreadable"),
  });
  const { data: auth } = useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status") });
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [trashing, setTrashing] = useState<UnreadableFile[] | null>(null);
  const [uploading, setUploading] = useState<{ id: number; progress: number } | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const replaceFor = useRef<number | null>(null);
  const items = data?.items ?? [];
  const location = useLocation();
  const panel = useRef<HTMLElement>(null);
  const hasItems = items.length > 0;
  useEffect(() => {
    if (location.hash === "#unreadable" && hasItems) panel.current?.scrollIntoView({ block: "start" });
  }, [location.hash, hasItems]);
  const chosen = items.filter((i) => selected.has(i.id));
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["unreadable"] });
    qc.invalidateQueries({ queryKey: ["badges"] });
    qc.invalidateQueries({ queryKey: ["jobs-active"] });
  };
  const toggle = (id: number) =>
    setSelected((s) => {
      const n = new Set(s);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });

  const retry = (body: { comic_ids?: number[]; all?: boolean }) =>
    run(async () => {
      await api.post("/admin/unreadable/retry", body);
      setSelected(new Set());
      refresh();
    }, t("Queued: the files are read again"));

  // every file on its own: one that cannot go to the trash is reported, the others still go
  const trash = async (files: UnreadableFile[]) => {
    let moved = 0;
    let queued = 0;
    const failed: string[] = [];
    for (const f of files) {
      const ok = await run(async () => {
        const res = await api.post<{ queued?: boolean }>(`/comics/${f.id}/trash`);
        if (res?.queued) queued += 1;
      });
      if (ok) moved += 1;
      else failed.push(f.file_name);
    }
    if (moved) toast(queued ? t("Moved to trash (some once the Dump is free)") : t("Moved to trash"), "success");
    if (failed.length) toast(t("Not moved to trash: {names}", { names: failed.join(", ") }), "error");
    setSelected(new Set());
    refresh();
    qc.invalidateQueries({ queryKey: ["dump"] });
  };

  const pickReplacement = (id: number) => {
    replaceFor.current = id;
    fileInput.current?.click();
  };
  const replace = async (file: File) => {
    const id = replaceFor.current;
    if (id == null) return;
    const tooBig = tooBigToUpload(file, auth?.max_upload_gb);
    if (tooBig) {
      toast(t("Larger than the upload limit ({size}, Admin → Files and disks)", { size: tooBig }), "error");
      return;
    }
    setUploading({ id, progress: 0 });
    await run(
      () => uploadFile(`/api/comics/${id}/replace?name=${encodeURIComponent(file.name)}&mtime=${file.lastModified / 1000}`, file,
        (progress) => setUploading({ id, progress })),
      t("File replaced — progress and metadata kept, the old file is in the trash"),
    );
    setUploading(null);
    refresh();
  };

  if (!items.length) return null;
  const allChosen = chosen.length === items.length;
  return (
    <section className="panel" id="unreadable" ref={panel}>
      <div className="row gap-s wrap center-v mb">
        <div className="panel-title grow" style={{ margin: 0 }}>
          {t("Unreadable files")} <span className="muted">({items.length})</span>
        </div>
        <button className="btn btn-small" disabled={!!data?.retry_job} onClick={() => retry({ all: true })}
          title={t("Reads every file in this list again, e.g. after an update that reads more files")}>
          <RefreshCw size={14} className={data?.retry_job ? "spin" : undefined} /> {data?.retry_job ? t("Trying again…") : t("Try all again")}
        </button>
      </div>
      <p className="muted small">
        {t("These files could not be read. They are not read again on their own until the file changes; nothing is deleted. Choose what to do with each one.")}
      </p>
      <div className="row gap-s wrap center-v mb">
        <label className="check small">
          <input type="checkbox" checked={allChosen} onChange={() => setSelected(allChosen ? new Set() : new Set(items.map((i) => i.id)))} />
          {t("Select all ({n})", { n: items.length })}
        </label>
        {chosen.length > 0 && (
          <>
            <span className="muted small">{t("{count} selected", { count: chosen.length })}</span>
            <button className="btn btn-small" onClick={() => retry({ comic_ids: chosen.map((c) => c.id) })}>
              <RefreshCw size={14} /> {t("Try again")}
            </button>
            <button className="btn btn-small btn-danger" onClick={() => setTrashing(chosen)}>
              <Trash2 size={14} /> {t("Move to trash")}
            </button>
          </>
        )}
      </div>
      <input ref={fileInput} type="file" hidden onChange={(e) => {
        const f = e.target.files?.[0];
        e.target.value = "";
        if (f) void replace(f);
      }} />
      <FoldedList id="unreadable" count={items.length}>
        <ul className="unreadable-list">
          {items.map((f) => (
            <li key={f.id} className="unreadable-row">
              <input type="checkbox" checked={selected.has(f.id)} onChange={() => toggle(f.id)} aria-label={f.file_name} />
              <div className="grow">
                <div className="strong break">
                  {f.in_dump ? <Link to="/dump">{f.file_name}</Link> : <Link to={`/comic/${f.id}`}>{f.file_name}</Link>}
                </div>
                <div className="small">{reasonText(f.reason, f.pages)}</div>
                {f.where && UNREADABLE_WHERE[f.where] && (
                  <div className="muted small">{t("Failed {where}", { where: t(UNREADABLE_WHERE[f.where]) })}</div>
                )}
                <div className="muted small break">
                  {f.in_dump ? "Dump" : f.library} · {f.folder} · {bytes(f.size)}
                </div>
                <div className="muted small">
                  {t("First seen")}: {when(f.first_seen)} · {t("Last tried")}: {when(f.last_tried)}
                </div>
                {f.error && <details className="muted small"><summary>{t("Details")}</summary><code className="break">{f.error}</code></details>}
                {uploading?.id === f.id && <progress max={1} value={uploading.progress} />}
              </div>
              <div className="unreadable-actions">
                <button className="btn btn-small" onClick={() => retry({ comic_ids: [f.id] })} title={t("Read the file again")}>
                  <RefreshCw size={14} /> {t("Try again")}
                </button>
                <button className="btn btn-small" disabled={!!uploading} onClick={() => pickReplacement(f.id)}>
                  <Upload size={14} /> {t("Replace with a file")}
                </button>
                <button className="btn btn-small btn-ghost" onClick={() => setTrashing([f])}>
                  <Trash2 size={14} /> {t("Move to trash")}
                </button>
              </div>
            </li>
          ))}
        </ul>
      </FoldedList>
      {trashing && (
        <Confirm
          title={t("Move to trash")}
          text={trashing.length === 1 ? trashing[0].file_name : t("{count} files go to the trash.", { count: trashing.length })}
          confirmLabel={t("Move to trash")}
          danger
          onConfirm={() => trash(trashing)}
          onClose={() => setTrashing(null)}
        />
      )}
    </section>
  );
}
