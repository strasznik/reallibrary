// Admin -> Libraries: the libraries, then folded what belongs to one kind of them: naming ("#naming", the old
// /admin/naming), book types, video categories, covers and subtitles, articles and YouTube.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, ChevronDown, ChevronUp, Plus, RefreshCw, Save, Trash2 } from "lucide-react";
import LibraryIcon from "../../components/LibraryIcon";
import { useState } from "react";
import { api, type AdminLibrary, type Settings } from "../../api";
import { Confirm } from "../../components/Modal";
import { useRun } from "../../components/Toast";
import { t, tn } from "../../i18n";
import { cx } from "../../util";
import { changedFields, isEmpty } from "../../formDraft";
import { Fold, ListText, NumberSetting, reg, Toggle, useSettings } from "../../components/SettingControls";
import BookTypesPanel from "../../components/BookTypesPanel";
import VideoCategoriesPanel from "../../components/VideoCategoriesPanel";
import WatchLaterSettings from "../../components/WatchLaterSettings";
import WhisperPanel from "../../components/WhisperPanel";
import VideoCoversPanel from "../../components/VideoCoversPanel";
import { MoveDialog, MovePanel, useLibraryMoves } from "../../components/LibraryMovePanel";
import { otherOpenMove } from "../../libraryMove";
import { DETECTION_LABELS, DETECTION_SETTINGS, detectionText, IN_PLACE_REASON } from "../../libraryMode";

/** kinds the app writes into: never "left in place" (saved articles, EXPERIMENTAL Watch later videos) */
const ALWAYS_MANAGED: string[] = ["article", "watch_later"];

// --- libraries ----------------------------------------------------------------------

