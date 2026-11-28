// the user's own notes and files (the own folder, named in the install's language): one panel per level (a video
// course, a chapter, a lesson; a series; an item). Closed, it costs nothing: the own folder on the library disk is
// read only when the panel opens. The note saves itself a moment after typing stops (and when the panel closes or the page is left); an
// unsaved text is also kept in this browser until the server has it, so nothing typed is lost on a navigation or a
// network error.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, Download, File, FileImage, FileText, Globe, LoaderCircle, NotebookPen, Pencil, Trash2, Upload } from "lucide-react";
import { Suspense, lazy, useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, api, uploadFile } from "../api";
import { chunk } from "../chunkReload";
import { t } from "../i18n";
import {
  draftAfterSave, encodePath, fromEditor, imageExt, keepaliveFits, levelBase, levelKey, levelQuery, pickStart, saveLabel, toEditor,
  unusedImages, type Draft, type OwnFile, type OwnLevel, type OwnTarget, type SaveState,
} from "../ownNotes";
import { bytes, cx } from "../util";
import ChunkErrorBoundary from "./ChunkErrorBoundary";
import { Confirm, TrashNote } from "./Modal";
import { useRun, useToast } from "./Toast";

const NoteEditor = lazy(() => chunk(import("./NoteEditor")));

const SAVE_AFTER_MS = 1200;
const RETRY_MS = 10_000;
const DRAFT_PREFIX = "rl-own-draft:";
const OPEN_PREFIX = "rl-own-open:";
// 0.90: a save sent while a panel closed (``flush``) per level: reopening the level reads the note after it landed
const leaving = new Map<string, Promise<unknown>>();

function readDraft(key: string): Draft | null {
  try {
    const raw = localStorage.getItem(DRAFT_PREFIX + key);
    return raw ? (JSON.parse(raw) as Draft) : null;
  } catch {
    return null;
  }
}
function writeDraft(key: string, draft: Draft | null) {
  try {
    if (draft) localStorage.setItem(DRAFT_PREFIX + key, JSON.stringify(draft));
    else localStorage.removeItem(DRAFT_PREFIX + key);
  } catch {
    /* private mode: the autosave still runs */
  }
}
function readOpen(key: string | undefined, fallback: boolean): boolean {
  if (!key) return fallback;
  try {
    const v = localStorage.getItem(OPEN_PREFIX + key);
    return v === null ? fallback : v === "1";
  } catch {
    return fallback;
  }
}
function writeOpen(key: string | undefined, open: boolean) {
  if (!key) return;
  try {
    localStorage.setItem(OPEN_PREFIX + key, open ? "1" : "0");
  } catch {
    /* ignore */
  }
}

export function ownUrl(target: OwnTarget, what = "", extra: Record<string, string> = {}): string {
  return `/own/${target.kind}/${target.id}${what}${levelQuery(target, extra)}`;
}

/** A notes panel with its header. ``remember``: the open / closed choice kept in this browser under that name. */
/** ``hasNotes`` (0.90, the detail payload's ``has_notes``): false keeps a remembered "open" closed, so a page
 *  without notes never reads the library disk; a click still opens it. */
