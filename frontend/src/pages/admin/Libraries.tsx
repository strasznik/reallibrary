// Admin -> Libraries (moved out of pages/AdminPage.tsx in 0.90, a chunk loaded on first use): the libraries, book
// types, video categories, covers and subtitles, and Naming ("#naming", the old /admin/naming).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, ChevronDown, ChevronUp, Plus, Save, Trash2 } from "lucide-react";
import LibraryIcon from "../../components/LibraryIcon";
import { useEffect, useState } from "react";
import { NavLink } from "react-router";
import { api, type AdminLibrary, type Settings } from "../../api";
import { Confirm } from "../../components/Modal";
import { useRun } from "../../components/Toast";
import { t, tn } from "../../i18n";
import { cx } from "../../util";
import { NumberSetting, reg, Toggle, useSettings } from "../../components/SettingControls";
import BookTypesPanel from "../../components/BookTypesPanel";
import VideoCategoriesPanel from "../../components/VideoCategoriesPanel";
import WhisperPanel from "../../components/WhisperPanel";
import VideoCoversPanel from "../../components/VideoCoversPanel";
import { MoveDialog, MovePanel, useLibraryMoves } from "../../components/LibraryMovePanel";
import { otherOpenMove } from "../../libraryMove";

// --- libraries ----------------------------------------------------------------------

function Libraries() {
  const qc = useQueryClient();
  const runRequest = useRun();
  const { settings: s, save } = useSettings();
  const { data: libs } = useQuery({ queryKey: ["admin-libraries"], queryFn: () => api.get<AdminLibrary[]>("/admin/libraries") });
  const [form, setForm] = useState({ name: "", path: "/library/", kind: "comic" });
  const [removing, setRemoving] = useState<AdminLibrary | null>(null);
  const [moving, setMoving] = useState<AdminLibrary | null>(null);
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
    <div className="settings">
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
                {libMoves.map((m) => (
                  <MovePanel key={m.id} move={m} />
                ))}
              </div>
            );
          })}
        </div>
      </section>
      <section className="panel">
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
            <span>{t("Type")}</span>
            <select value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}>
              <option value="comic">{t("Comics")}</option>
              <option value="manga">{t("Manga")}</option>
              <option value="artbook">{t("Artbooks")}</option>
              <option value="book">{t("Books")}</option>
              <option value="audiobook">{t("Audiobooks")}</option>
              <option value="video">{t("Videos")}</option>
              <option value="magazine">{t("Magazines")}</option>
              <option value="podcast">{t("Podcasts")}</option>
            </select>
          </label>
        </div>
        <p className="small muted" id="podcasts">
          {t("Podcasts are optional: add a library of the type Podcasts to use them. One folder = one podcast; its audio and video files are the episodes. The app downloads nothing: you put the files in (the folder, Dump/Podcasts, or “Add episodes” on a podcast's page).")}
        </p>
        <button
          className="btn btn-primary"
          disabled={!form.name || !form.path}
          onClick={() => run(() => api.post("/admin/libraries", form), t("Library added — scanning"))}
        >
          <Plus size={16} /> {t("Add")}
        </button>
      </section>
      {s && (
        <section className="panel" id="trash">
          <div className="panel-title">{t("Trash")}</div>
          <p className="muted small">
            {t("Removed files go here first and stay until you delete them or empty the trash. An optional retention period deletes them on its own.")}{" "}
            <NavLink to="/trash">{t("Open the trash")}</NavLink>
          </p>
          <label className="field" id="set-trash_path">
            <span>{t("Trash folder")}</span>
            <input className="wide" defaultValue={s.trash_path} onBlur={(e) => e.target.value !== s.trash_path && save({ trash_path: e.target.value })} />
          </label>
          {/* 0.74: the same setting as Settings -> Basic -> Trash */}
          <NumberSetting
            {...reg("trash_retention_days", "libraries")}
            value={s.trash_retention_days}
            suffix={t("days")}
            onSave={(v) => save({ trash_retention_days: v })}
          />
        </section>
      )}
      {moving && <MoveDialog lib={moving} onClose={() => setMoving(null)} />}
      {removing && (
        <Confirm
          title={t("Remove library “{name}”?", { name: removing.name })}
          text={t("The library disappears from the app together with reading progress of its comics. Files on disk are NOT deleted.")}
          confirmLabel="Remove from app"
          danger
          onConfirm={() => run(() => api.del(`/admin/libraries/${removing.id}`), t("Removed"))}
          onClose={() => setRemoving(null)}
        />
      )}
    </div>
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
  onSave: (p: Partial<AdminLibrary>) => void;
  onRemove: () => void;
  onRelocate: () => void;
  /** another library's move is open (one move at a time): its name */
  moveBlockedBy?: string | null;
}) {
  const [name, setName] = useState(lib.name);
  const [path, setPath] = useState(lib.path);
  const dirty = name !== lib.name || path !== lib.path;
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
      <input value={name} onChange={(e) => setName(e.target.value)} aria-label={t("Name")} className="lib-name" />
      <input
        value={path}
        onChange={(e) => setPath(e.target.value)}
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
        </select>
      )}
      <span className="muted small nowrap">
        {lib.kind === "audiobook" && !lib.is_dump
          ? tn(lib.comic_count, "{n} audiobook", "{n} audiobooks")
          : lib.kind === "video" && !lib.is_dump
            ? tn(lib.comic_count, "{n} course", "{n} courses")
            : lib.kind === "podcast" && !lib.is_dump
              ? tn(lib.comic_count, "{n} podcast", "{n} podcasts")
              : tn(lib.comic_count, "1 file in the library", "{n} files in the library")}
      </span>
      {!lib.exists && <span className="warn-text small">{t("folder does not exist")}</span>}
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
        disabled={lib.moving || !!moveBlockedBy}
        aria-label={t("Move to another folder / disk")}
        title={
          lib.moving
            ? t("A move of this library is not finished: see below")
            : moveBlockedBy
              ? t("Library “{name}” is being moved; one move at a time", { name: moveBlockedBy })
              : t("Move to another folder / disk")
        }
      >
        <ArrowRight size={14} />
      </button>
      <button className="btn btn-small" disabled={!dirty} onClick={() => onSave({ name, path })} aria-label={t("Save")}>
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