function Libraries() {
  const qc = useQueryClient();
  const runRequest = useRun();
  const { settings: s, save } = useSettings();
  const { data: libs } = useQuery({ queryKey: ["admin-libraries"], queryFn: () => api.get<AdminLibrary[]>("/admin/libraries") });
  const [form, setForm] = useState({ name: "", path: "/library/", kind: "comic", mode: "managed" });
  const [dumpPath, setDumpPath] = useState("/library/Dump");
  // the trash for the managed libraries from now on: proposed next to the new Dump (the same disk, so a move to the
  // trash stays a rename) until the user types another folder
  const [dumpTrash, setDumpTrash] = useState<string | null>(null);
  const trashGuess = `${dumpPath.replace(/\/+$/, "").replace(/\/[^/]*$/, "") || ""}/_Trash`;
  const trashPath = dumpTrash ?? trashGuess;
  const [trashWarning, setTrashWarning] = useState<string[] | null>(null);
  const addDump = async () => {
    let res: { id: number; trash_other_disk?: string[] | null } | null = null;
    const ok = await runRequest(async () => {
      res = await api.post<{ id: number; trash_other_disk?: string[] | null }>("/admin/libraries", { name: "Dump", path: dumpPath, is_dump: true, trash_path: trashPath });
    }, t("Dump added — scanning"));
    if (ok && res) {
      setTrashWarning((res as { trash_other_disk?: string[] | null }).trash_other_disk ?? null);
      refresh();
      qc.invalidateQueries({ queryKey: ["settings"] });
    }
  };
  const [removing, setRemoving] = useState<AdminLibrary | null>(null);
  const [moving, setMoving] = useState<AdminLibrary | null>(null);
  const [accepting, setAccepting] = useState<AdminLibrary | null>(null);
  const { data: moves } = useLibraryMoves();

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["admin-libraries"] });
    qc.invalidateQueries({ queryKey: ["libraries"] });
  };
  const run = async (fn: () => Promise<unknown>, ok: string) => {
    const done = await runRequest(fn, ok);
    if (done) refresh();
    return done;
  };

  return (
    <>
      <section className="panel" id="library-move">
        <div className="panel-title">{t("Libraries")}</div>
        <p className="muted small">
          {t("Paths are seen from inside the container (by default the library folder is mounted as /library). The type decides reading direction, file types and metadata: manga reads right to left, artbooks skip ComicVine, books hold EPUB, KEPUB, PDF, MOBI/AZW/PRC, FB2, DJVU and documents (DOCX, ODT, RTF, TXT, HTML) read from their own metadata, plus the files that go with a book (ZIP, audio, pictures).")}
        </p>
        <p className="muted small">
          {t("The switch hides a library everywhere (sidebar, Home, lists, OPDS) and stops scanning and watching its folder; files and metadata stay as they are. The arrows set the order in the sidebar.")}
        </p>
        {moves?.some((m) => ["measuring", "planned", "copying", "checking", "checked"].includes(m.status)) && (
          <p className="muted small">{t("One library moves at a time: the Move buttons of the other libraries wait until this move is switched or cancelled.")}</p>
        )}
        <div className="lib-list">
          {libs?.map((lib, i) => {
            const regular = libs.filter((l) => !l.is_dump);
            const pos = regular.findIndex((l) => l.id === lib.id);
            const move = (dir: -1 | 1) => {
              const ids = regular.map((l) => l.id);
              const j = pos + dir;
              if (pos < 0 || j < 0 || j >= ids.length) return;
              [ids[pos], ids[j]] = [ids[j], ids[pos]];
              return run(() => api.post("/admin/libraries/order", { ids }), t("Saved"));
            };
            const libMoves = (moves ?? []).filter((m) => m.library_id === lib.id);
            return (
              <div key={lib.id}>
                <LibraryRow
                  lib={lib}
                  first={pos <= 0}
                  last={pos < 0 || pos >= regular.length - 1 || i >= libs.length}
                  onMove={move}
                  onSave={(patch) => run(() => api.patch(`/admin/libraries/${lib.id}`, patch), t("Saved"))}
                  onRemove={() => setRemoving(lib)}
                  onRelocate={() => setMoving(lib)}
                  moveBlockedBy={otherOpenMove(moves ?? [], lib.id)}
                />
                {!lib.is_dump && (
                  <LibraryModeLine
                    lib={lib}
                    onSave={(patch) => run(() => api.patch(`/admin/libraries/${lib.id}`, patch), t("Saved"))}
                    onScan={() => run(() => api.post("/jobs", { type: "scan", params: { library_id: lib.id } }), t("Scanning"))}
                  />
                )}
                {lib.enabled && (lib.disk === "away" || lib.disk === "no_files") && <LibraryDiskLine disk={lib.disk} onAccept={() => setAccepting(lib)} />}
                {libMoves.map((m) => (
                  <MovePanel key={m.id} move={m} />
                ))}
              </div>
            );
          })}
        </div>
      </section>
      <section className="panel" id="add-library">
        <div className="panel-title">{t("Add library")}</div>
        <div className="form-grid">
          <label className="field">
            <span>{t("Name")}</span>
            <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder={t("e.g. Classic comics")} />
          </label>
          <label className="field span-2">
            <span>{t("Path")}</span>
            <input value={form.path} onChange={(e) => setForm({ ...form, path: e.target.value })} />
          </label>
          <label className="field">
            <span>{t("Files")}</span>
            <select value={ALWAYS_MANAGED.includes(form.kind) ? "managed" : form.mode} onChange={(e) => setForm({ ...form, mode: e.target.value })}
                    disabled={ALWAYS_MANAGED.includes(form.kind)}>
              <option value="managed">{t("Organised by the app")}</option>
              {!ALWAYS_MANAGED.includes(form.kind) && <option value="in_place">{t("Left in place")}</option>}
            </select>
          </label>
          <label className="field">
            <span>{t("Type")}</span>
            <select value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value, ...(ALWAYS_MANAGED.includes(e.target.value) ? { mode: "managed" } : {}) })}>
              <option value="comic">{t("Comics")}</option>
              <option value="manga">{t("Manga")}</option>
              <option value="artbook">{t("Artbooks")}</option>
              <option value="book">{t("Books")}</option>
              <option value="audiobook">{t("Audiobooks")}</option>
              <option value="video">{t("Videos")}</option>
              <option value="magazine">{t("Magazines")}</option>
              <option value="podcast">{t("Podcasts")}</option>
              {(form.kind === "article" || !libs?.some((l) => l.kind === "article")) && <option value="article">{t("Articles")}</option>}
              {(form.kind === "watch_later" || !libs?.some((l) => l.kind === "watch_later")) && <option value="watch_later">{t("YouTube (experimental)")}</option>}
            </select>
          </label>
        </div>
        {form.kind === "article" && (
          <p className="small muted" id="articles">
            {t("Articles: saved web pages to read later (one per install, always organised by the app). The library gets an Inbox folder: a Markdown (.md) or MHTML (.mhtml) file dropped there is saved as an article. Pages are saved from their address on the library's page or with the “Save to RealLibrary” button (My account).")}
          </p>
        )}
        {form.kind === "watch_later" && (
          <div className="alert small" id="watch-later" data-testid="watch-later-warning">
            <p><b>{t("Experimental: the YouTube section downloads videos from YouTube.")}</b></p>
            <p>{t("An administrator saves a YouTube video (its address, or the “Save to RealLibrary” button on the video) and the server downloads it with yt-dlp, with its subtitles, into this library (one per install, always organised by the app). Downloading this way may be against YouTube's terms of service and, depending on the video and where you live, the law: check both. You are responsible for using it. Adding the library switches the downloads on (“Articles and YouTube” on this page turns them off).")}</p>
          </div>
        )}
        <p className="small muted" id="podcasts">
          {t("Podcasts are optional: add a library of the type Podcasts to use them. One folder = one podcast; its audio and video files are the episodes. The app downloads nothing: you put the files in (the folder, Dump/Podcasts, or “Add episodes” on a podcast's page).")}
        </p>
        <button
          className="btn btn-primary"
          disabled={!form.name || !form.path}
          onClick={async () => {
            let res: { id: number; trash_other_disk?: string[] | null } | null = null;
            const ok = await runRequest(async () => {
              res = await api.post<{ id: number; trash_other_disk?: string[] | null }>("/admin/libraries", form);
            }, t("Library added — scanning"));
            if (ok && res) {
              setTrashWarning((res as { trash_other_disk?: string[] | null }).trash_other_disk ?? null);
              refresh();
            }
          }}
        >
          <Plus size={16} /> {t("Add")}
        </button>
        {form.mode === "in_place" && (
          <p className="small muted">{t("In place: the folder must exist already; the app only reads it (it may be read-only). Notes, subtitles and found covers are kept in the app's data folder, and Remove only hides an item.")}</p>
        )}
      </section>
      {libs && !libs.some((l) => l.is_dump) && (
        <section className="panel" id="add-dump">
          <div className="panel-title">{t("Dump")}</div>
          <p className="muted small">
            {libs.some((l) => !l.is_dump && l.mode !== "in_place")
              ? t("This install has no Dump yet (its libraries were all in place). The Dump is the inbox new files are filed from into the managed libraries.")
              : t("There is no Dump: every library keeps its files in place. A Dump is useful once a managed library exists.")}
          </p>
          <label className="field">
            <span>{t("Dump folder")}</span>
            <input className="wide" value={dumpPath} onChange={(e) => setDumpPath(e.target.value)} />
          </label>
          <label className="field">
            <span>{t("Trash folder")}</span>
            <input className="wide" value={trashPath} onChange={(e) => setDumpTrash(e.target.value)} />
          </label>
          <p className="muted small">{t("Removed files of the managed libraries go to this trash folder. Keep it on the same disk as the Dump and the managed libraries: a move to the trash is then a rename, not a copy.")}</p>
          <button className="btn" disabled={!dumpPath.trim() || !trashPath.trim()} onClick={() => void addDump()}>
            <Plus size={16} /> {t("Add a Dump")}
          </button>
        </section>
      )}
      {trashWarning && trashWarning.length > 0 && (
        <div className="alert alert-warn small" data-testid="trash-other-disk">
          {t("The trash folder is on another disk than {names}: moving their files to the trash copies them (slower) instead of a rename. Choose a trash folder on that disk in Admin → Files and disks → Trash.", { names: trashWarning.join(", ") })}
        </div>
      )}
      {s && libs?.some((l) => l.mode === "in_place") && (
        <section className="panel" id="in-place">
          <div className="panel-title">{t("In-place libraries")}</div>
          <p className="muted small">{t("An in-place library is only read: nothing in its folder is created, renamed, moved or deleted. Changes made outside the app are noticed by change events where the file system delivers them; elsewhere (network shares, FUSE mounts) by a light listing on a schedule and at night. “Scan now” checks a library at once.")}</p>
          <NumberSetting
            {...reg("in_place_check_hours")}
            value={s.in_place_check_hours}
            suffix={t("hours")}
            onSave={(v) => save({ in_place_check_hours: v })}
          />
        </section>
      )}
      {moving && <MoveDialog lib={moving} onClose={() => setMoving(null)} />}
      {accepting && (
        <Confirm
          title={t("Is the folder of “{name}” right as it is?", { name: accepting.name })}
          text={t("Only when you emptied or replaced this folder yourself: the files known until now are marked missing and the folder is read as it is. If its disk is only not connected, connect it instead.")}
          confirmLabel="The folder is right as it is"
          danger
          onConfirm={() => run(() => api.post(`/admin/libraries/${accepting.id}/accept-folder`), t("Scanning"))}
          onClose={() => setAccepting(null)}
        />
      )}
      {removing && (
        <Confirm
          title={t("Remove library “{name}”?", { name: removing.name })}
          text={
            <>
              <p>{t("What goes, for every user: everything this library shows, with how far it was read, listened to and watched, the statuses, the places on shelves, in favourites and in the queue, the variant covers (the images stay on disk, but a library added again does not show them) and the corrections that are not written in the files.")}</p>
              <p>{t("What stays: files on disk are NOT deleted. Your notes return to their items when you add the folder again. The year's goal and the reading statistics keep what was read, and imported highlights stay.")}</p>
            </>
          }
          confirmLabel="Remove from app"
          danger
          onConfirm={() => run(() => api.del(`/admin/libraries/${removing.id}`), t("Removed"))}
          onClose={() => setRemoving(null)}
        />
      )}
    </>
  );
}