export function OwnPanel({ target, title, defaultOpen = false, remember, files = true, testid, hasNotes }: {
  target: OwnTarget;
  title?: string;
  defaultOpen?: boolean;
  remember?: string;
  files?: boolean;
  testid?: string;
  hasNotes?: boolean;
}) {
  const [open, setOpen] = useState(() => readOpen(remember, defaultOpen) && hasNotes !== false);
  const toggle = () => {
    writeOpen(remember, !open);
    setOpen(!open);
  };
  return (
    <section className={cx("own-panel", open && "is-open")} data-testid={testid ?? "own-panel"}>
      <button type="button" className="own-panel-head btn btn-ghost" onClick={toggle} aria-expanded={open}>
        {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
        <NotebookPen size={16} />
        <span className="grow ellipsis">{title ?? t("My notes")}</span>
        {hasNotes && !open && <span className="small muted" title={t("Has notes or files")}>●</span>}
      </button>
      {open && <OwnBody target={target} files={files} />}
    </section>
  );
}

/** The note and (``files``) the user's own files of one level. */
export function OwnBody({ target, files = true }: { target: OwnTarget; files?: boolean }) {
  const key = levelKey(target);
  const { data, error, isFetching } = useQuery({
    queryKey: ["own", key],
    queryFn: async () => {
      await leaving.get(key); // 0.90: the text saved while the panel closed, not the one before it
      return api.get<OwnLevel>(ownUrl(target));
    },
    refetchOnWindowFocus: false,
    staleTime: 30_000,
  });
  // 0.90: the editor starts from a fresh read (a cached text being read again would be edited, then refused as
  // "changed elsewhere"); once open it stays (an upload's refresh must not reset it)
  const [ready, setReady] = useState(() => !!data && !isFetching);
  useEffect(() => {
    if (data && !isFetching) setReady(true);
  }, [data, isFetching]);
  if (!data && error) return <div className="small warn-text own-body">{error instanceof ApiError ? error.message : t("Error")}</div>;
  if (!data || !ready) return <div className="small muted own-body"><LoaderCircle size={14} className="spin" /> {t("Loading…")}</div>;
  const course = target.kind === "video" && target.chapter == null && target.lesson == null;
  return (
    <div className="own-body">
      <NoteArea key={key} target={target} level={data} />
      {files && <OwnFiles target={target} level={data} />}
      {course && <StrayNotes courseId={target.id} />}
      {data.where && <div className="small muted ellipsis own-where" title={data.where}>{t("Folder: {path}", { path: data.where })}</div>}
    </div>
  );
}

function NoteArea({ target, level }: { target: OwnTarget; level: OwnLevel }) {
  const key = levelKey(target);
  const toast = useToast();
  const qc = useQueryClient();
  const base = levelBase(level.base, level.level);
  // what the editor starts with (once per mount; "Load that version" mounts it again)
  const [start] = useState(() => pickStart(level.text, level.version, readDraft(key)));
  const [editorKey, setEditorKey] = useState(0);
  const [initial, setInitial] = useState(() => toEditor(start.text, base, level.names));
  const text = useRef(start.text); // the note as stored (relative links)
  const saved = useRef(start.state === "clean" ? start.text : level.text);
  const version = useRef(level.version);
  const [state, setState] = useState<SaveState>(start.state === "clean" ? "saved" : start.state === "apply" ? "dirty" : "conflict");
  const [theirs, setTheirs] = useState<{ text: string; version: string } | null>(
    start.state === "conflict" ? { text: level.text, version: level.version } : null);
  const timer = useRef<number | null>(null);
  const busy = useRef(false);
  const theirsRef = useRef(theirs);
  theirsRef.current = theirs;
  // 0.90: a note the editor must not save (too long, not UTF-8): read only, the files still change
  const writable = level.writable && !level.problem;
  /** what the server has now, for the next open of this level (the query cache) */
  const remember = useCallback((stored: string, ver: string) => {
    qc.setQueryData<OwnLevel>(["own", key], (old) => (old ? { ...old, text: stored, version: ver, exists: !!ver } : old));
  }, [key, qc]);

  const save = useCallback(async (): Promise<void> => {
    if (timer.current) window.clearTimeout(timer.current);
    timer.current = null;
    if (busy.current || text.current === saved.current || !writable) return;
    busy.current = true;
    const sending = text.current;
    setState("saving");
    try {
      const request = api.put<{ version: string }>(ownUrl(target, "/note"), { text: sending, base: version.current });
      // 0.90: a panel closed and opened again while this save runs (the editor's blur saves) reads after it
      const tracked = request.catch(() => {}).finally(() => {
        if (leaving.get(key) === tracked) leaving.delete(key);
      });
      leaving.set(key, tracked);
      const res = await request;
      version.current = res.version;
      saved.current = sending;
      writeDraft(key, draftAfterSave(text.current, sending, res.version)); // 0.90: a newer text keeps its draft, on this version
      if (text.current === sending) {
        setState("saved");
      } else {
        setState("dirty");
        timer.current = window.setTimeout(() => void save(), SAVE_AFTER_MS);
      }
      remember(sending, res.version);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        // the server's own text comes with a conflict: fetch it fresh (the 409 body is not kept by api.put)
        try {
          const fresh = await api.get<OwnLevel>(ownUrl(target));
          if (fresh.text === text.current) {
            // 0.90: the server has this very text (a save sent while leaving landed): nothing to decide
            version.current = fresh.version;
            saved.current = fresh.text;
            writeDraft(key, null);
            setState("saved");
            remember(fresh.text, fresh.version);
          } else if (fresh.version !== version.current) {
            setTheirs({ text: fresh.text, version: fresh.version });
            setState("conflict");
          } else {
            setState("dirty"); // the files were busy (a move): try again shortly
            timer.current = window.setTimeout(() => void save(), RETRY_MS);
          }
        } catch {
          setState("offline");
        }
      } else {
        setState(err instanceof ApiError && err.status > 0 ? "error" : "offline");
        if (err instanceof ApiError && err.status !== 400) timer.current = window.setTimeout(() => void save(), RETRY_MS);
        else if (err instanceof ApiError) toast(err.message, "error");
      }
    } finally {
      busy.current = false;
    }
  }, [key, writable, qc, target, toast]); // eslint-disable-line react-hooks/exhaustive-deps

  const onChange = useCallback((markdown: string) => {
    const stored = fromEditor(markdown, base);
    if (stored === text.current) return;
    text.current = stored;
    if (stored === saved.current) {
      writeDraft(key, null);
      setState((s) => (s === "conflict" ? s : "saved"));
      return;
    }
    writeDraft(key, { text: stored, base: version.current, at: Date.now() });
    setState((s) => (s === "conflict" ? s : "dirty"));
    if (theirsRef.current) return; // a conflict waits for the user's choice
    if (timer.current) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => void save(), SAVE_AFTER_MS);
  }, [base, key, save]);

  // a draft written over the version still on disk: send it now
  useEffect(() => {
    if (start.state === "apply") void save();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // leaving: the page, the panel or another lesson; what is not saved yet goes now. 0.90: a request that outlives the
  // page (keepalive) only when the page goes and the body is small enough for it (browsers refuse ~64 KB); a bigger
  // note stays in this browser's draft and is sent when the note opens again. The cache gets what was saved.
  useEffect(() => {
    let inFlight: string | null = null; // one leave request per text (beforeunload and pagehide both fire)
    const flush = (unloading: boolean) => {
      const sending = text.current;
      if (sending === saved.current || sending === inFlight || theirsRef.current || !writable || busy.current) return;
      const body = JSON.stringify({ text: sending, base: version.current });
      const keepalive = keepaliveFits(body);
      if (unloading && !keepalive) return; // the draft is written already
      inFlight = sending;
      busy.current = true;
      try {
        const done = fetch(`/api${ownUrl(target, "/note")}`, {
          method: "PUT", keepalive, credentials: "same-origin",
          headers: { "X-Requested-With": "RealLibrary", "Content-Type": "application/json" },
          body,
        }).then(async (res) => {
          if (!res.ok) return;
          const r = (await res.json()) as { version: string };
          saved.current = sending;
          version.current = r.version;
          writeDraft(key, draftAfterSave(text.current, sending, r.version));
          if (text.current === sending) setState("saved");
          remember(sending, r.version);
        }).catch(() => {}).finally(() => {
          busy.current = false;
          inFlight = null;
          if (leaving.get(key) === done) leaving.delete(key);
          if (text.current !== saved.current && !theirsRef.current && !unloading) timer.current = window.setTimeout(() => void save(), SAVE_AFTER_MS);
        });
        leaving.set(key, done);
      } catch {
        busy.current = false; // the draft stays in this browser
        inFlight = null;
      }
    };
    const hide = () => flush(true);
    const hidden = () => document.visibilityState === "hidden" && flush(false);
    window.addEventListener("beforeunload", hide);
    window.addEventListener("pagehide", hide);
    document.addEventListener("visibilitychange", hidden);
    return () => {
      window.removeEventListener("beforeunload", hide);
      window.removeEventListener("pagehide", hide);
      document.removeEventListener("visibilitychange", hidden);
      if (timer.current) window.clearTimeout(timer.current);
      flush(false);
      qc.invalidateQueries({ queryKey: ["own", key] });
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const onImage = useCallback(async (file: File): Promise<string | null> => {
    const ext = imageExt(file);
    if (!ext) {
      toast(t("A picture in a note is PNG, JPEG, GIF or WebP"), "error");
      return null;
    }
    try {
      const res = (await uploadFile(`/api${ownUrl(target, "/upload", { name: `image${ext}`, image: "true", mtime: String(file.lastModified / 1000) })}`,
        file, () => {})) as { rel: string };
      return `${base}${encodePath(res.rel)}`;
    } catch (err) {
      toast(err instanceof Error ? err.message : t("Error"), "error");
      return null;
    }
  }, [base, target, toast]);

  const keepMine = async () => {
    if (!theirs) return;
    version.current = theirs.version;
    saved.current = theirs.text;
    setTheirs(null);
    theirsRef.current = null;
    await save();
  };
  const takeTheirs = () => {
    if (!theirs) return;
    text.current = theirs.text;
    saved.current = theirs.text;
    version.current = theirs.version;
    writeDraft(key, null);
    setInitial(toEditor(theirs.text, base, level.names));
    setEditorKey((k) => k + 1);
    setTheirs(null);
    theirsRef.current = null;
    setState("saved");
  };

  return (
    <div className="own-note">
      <ChunkErrorBoundary resetKey={key}>
        <Suspense fallback={<div className="small muted"><LoaderCircle size={14} className="spin" /> {t("Loading…")}</div>}>
          <NoteEditor key={editorKey} initial={initial} editable={writable} onChange={onChange} onImage={onImage}
                      onBlur={() => void save()} />
        </Suspense>
      </ChunkErrorBoundary>
      {theirs && (
        <div className="alert alert-warn small own-conflict" data-testid="note-conflict">
          <p>{t("This note was changed elsewhere (another tab or device) since it was opened here.")}</p>
          <div className="row gap-s wrap">
            <button className="btn btn-small btn-primary" onClick={() => void keepMine()}>{t("Keep my version")}</button>
            <button className="btn btn-small" onClick={takeTheirs}>{t("Load the other version")}</button>
          </div>
        </div>
      )}
      <div className={cx("small own-state", state === "saved" ? "muted" : state === "error" || state === "conflict" ? "warn-text" : "muted")}
           data-testid="note-state" data-state={state} aria-live="polite">
        {state === "saving" && <LoaderCircle size={12} className="spin" />}{" "}
        {level.problem ? t(level.problem) : level.writable ? t(saveLabel(state)) : t("Read only: the files are not on disk now")}
      </div>
    </div>
  );
}

function fileIcon(f: OwnFile) {
  if (f.kind === "image") return <FileImage size={16} />;
  if (f.kind === "html") return <Globe size={16} />;
  if (f.kind === "pdf" || f.kind === "text") return <FileText size={16} />;
  return <File size={16} />;
}

function OwnFiles({ target, level }: { target: OwnTarget; level: OwnLevel }) {
  const qc = useQueryClient();
  const run = useRun();
  const [uploading, setUploading] = useState<{ name: string; progress: number } | null>(null);
  const [over, setOver] = useState(false);
  const [trashing, setTrashing] = useState<OwnFile | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ["own", levelKey(target)] });
  const add = async (files: File[]) => {
    for (const file of files) {
      setUploading({ name: file.name, progress: 0 });
      await run(() => uploadFile(`/api${ownUrl(target, "/upload", { name: file.name, mtime: String(file.lastModified / 1000) })}`, file,
        (p) => setUploading({ name: file.name, progress: p })));
    }
    setUploading(null);
    refresh();
  };
  const rename = async (f: OwnFile) => {
    const name = window.prompt(t("New name"), f.name);
    if (!name || name === f.name) return;
    if (await run(() => api.post(ownUrl(target, "/rename"), { path: f.path, name }), t("Renamed"))) refresh();
  };
  const writable = level.writable;
  // 0.90: pictures the saved note no longer shows (deleted from the text, they stay in the images folder)
  const unused = writable && !level.problem ? unusedImages(level.text, level.images ?? [], level.level, level.names) : [];
  return (
    <div className={cx("own-files", over && "is-over")} data-testid="own-files"
         onDragOver={(e) => {
           if (!writable || !Array.from(e.dataTransfer.types).includes("Files")) return;
           e.preventDefault();
           setOver(true);
         }}
         onDragLeave={() => setOver(false)}
         onDrop={(e) => {
           if (!writable || !e.dataTransfer.files.length) return;
           e.preventDefault();
           e.stopPropagation();
           setOver(false);
           void add(Array.from(e.dataTransfer.files));
         }}>
      <div className="row gap-s center-v">
        <strong className="grow small">{t("My files")} <span className="muted">{level.files.length}</span></strong>
        {writable && <PickFiles onFiles={(f) => void add(f)} />}
      </div>
      {uploading && (
        <div className="small muted ellipsis">
          <LoaderCircle size={12} className="spin" /> {uploading.name} · {Math.round(uploading.progress * 100)}%
        </div>
      )}
      {level.files.length ? (
        <ul className="video-files is-compact own-file-list">
          {level.files.map((f) => {
            const url = `${level.base}${encodePath(f.path)}`;
            const opens = f.kind !== "download" && f.kind !== "zip";
            return (
              <li key={f.path} className="video-file" data-testid="own-file" data-path={f.path}>
                <div className="video-file-row">
                  <a className="video-file-main" href={opens ? url : `${url}?download=1`} {...(opens ? { target: "_blank", rel: "noopener noreferrer" } : { download: true })}
                     title={opens ? t("Open in a new tab") : t("Download")}>
                    <span className="video-file-icon">{fileIcon(f)}</span>
                    <span className="video-file-name">
                      <span className="video-file-title">{f.name}</span>
                      {f.folder && <span className="small muted ellipsis">{f.folder}</span>}
                    </span>
                  </a>
                  <span className="small muted video-file-size">{bytes(f.size)}</span>
                  <a className="icon-btn" href={`${url}?download=1`} download title={t("Download")} aria-label={t("Download")}><Download size={15} /></a>
                  {writable && (
                    <>
                      <button className="icon-btn" onClick={() => void rename(f)} title={t("Rename")} aria-label={t("Rename")} data-testid="rename-own-file"><Pencil size={15} /></button>
                      <button className="icon-btn" onClick={() => setTrashing(f)} title={t("Move to trash")} aria-label={t("Move to trash")} data-testid="trash-own-file"><Trash2 size={15} /></button>
                    </>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      ) : (
        <div className="small muted">{writable ? t("Drop files here or use “Add files”: they go into the “{folder}” folder.", { folder: level.names.own }) : t("No files.")}</div>
      )}
      {unused.length > 0 && (
        <div className="own-unused" data-testid="own-unused">
          <strong className="small">{t("Pictures no longer in the note")} <span className="muted">{unused.length}</span></strong>
          <ul className="video-files is-compact own-file-list">
            {unused.map((f) => {
              const url = `${level.base}${encodePath(f.path)}`;
              return (
                <li key={f.path} className="video-file" data-testid="own-unused-image" data-path={f.path}>
                  <div className="video-file-row">
                    <a className="video-file-main" href={url} target="_blank" rel="noopener noreferrer" title={t("Open in a new tab")}>
                      <span className="video-file-icon"><FileImage size={16} /></span>
                      <span className="video-file-name"><span className="video-file-title">{f.name}</span></span>
                    </a>
                    <span className="small muted video-file-size">{bytes(f.size)}</span>
                    <button className="icon-btn" onClick={() => setTrashing(f)} title={t("Move to trash")} aria-label={t("Move to trash")} data-testid="trash-unused-image"><Trash2 size={15} /></button>
                  </div>
                </li>
              );
            })}
          </ul>
        </div>
      )}
      {trashing && (
        <Confirm title={t("Move to trash")} confirmLabel="Move to trash" danger onClose={() => setTrashing(null)}
                 text={<><p>{t("“{name}” goes to the trash; you can restore it from there.", { name: trashing.name })}</p><TrashNote /></>}
                 onConfirm={async () => {
                   await api.post(ownUrl(target, "/trash"), { path: trashing.path });
                   refresh();
                 }} />
      )}
    </div>
  );
}

function PickFiles({ onFiles }: { onFiles: (files: File[]) => void }): ReactNode {
  const ref = useRef<HTMLInputElement>(null);
  return (
    <>
      <button type="button" className="btn btn-small" onClick={() => ref.current?.click()} data-testid="add-own-files">
        <Upload size={14} /> {t("Add files")}
      </button>
      <input ref={ref} type="file" multiple hidden onChange={(e) => {
        const files = Array.from(e.target.files ?? []);
        e.target.value = "";
        if (files.length) onFiles(files);
      }} />
    </>
  );
}

interface StrayItem {
  kind: "lesson" | "chapter";
  path: string;
  name: string;
  text: string;
  files: OwnFile[];
}
interface StrayList {
  items: StrayItem[];
  lessons: { rel_path: string; title: string }[];
  chapters: { folder: string; title: string }[];
  base: string;
  writable: boolean;
}

/** 0.90: notes of lessons and chapters that are no longer in the course (a file or folder renamed in a file manager): shown
 *  under the course's own notes, with "Attach to…" a lesson or chapter of the course now. */
function StrayNotes({ courseId }: { courseId: number }) {
  const qc = useQueryClient();
  const run = useRun();
  const { data } = useQuery({
    queryKey: ["own-stray", courseId],
    queryFn: () => api.get<StrayList>(`/own/video/${courseId}/stray`),
    refetchOnWindowFocus: false,
    staleTime: 30_000,
  });
  const [picked, setPicked] = useState<Record<string, string>>({});
  if (!data?.items.length) return null;
  const attach = async (item: StrayItem) => {
    const chosen = picked[item.path];
    if (!chosen) return;
    const to = chosen.slice(2); // "v:" + the lesson path or chapter folder ("" = the course folder's own videos)
    const body = item.kind === "lesson" ? { path: item.path, lesson: to } : { path: item.path, chapter: to };
    if (await run(() => api.post(`/own/video/${courseId}/attach`, body), t("Attached"))) {
      void qc.invalidateQueries({ queryKey: ["own-stray", courseId] });
      void qc.invalidateQueries({ queryKey: ["own"] });
    }
  };
  return (
    <div className="own-stray" data-testid="own-stray">
      <strong className="small">{t("Notes of lessons and chapters no longer in the course")}</strong>
      {data.items.map((item) => {
        const options = item.kind === "lesson"
          ? data.lessons.map((l) => ({ value: `v:${l.rel_path}`, label: l.title }))
          : data.chapters.map((c) => ({ value: `v:${c.folder}`, label: c.title || t("Course folder") }));
        return (
          <div key={item.path} className="own-stray-item" data-testid="own-stray-item" data-path={item.path}>
            <div className="small">
              {item.kind === "lesson" ? t("Lesson: {name}", { name: item.name }) : t("Chapter: {name}", { name: item.name })}
            </div>
            {item.text && <pre className="own-stray-text">{item.text}</pre>}
            {item.files.length > 0 && (
              <ul className="video-files is-compact own-file-list">
                {item.files.map((f) => (
                  <li key={f.path} className="video-file">
                    <div className="video-file-row">
                      <a className="video-file-main" href={`${data.base}${encodePath(f.path)}`} target="_blank" rel="noopener noreferrer">
                        <span className="video-file-icon">{fileIcon(f)}</span>
                        <span className="video-file-name"><span className="video-file-title">{f.name}</span></span>
                      </a>
                      <span className="small muted video-file-size">{bytes(f.size)}</span>
                    </div>
                  </li>
                ))}
              </ul>
            )}
            {data.writable && (
              <div className="row gap-s wrap center-v">
                <select aria-label={t("Attach to")} value={picked[item.path] ?? ""}
                        onChange={(e) => setPicked((p) => ({ ...p, [item.path]: e.target.value }))}
                        data-testid="own-stray-target">
                  <option value="" disabled>{item.kind === "lesson" ? t("Pick a lesson…") : t("Pick a chapter…")}</option>
                  {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                </select>
                <button className="btn btn-small" disabled={!picked[item.path]} onClick={() => void attach(item)} data-testid="own-stray-attach">
                  {t("Attach")}
                </button>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