function Naming() {
  const { settings: s, save } = useSettings();
  const [form, setForm] = useState<Partial<Settings> | null>(null);
  useEffect(() => {
    if (s && !form) setForm(s);
  }, [s, form]);
  if (!s || !form) return <div className="page-loading" />;
  const set = (k: keyof Settings) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });

  return (
    <div className="settings">
      <section className="panel">
        <div className="panel-title">{t("Organizing templates (Dump → library)")}</div>
        <Toggle
          {...reg("rename_files", "libraries")}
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
          onClick={() =>
            save({
              folder_template: form.folder_template,
              folder_template_book: form.folder_template_book,
              folder_template_book_single: form.folder_template_book_single,
              file_template_comic: form.file_template_comic,
              file_template_manga: form.file_template_manga,
              issue_padding: Number(form.issue_padding),
            })
          }
        >
          <Save size={16} /> {t("Save templates")}
        </button>
      </section>
      <section className="panel" id="set-manga_publishers">
        <div className="panel-title">{t("Manga publishers")}</div>
        <p className="muted small">{t("Files from these publishers (and from the Dump/Manga folder) are proposed for the manga library. One publisher per line.")}</p>
        <textarea
          rows={8}
          defaultValue={s.manga_publishers.join("\n")}
          onBlur={(e) =>
            save({
              manga_publishers: e.target.value
                .split("\n")
                .map((x) => x.trim())
                .filter(Boolean),
            })
          }
        />
      </section>
    </div>
  );
}

/** /admin/libraries: the libraries, then the book and video panels, then Naming ("#naming"). */
export default function LibrariesSection() {
  return (
    <>
      <Libraries />
      <BookTypesPanel />
      <VideoCategoriesPanel />
      <VideoCoversPanel />
      <WhisperPanel />
      <div id="naming" className="admin-section">
        <Naming />
      </div>
    </>
  );
}