function LibraryRow({
  lib,
  first,
  last,
  onMove,
  onSave,
  onRemove,
  onRelocate,
  moveBlockedBy,
}: {
  lib: AdminLibrary;
  first: boolean;
  last: boolean;
  onMove: (dir: -1 | 1) => void;
  /** resolves true when it was stored */
  onSave: (p: Partial<AdminLibrary>) => Promise<boolean>;
  onRemove: () => void;
  onRelocate: () => void;
  /** another library's move is open (one move at a time): its name */
  moveBlockedBy?: string | null;
}) {
  // only what was typed here: a name or a path changed since (another tab, a finished move) is shown and never sent back
  const [draft, setDraft] = useState<Partial<Pick<AdminLibrary, "name" | "path">>>({});
  const changed = changedFields(draft, lib);
  return (
    <div className={cx("lib-row", !lib.exists && "has-error", !lib.enabled && "lib-off")}>
      {!lib.is_dump && (
        <input
          type="checkbox"
          role="switch"
          className="switch"
          checked={lib.enabled}
          onChange={(e) => onSave({ enabled: e.target.checked })}
          aria-label={lib.enabled ? t("Switched on") : t("Switched off")}
          title={lib.enabled ? t("Switched on — click to hide this library and stop scanning it") : t("Switched off — hidden and not scanned; click to show it again")}
        />
      )}
      <span className="lib-kind-icon muted" aria-hidden="true">
        <LibraryIcon kind={lib.is_dump ? "dump" : lib.kind} size={16} />
      </span>
      <input value={draft.name ?? lib.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} aria-label={t("Name")} className="lib-name" />
      <input
        value={draft.path ?? lib.path}
        onChange={(e) => setDraft({ ...draft, path: e.target.value })}
        aria-label={t("Path")}
        className="grow"
        disabled={lib.moving}
        title={t("Changing the path here only points the library elsewhere; to move its files use “Move to another folder / disk”.")}
      />
      {lib.is_dump ? (
        <span className="fmt">Dump</span>
      ) : (
        <select
          value={lib.kind}
          onChange={(e) => onSave({ kind: e.target.value as AdminLibrary["kind"] })}
          aria-label={t("Type")}
          title={t("Manga: right-to-left reading")}
        >
          <option value="comic">{t("Comics")}</option>
          <option value="manga">{t("Manga")}</option>
          <option value="artbook">{t("Artbooks")}</option>
          <option value="book">{t("Books")}</option>
          <option value="audiobook">{t("Audiobooks")}</option>
          <option value="video">{t("Videos")}</option>
          <option value="magazine">{t("Magazines")}</option>
          <option value="podcast">{t("Podcasts")}</option>
          <option value="article">{t("Articles")}</option>
          <option value="watch_later">{t("YouTube (experimental)")}</option>
        </select>
      )}
      <span className="muted small nowrap">
        {lib.kind === "audiobook" && !lib.is_dump
          ? tn(lib.comic_count, "{n} audiobook", "{n} audiobooks")
          : lib.kind === "video" && !lib.is_dump
            ? tn(lib.comic_count, "{n} course", "{n} courses")
            : lib.kind === "podcast" && !lib.is_dump
              ? tn(lib.comic_count, "{n} podcast", "{n} podcasts")
              : lib.kind === "article" && !lib.is_dump
                ? tn(lib.comic_count, "{n} article", "{n} articles")
                : lib.kind === "watch_later" && !lib.is_dump
                  ? tn(lib.comic_count, "{n} video", "{n} videos")
                  : tn(lib.comic_count, "1 file in the library", "{n} files in the library")}
      </span>
      {!lib.exists && lib.disk !== "away" && <span className="warn-text small">{t("folder does not exist")}</span>}
      {!lib.enabled && <span className="muted small nowrap">{t("switched off")}</span>}
      {!lib.is_dump && (
        <span className="row">
          <button className="btn btn-small btn-ghost" disabled={first} onClick={() => onMove(-1)} aria-label={t("Move up")} title={t("Move up")}>
            <ChevronUp size={14} />
          </button>
          <button className="btn btn-small btn-ghost" disabled={last} onClick={() => onMove(1)} aria-label={t("Move down")} title={t("Move down")}>
            <ChevronDown size={14} />
          </button>
        </span>
      )}
      <button
        className="btn btn-small"
        onClick={onRelocate}
        disabled={lib.moving || !!moveBlockedBy || lib.mode === "in_place"}
        aria-label={t("Move to another folder / disk")}
        title={
          lib.mode === "in_place"
            ? t("An in-place library is not moved by the app: move its folder yourself, then change its path here")
            : lib.moving
              ? t("A move of this library is not finished: see below")
              : moveBlockedBy
                ? t("Library “{name}” is being moved; one move at a time", { name: moveBlockedBy })
                : t("Move to another folder / disk")
        }
      >
        <ArrowRight size={14} />
      </button>
      <button
        className="btn btn-small"
        disabled={isEmpty(changed)}
        onClick={async () => {
          if (await onSave(changed)) setDraft({});
        }}
        aria-label={t("Save")}
      >
        <Save size={14} />
      </button>
      {!lib.is_dump && (
        <button className="btn btn-small btn-danger-ghost" onClick={onRemove} aria-label={t("Remove")}>
          <Trash2 size={14} />
        </button>
      )}
    </div>
  );
}

/** Under a library row: its disk is not there, or none of its files is (backend services/library_disk.py). */
function LibraryDiskLine({ disk, onAccept }: { disk: "away" | "no_files"; onAccept: () => void }) {
  return (
    <div className="alert alert-warn small row gap-s wrap center-v" data-testid="library-disk">
      <span className="grow">
        {disk === "away"
          ? t("The disk of this library is not there: its folder is missing, or holds none of the library's files. Nothing is written to it until the disk is back.")
          : t("None of the files known in this library is in its folder, so scans leave it alone.")}
      </span>
      <button className="btn btn-small" onClick={onAccept}>
        {t("The folder is right as it is")}
      </button>
    </div>
  );
}

/** Under a library row: how the app treats its files and, in place, how outside changes are noticed. */
function LibraryModeLine({ lib, onSave, onScan }: { lib: AdminLibrary; onSave: (p: Partial<AdminLibrary>) => void; onScan: () => void }) {
  const inPlace = lib.mode === "in_place";
  const how = detectionText(lib.detection);
  return (
    <div className="lib-mode row gap-s wrap center-v small">
      <label className="row gap-s center-v">
        <span className="muted">{t("Files")}</span>
        <select value={lib.mode ?? "managed"} onChange={(e) => onSave({ mode: e.target.value as AdminLibrary["mode"] })} aria-label={t("How the app treats the files of {name}", { name: lib.name })}
                disabled={ALWAYS_MANAGED.includes(lib.kind)}
                title={lib.kind === "article" ? t("An Articles library is always managed: the app writes every article it saves into it")
                  : lib.kind === "watch_later" ? t("A YouTube library is always managed: the app writes every video it downloads into it") : undefined}>
          <option value="managed">{t("Organised by the app")}</option>
          {(!ALWAYS_MANAGED.includes(lib.kind) || inPlace) && <option value="in_place">{t("Left in place")}</option>}
        </select>
      </label>
      {inPlace && (
        <>
          <label className="row gap-s center-v">
            <span className="muted">{t("Changes")}</span>
            <select value={lib.change_detection ?? "auto"} onChange={(e) => onSave({ change_detection: e.target.value as AdminLibrary["change_detection"] })} aria-label={t("How changes in {name} are noticed", { name: lib.name })}>
              {DETECTION_SETTINGS.map((v) => <option key={v} value={v}>{t(DETECTION_LABELS[v])}</option>)}
            </select>
          </label>
          <span className="muted lib-detection">{how.text && t(how.text, how.params)}</span>
          <button className="btn btn-small" onClick={onScan} disabled={!lib.enabled} title={t("Look for new, changed and removed files now (a listing; only new or changed files are read)")}>
            <RefreshCw size={14} /> {t("Scan now")}
          </button>
          <span className="muted">{t(IN_PLACE_REASON.move)}</span>
        </>
      )}
    </div>
  );
}

type Templates = Pick<Settings, "folder_template" | "folder_template_book" | "folder_template_book_single" | "file_template_comic" | "file_template_manga" | "issue_padding">;

function Naming() {
  const { settings: s, save } = useSettings();
  const [draft, setDraft] = useState<Partial<Templates>>({});
  if (!s) return <div className="page-loading" />;
  const form = { ...s, ...draft };
  const changed = changedFields(draft, s);
  const set = (k: keyof Templates) => (e: { target: { value: string } }) => setDraft({ ...draft, [k]: k === "issue_padding" ? Number(e.target.value) : e.target.value });

  return (
    <>
      <section className="panel">
        <div className="panel-title">{t("Organizing templates (Dump → library)")}</div>
        <Toggle
          {...reg("rename_files")}
          checked={s.rename_files}
          onChange={(v) => save({ rename_files: v })}
        />
        <p className="muted small">
          {t("Available fields")}: <code>{"{publisher}"}</code> <code>{"{series}"}</code> <code>{"{number}"}</code> (#001, Vol. 01) <code>{"{format}"}</code> (TPB,
          Omnibus, One-Shot; {t("empty for issues")}) <code>{"{year}"}</code> <code>{"{title}"}</code>. {t("Empty brackets are removed.")}
        </p>
        <label className="field" id="set-folder_template">
          <span>{t("Folders")}</span>
          <input value={form.folder_template} onChange={set("folder_template")} />
        </label>
        {/* 0.70: books by author, not publisher (services/book_folders.py) */}
        <label className="field" id="set-folder_template_book">
          <span>{t("Folders — books in a cycle")}</span>
          <input value={form.folder_template_book} onChange={set("folder_template_book")} />
        </label>
        <label className="field" id="set-folder_template_book_single">
          <span>{t("Folders — books without a cycle")}</span>
          <input value={form.folder_template_book_single} onChange={set("folder_template_book_single")} />
        </label>
        <p className="muted small">
          {t("Books libraries")}: <code>{"{author}"}</code> ({t("the first author; “Unknown Author” when none")}) <code>{"{series}"}</code> ({t("the cycle")}) <code>{"{title}"}</code> <code>{"{year}"}</code>{" "}
          <code>{"{publisher}"}</code>. {t("A book keeps its other formats and attachments in its folder. Tools → Tidy up folders moves books filed before.")}
        </p>
        <label className="field" id="set-file_template_comic">
          <span>{t("File name — comics")}</span>
          <input value={form.file_template_comic} onChange={set("file_template_comic")} disabled={!s.rename_files} />
        </label>
        <label className="field" id="set-file_template_manga">
          <span>{t("File name — manga")}</span>
          <input value={form.file_template_manga} onChange={set("file_template_manga")} disabled={!s.rename_files} />
        </label>
        <label className="field" id="set-issue_padding">
          <span>{t("Issue number digits")}</span>
          <select value={String(form.issue_padding)} onChange={set("issue_padding")}>
            <option value="1">#1</option>
            <option value="2">#01</option>
            <option value="3">#001</option>
            <option value="4">#0001</option>
          </select>
        </label>
        <div className="muted small">
          {t("Example")}:{" "}
          <code>
            {s.rename_files
              ? "Comics/Marvel/The Amazing Spider-Man/The Amazing Spider-Man #001 (2018).cbz"
              : "Comics/Marvel/The Amazing Spider-Man/Amazing Spider-Man 001 (2018) (Digital).cbz"}
          </code>
        </div>
        <button
          className="btn btn-primary mt"
          disabled={isEmpty(changed)}
          onClick={async () => {
            if (await save(changed)) setDraft({});
          }}
        >
          <Save size={16} /> {t("Save templates")}
        </button>
      </section>
      <section className="panel" id="set-manga_publishers">
        <div className="panel-title">{t("Manga publishers")}</div>
        <p className="muted small">{t("Files from these publishers are proposed for the manga library, like the ones from the Dump/Manga folder and from publishers the app knows for manga only. One publisher per line.")}</p>
        <ListText label={t("Manga publishers")} value={s.manga_publishers} rows={8} onSave={(manga_publishers) => save({ manga_publishers })} />
      </section>
    </>
  );
}

/** What the server fetches from the internet for you: saved pages, and videos from YouTube (EXPERIMENTAL). */
function Saving() {
  const { settings: s, save } = useSettings();
  if (!s) return <div className="page-loading" />;
  return (
    <>
      <Toggle {...reg("article_fetch")} checked={s.article_fetch !== false} onChange={(v) => save({ article_fetch: v })} />
      <div className="settings-subtitle">{t("YouTube (experimental)")}</div>
      <WatchLaterSettings s={s} save={save} />
    </>
  );
}

const NAMING_HOLDS = ["set-rename_files", "set-folder_template", "set-folder_template_book", "set-folder_template_book_single", "set-file_template_comic", "set-file_template_manga", "set-issue_padding", "set-manga_publishers"];

export default function LibrariesSection() {
  return (
    <div className="settings">
      <Libraries />
      <Fold id="naming" label={t("Folder and file names")} holds={NAMING_HOLDS}>
        <Naming />
      </Fold>
      <Fold id="fold-book-types" label={t("Book types")} holds={["book-types"]}>
        <BookTypesPanel />
      </Fold>
      <Fold id="fold-video" label={t("Video courses")} holds={["video-categories", "video-covers", "whisper"]}>
        <VideoCategoriesPanel />
        <VideoCoversPanel />
        <WhisperPanel />
      </Fold>
      <Fold id="saving" label={t("Articles and YouTube")}>
        <Saving />
      </Fold>
    </div>
  );
}
