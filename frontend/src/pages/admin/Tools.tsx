// Admin -> Tools (moved out of pages/AdminPage.tsx in 0.90, a chunk loaded on first use): every one-off action in
// four groups (adminMenu.TOOL_GROUPS) with the panels they hold.
import { createBatcher, queuedText } from "../../queuedToasts";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { NavLink } from "react-router";
import { api, serverText, type BooksOutside, type DetectedLanguages, type Library } from "../../api";
import type { UpdateTask } from "./shared";
import SeriesFixes from "../../components/SeriesFixes";
import Corrections from "../../components/Corrections";
import SeriesRuns from "../../components/SeriesRuns";
import TagCleanupPanel from "../../components/TagCleanupPanel";
import TidySeriesNames from "../../components/TidySeriesNames";
import MixedRuns from "../../components/MixedRuns";
import AuthorsToMerge from "../../components/AuthorsToMerge";
import BookNames from "../../components/BookNames";
import PublisherNames from "../../components/PublisherNames";
import BookAuthorNames from "../../components/BookAuthorNames";
import BookFileRenames from "../../components/BookFileRenames";
import SeriesDescriptionsPanel from "../../components/SeriesDescriptionsPanel";
import FoldedList from "../../components/FoldedList";
import { LoadError } from "../../components/LoadError";
import { Confirm } from "../../components/Modal";
import { useRun, useToast } from "../../components/Toast";
import { chosen, EVERYTHING, isPicked, known, NOTHING, request, toggle, type Convertible, type Picked } from "../../convertPick";
import { t, tn } from "../../i18n";
import { createLatest } from "../../latest";
import { bytes, dateTime, languageLabel } from "../../util";
import { TOOL_GROUPS } from "../../adminMenu";

// --- naming ---------------------------------------------------------------------------

interface TidyItem {
  comic_id: number;
  library: string;
  from: string;
  to: string;
  rename?: boolean; // the file also gets a new name (a book file named after its book)
  along?: string[]; // the metadata.opf and cover.jpg that go with the book
  stay?: string[]; // the same files when they stay in the old folder
}

/** Library files into the folders the template gives today (a publisher learned later, a merged publisher, a
 *  renamed series): a preview first, then a job that moves them with their sidecars. */
function TidyFolders() {
  const run = useRun();
  const toast = useToast();
  const { data: libraries } = useQuery({ queryKey: ["libraries"], queryFn: () => api.get<Library[]>("/libraries") });
  const [libraryId, setLibraryId] = useState("");
  // of the library it was made for: that one is moved, whatever the list above says by then
  const [preview, setPreview] = useState<{ libraryId: string; count: number; items: TidyItem[] } | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [previews] = useState(createLatest);
  const load = async () => {
    const newest = previews.ask();
    setBusy(true);
    await run(async () => {
      const found = await api.get<{ count: number; items: TidyItem[] }>(`/admin/reorganize${libraryId ? `?library_id=${libraryId}` : ""}`);
      if (newest()) setPreview({ ...found, libraryId });
    });
    if (newest()) setBusy(false);
  };
  const choose = (id: string) => {
    previews.forget(); // a list still being made is of the library before
    setLibraryId(id);
    setPreview(null);
    setBusy(false);
  };
  return (
    <div className="settings">
      <section className="panel">
        <div className="panel-title">{t("Tidy up folders")}</div>
        <p className="muted small">
          {t("Puts library files where the folder template (Libraries → Naming) says, e.g. comics still in “Unknown Publisher” whose publisher is known now, or files of a merged publisher. Book files also get the book's name (“Title.epub”, “Cycle 02 - Title.epub”, one name for all formats of a book); other file names stay. Sidecars move along; folders left empty go. Nothing moves before you confirm; every rename can be undone.")}
        </p>
        <div className="row gap-s wrap center-v">
          <select value={libraryId} onChange={(e) => choose(e.target.value)}>
            <option value="">{t("All libraries")}</option>
            {(libraries ?? [])
              .filter((l) => !l.is_dump)
              .map((l) => (
                <option key={l.id} value={String(l.id)}>
                  {l.name}
                </option>
              ))}
          </select>
          <button className="btn" onClick={load} disabled={busy}>
            {t("Show what would move")}
          </button>
          {preview && preview.count > 0 && (
            <button className="btn btn-primary" onClick={() => setConfirming(true)}>
              {tn(preview.count, "Move 1 file", "Move {n} files")}
            </button>
          )}
        </div>
        {preview && (
          <div className="mt">
            {preview.count === 0 ? (
              <div className="muted">{t("Every file is where the template says.")}</div>
            ) : (
              <FoldedList id="tidy-folders" defaultOpen count={preview.count}>
                <div className="table-wrap">
                  <table className="table small">
                    <thead>
                      <tr>
                        <th>{t("Now")}</th>
                        <th>{t("Moves to")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {preview.items.map((i) => (
                        <tr key={i.comic_id}>
                          <td className="break">{i.from}</td>
                          <td className="break">
                            {i.to}
                            {i.rename && <div className="muted small">{t("New file name")}</div>}
                            {i.along && <div className="muted small">{t("With it: {files}", { files: i.along.join(", ") })}</div>}
                            {i.stay && (
                              <div className="muted small">
                                {t("Stays in the old folder, because one of the two folders holds other files too: {files}", { files: i.stay.join(", ") })}
                              </div>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  {preview.count > preview.items.length && (
                    <div className="muted small">{t("…and {n} more", { n: preview.count - preview.items.length })}</div>
                  )}
                </div>
              </FoldedList>
            )}
          </div>
        )}
        {confirming && preview && (
          <Confirm
            title={tn(preview.count, "Move 1 file?", "Move {n} files?")}
            text={t("The files move into the folders shown and get the names shown, with their sidecars; reading progress and metadata stay. It runs as a job (progress in the jobs panel).")}
            confirmLabel="Move files"
            onConfirm={async () => {
              await api.post("/admin/reorganize", { library_id: preview.libraryId ? Number(preview.libraryId) : null });
              toast(t("Tidying up — progress in the jobs panel."), "success");
              setPreview(null);
            }}
            onClose={() => setConfirming(false)}
          />
        )}
        <BookFileRenames />
      </section>
    </div>
  );
}

interface ConvertibleComic {
  id: number;
  file_name: string;
  size: number;
  library: string;
  error: string | null;
}

/** The files themselves, loaded when the fold is opened. */
function ConvertList({ picked, onPick }: { picked: Picked; onPick: (change: (p: Picked) => Picked) => void }) {
  const { data: files, error, refetch, isFetching } = useQuery({
    queryKey: ["convertible", "files"],
    queryFn: () => api.get<ConvertibleComic[]>("/admin/convertible"),
  });
  useEffect(() => {
    if (files) onPick((p) => known(p, files));
  }, [files, onPick]);
  if (!files) return error ? <LoadError error={error} onRetry={refetch} busy={isFetching} /> : <div className="page-loading" />;
  const click = (f: ConvertibleComic) => onPick((p) => toggle(p, f));
  return (
    <div className="table-wrap">
      <table className="table">
        <thead>
          <tr>
            <th />
            <th>{t("File")}</th>
            <th>{t("Library")}</th>
            <th>{t("Size")}</th>
          </tr>
        </thead>
        <tbody>
          {files.map((f) => (
            <tr key={f.id} onClick={() => click(f)} className="clickable">
              <td>
                <input type="checkbox" checked={isPicked(picked, f.id)} onChange={() => click(f)} onClick={(e) => e.stopPropagation()} />
              </td>
              <td className="break col-title">
                <a href={`/comic/${f.id}`} onClick={(e) => e.stopPropagation()}>
                  {f.file_name}
                </a>
                {f.error && <div className="warn-text small">{f.error}</div>}
              </td>
              <td className="nowrap">{f.library}</td>
              <td className="nowrap">{bytes(f.size)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ConvertCbr() {
  const qc = useQueryClient();
  const toast = useToast();
  const { data: all, error, refetch, isFetching } = useQuery({
    queryKey: ["convertible", "count"],
    queryFn: () => api.get<Convertible>("/admin/convertible/count"),
  });
  const [picked, setPicked] = useState(NOTHING);
  const [confirming, setConfirming] = useState(false);
  const { count, size } = all ? chosen(picked, all) : { count: 0, size: 0 };
  // called from Confirm, which reports a failure and keeps the dialog open
  const convert = async () => {
    await api.post("/admin/convert-cbz", request(picked, all!));
    toast(t("Converting {n} file(s) — progress in the jobs panel", { n: count }), "success");
    setPicked(NOTHING);
    setTimeout(() => qc.invalidateQueries({ queryKey: ["convertible"] }), 3000);
  };

  return (
    <div className="settings">
      <section className="panel">
        <div className="panel-title">{t("CBR, CB7 and CBT files")}</div>
        <p className="muted small">
          {t("Why convert: CBZ is a plain ZIP. Every reader app opens it, a single page can be read without unpacking the whole file, and the metadata (ComicInfo.xml) can be written into it. RAR and 7z cannot be written to, and \"solid\" archives have to be unpacked from the start to reach any page, which is slow on hard drives.")}
        </p>
        <p className="muted small">
          {t("The images are copied 1:1 (no quality loss). The original goes to the trash, where it stays until you delete it; the comic keeps its reading progress and metadata. Nothing is converted until you choose files and confirm.")}
        </p>
        {!all ? (
          error ? <LoadError error={error} onRetry={refetch} busy={isFetching} /> : <div className="page-loading" />
        ) : !all.count ? (
          <p className="strong">{t("No CBR, CB7 or CBT files in the libraries.")}</p>
        ) : (
          <>
            <div className="row gap-s wrap mb">
              <button className="btn btn-small" onClick={() => setPicked(EVERYTHING)}>
                {t("Select all ({n})", { n: all.count })}
              </button>
              <button className="btn btn-small" disabled={!count} onClick={() => setPicked(NOTHING)}>
                {t("Clear selection")}
              </button>
              <span className="grow" />
              <button className="btn btn-primary" disabled={!count} onClick={() => setConfirming(true)}>
                {t("Convert {n} to CBZ", { n: count })} {count > 0 && <span className="muted">· {bytes(size)}</span>}
              </button>
            </div>
            {/* folded: a library can have thousands of these, the buttons above work without the list */}
            <FoldedList id="convert" count={all.count} summary={t("Show the files ({n} · {size})", { n: all.count, size: bytes(all.size) })}>
              <ConvertList picked={picked} onPick={setPicked} />
            </FoldedList>
          </>
        )}
      </section>
      {confirming && (
        <Confirm
          title={t("Convert {n} file(s) to CBZ?", { n: count })}
          text={t("A CBZ copy of each file is made next to it ({size} in total, so that much free space is needed), then the original moves to the trash. Runs in the background.", { size: bytes(size) })}
          confirmLabel="Convert"
          onConfirm={convert}
          onClose={() => setConfirming(false)}
        />
      )}
    </div>
  );
}

// --- tools (0.74) ---------------------------------------------------------------------------------

/** 0.74: every one-off action in one place, grouped by real use (adminMenu.TOOL_GROUPS): the job buttons, then
 *  the panels of the group. The comic descriptions and the gaps after an update stay in "Gaps after updates" (their
 *  results wait for review there, where the app's notice leads), linked from "Filling in"; the unreadable files stay in
 *  Diagnostics (the badge in the sidebar leads there), linked from "Repairs". */
export default function Tools() {
  const toast = useToast();
  const run = useRun();
  const { data: badges } = useQuery({ queryKey: ["upgrades"], queryFn: () => api.get<UpdateTask[]>("/admin/upgrades") });
  const gaps = (badges ?? []).filter((x) => x.count > 0 || x.proposals > 0).length;
  // 0.77: several jobs started in a row give one toast with their names (queuedToasts.ts)
  const [announce] = useState(() => createBatcher(1200, (names) => toast(queuedText(names, t))));
  const start = async (type: string, label: string) => {
    if (await run(() => api.post("/jobs", { type }))) announce(t(label));
  };
  const panels: Record<string, ReactNode> = {
    convert: (
      <div id="convert" className="admin-section">
        <ConvertCbr />
      </div>
    ),
    corrections: <Corrections />,
    "tag-cleanup": (
      <div id="tag-cleanup" className="admin-section">
        <TagCleanupPanel />
      </div>
    ),
    "tidy-folders": (
      <div id="tidy-folders" className="admin-section">
        <TidyFolders />
      </div>
    ),
    "series-names": <TidySeriesNames />,
    "series-fixes": <SeriesFixes />,
    "series-runs": <SeriesRuns />,
    "mixed-runs": <MixedRuns />,
    "authors-to-merge": <AuthorsToMerge />,
    "book-names": <BookNames />,
    "publisher-names": <PublisherNames />,
    "book-authors": <BookAuthorNames />,
    "fill-links": (
      <section className="panel" id="fill-links">
        <div className="panel-title">{t("Gaps after updates")}</div>
        <p className="muted small">
          {t("Data a new version can fill in for comics imported earlier, and the comic descriptions to fill in from ComicVine or the AI; what they find waits for your review there.")}
        </p>
        <NavLink className="btn btn-small" to="/admin/updates">
          {gaps ? t("Open ({n} to do)", { n: gaps }) : t("Open")} <ArrowRight size={14} />
        </NavLink>
      </section>
    ),
    "series-descriptions": <SeriesDescriptionsPanel />,
    missing: <MissingFilesPanel />,
    cleanup: <DiskCleanup />,
    "db-cleanup": <DbCleanupPanel />,
    "books-outside": <BooksOutsideBooks />,
    languages: <DetectedLanguagesPanel />,
  };
  return (
    <div className="settings tools">
      <section className="panel">
        <div className="panel-title">{t("Tools")}</div>
        <p className="muted small">{t("Actions you start once, when you need them. Each runs as a job (progress in the jobs panel, results in Jobs); nothing changes your files before you confirm.")}</p>
        <nav className="settings-nav" aria-label={t("Sections")}>
          {TOOL_GROUPS.map((g) => (
            <a key={g.id} href={`#${g.id}`} className="chip">
              {t(g.label)}
            </a>
          ))}
        </nav>
      </section>
      {TOOL_GROUPS.map((g) => (
        <div key={g.id} id={g.id} className="tools-group admin-section">
          <h2 className="tools-heading">{t(g.label)}</h2>
          {g.jobs.length > 0 && (
            <section className="panel">
              <div className="job-buttons">
                {g.jobs.map((j) => (
                  <button key={j.type} id={j.type === "write_comicinfo" ? "comicinfo" : `tool-${j.type}`} className="job-button" onClick={() => start(j.type, j.label)}>
                    <span className="strong">{t(j.label)}</span>
                    <span className="muted small">{t(j.hint)}</span>
                  </button>
                ))}
              </div>
            </section>
          )}
          {g.panels.map((id) => (
            <div key={id}>{panels[id]}</div>
          ))}
          {g.id === "tools-repair" && (
            <p className="muted small">
              <NavLink to="/admin/diagnostics#unreadable">{t("Files that cannot be read (read again, replace or trash them): Diagnostics")}</NavLink>
            </p>
          )}
        </div>
      ))}
    </div>
  );
}

// --- system -------------------------------------------------------------------------------------

interface DiskCleanupPreview {
  junk: number;
  temps: number;
  empty: number;
  junk_bytes: number;
  temp_bytes: number;
  misplaced: number;
  paths: { junk: string[]; temps: string[]; empty: string[] };
}

/** Junk, leftover working files and empty folders in the libraries: a preview, "Clean up now", the daily run. */
function DiskCleanup() {
  const run = useRun();
  const toast = useToast();
  const [preview, setPreview] = useState<DiskCleanupPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [moveFiles, setMoveFiles] = useState(false);
  const load = async () => {
    setBusy(true);
    await run(async () => setPreview(await api.get<DiskCleanupPreview>("/admin/disk-cleanup")));
    setBusy(false);
  };
  const start = async () => {
    if (await run(() => api.post("/admin/disk-cleanup", { move_files: moveFiles }))) {
      toast(t("Cleaning up — the result will appear in Jobs."), "success");
      setPreview(null);
    }
  };
  const nothing = preview && !preview.junk && !preview.temps && !preview.empty && !(moveFiles && preview.misplaced);
  // each list of paths under its heading, folded when long (the counts are in the facts above)
  const list = (id: string, title: string, paths: string[], n: number) =>
    n > 0 && (
      <div className="small mt">
        <div className="strong">{title}</div>
        <FoldedList id={`disk-cleanup-${id}`} defaultOpen count={n}>
          <ul className="break">
            {paths.map((p) => (
              <li key={p}>
                <code>{p}</code>
              </li>
            ))}
          </ul>
          {n > paths.length && <div className="muted">{t("…and {n} more", { n: n - paths.length })}</div>}
        </FoldedList>
      </div>
    );
  return (
    <section className="panel" id="cleanup">
      <div className="panel-title">{t("Library folders cleanup")}</div>
      <p className="muted small">
        {t(
          "Removes what is not a comic from the library folders: .DS_Store, ._ files, Thumbs.db and desktop.ini left by macOS and Windows, working files the app left when it was stopped mid-write (older than a day) and empty folders. The Dump keeps its folders. Comic files are not touched.",
        )}
      </p>
      <div className="row gap-s wrap center-v">
        <button className="btn" onClick={load} disabled={busy}>
          {t("Show what would go")}
        </button>
        {preview && !nothing && (
          <button className="btn btn-primary" onClick={start}>
            {t("Clean up now")}
          </button>
        )}
      </div>
      {preview && (
        <div className="mt">
          {nothing ? (
            <div className="ok-text small">{t("Nothing to clean up.")}</div>
          ) : (
            <dl className="facts">
              <div>
                <dt>{t("Junk files (macOS, Windows)")}</dt>
                <dd>
                  {preview.junk} · {bytes(preview.junk_bytes)}
                </dd>
              </div>
              <div>
                <dt>{t("Leftover working files")}</dt>
                <dd>
                  {preview.temps} · {bytes(preview.temp_bytes)}
                </dd>
              </div>
              <div>
                <dt>{t("Empty folders")}</dt>
                <dd>{preview.empty}</dd>
              </div>
              <div>
                <dt>{t("Files outside their template folder")}</dt>
                <dd>{preview.misplaced}</dd>
              </div>
            </dl>
          )}
          {list("temps", t("Leftover working files"), preview.paths.temps, preview.temps)}
          {list("empty", t("Empty folders"), preview.paths.empty, preview.empty)}
          {list("junk", t("Junk files (macOS, Windows)"), preview.paths.junk, preview.junk)}
        </div>
      )}
      <label className="check small mt">
        <input type="checkbox" checked={moveFiles} onChange={(e) => setMoveFiles(e.target.checked)} />
        {t("Also move files into their template folders (as Tools → Tidy up folders)")}
      </label>
      <p className="muted small">
        {t("Once a day by itself:")} <NavLink to="/admin/files#disks">{t("Files and disks")}</NavLink>
      </p>
    </section>
  );
}

/** Files missing from disk: the list, "Forget" (0.46: in Diagnostics; the automatic "forget after" is in
 * Settings -> Automatic work). */
function MissingFilesPanel() {
  const toast = useToast();
  const qc = useQueryClient();
  const { data, error, refetch, isFetching } = useQuery({
    queryKey: ["missing"],
    queryFn: () => api.get<{ total: number; items: MissingComic[] }>("/admin/missing"),
  });
  // a number = every missing file, as many as the question names; otherwise one row
  const [forgetting, setForgetting] = useState<number | MissingComic | null>(null);
  const missing = data?.items ?? [];
  const count = data?.total ?? 0;
  // called from Confirm, which reports a failure and keeps the dialog open
  const forget = async (what: number | MissingComic) => {
    const r = await api
      .post<{ removed: number }>("/admin/libraries/purge-missing", typeof what === "number" ? { expected: what } : { comic_ids: [what.id] })
      .catch((e) => {
        qc.invalidateQueries({ queryKey: ["missing"] }); // refused because more are missing: the list shows them
        throw e;
      });
    toast(t("Removed {n} entries", { n: r.removed }), "success");
    qc.invalidateQueries();
  };
  return (
    <section className="panel" id="missing">
      <div className="panel-title">{t("Files missing from disk")}</div>
      <p className="muted small">
        {t(
          "Comics whose files disappeared stay in the database (hidden), so an unmounted disk does not wipe reading progress. A file that comes back — even moved or renamed — is re-attached automatically.",
        )}
      </p>
      {!data ? (
        error ? <LoadError error={error} onRetry={refetch} busy={isFetching} /> : <div className="page-loading" />
      ) : count > 0 ? (
        <FoldedList id="missing" count={count}>
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>{t("File")}</th>
                  <th className="hide-phone">{t("Library")}</th>
                  <th>{t("Missing since")}</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {missing.map((m) => (
                  <tr key={m.id}>
                    <td className="small break col-title">{m.path}</td>
                    {/* on a phone the path (it names the library) gets the width */}
                    <td className="nowrap hide-phone">{m.library}</td>
                    <td className="nowrap small wrap-phone">{dateTime(m.missing_since)}</td>
                    <td className="wrap-phone">
                      <button className="btn btn-small btn-danger-ghost" onClick={() => setForgetting(m)}>
                        {t("Forget")}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {count > missing.length && <div className="muted small">{t("…and {n} more", { n: count - missing.length })}</div>}
        </FoldedList>
      ) : (
        <div className="ok-text small">{t("No missing files.")}</div>
      )}
      <div className="row gap-s wrap mt">
        <button className="btn btn-danger-ghost" disabled={!count} onClick={() => setForgetting(count)}>
          {t("Forget missing files ({n})", { n: data ? count : "…" })}
        </button>
      </div>
      <p className="muted small">
        {t("Forget them by themselves after a number of days:")} <NavLink to="/admin/technical#set-forget_missing_after_days">{t("Technical settings")}</NavLink>
      </p>
      {forgetting && (
        <Confirm
          title={typeof forgetting === "number" ? tn(forgetting, "Forget 1 missing file?", "Forget {n} missing files?") : t("Forget this file?")}
          text={
            <>
              {typeof forgetting !== "number" && (
                <>
                  <code className="break">{forgetting.path}</code>
                  <br />
                </>
              )}
              {t("With an entry go, for every user, its reading progress and status and its places in lists, the queue and the favourites. Highlights stay. A file that comes back later is a new item; in an in-place library its tags and corrections are gone too. If a disk is only disconnected, reconnect it and run a scan instead.")}
            </>
          }
          confirmLabel={typeof forgetting === "number" ? "Forget entries" : "Forget"}
          danger
          onConfirm={() => forget(forgetting)}
          onClose={() => setForgetting(null)}
        />
      )}
    </section>
  );
}

/** Database cleanup and clearing the reader cache (0.46: in Diagnostics). */
function DbCleanupPanel() {
  const toast = useToast();
  const run = useRun();
  const qc = useQueryClient();
  const runCleanup = async () => {
    if (await run(() => api.post("/jobs", { type: "db_cleanup" }))) toast(t("Cleaning up the database… the result will appear in Jobs."));
  };
  return (
    <section className="panel" id="db-cleanup">
      <div className="panel-title">{t("Database cleanup")}</div>
      <p className="muted small">
        {t(
          "Removes tags and publishers no comic uses, ComicVine responses older than 30 days, finished Dump proposals and cache files of comics that no longer exist, then compacts the database. Comic files are not touched.",
        )}
      </p>
      <div className="row gap-s wrap">
        <button className="btn" onClick={runCleanup}>
          {t("Clean up database")}
        </button>
        <button
          className="btn"
          onClick={async () => {
            if (await run(() => api.post("/admin/cache/clear"), t("Reader cache cleared"))) qc.invalidateQueries({ queryKey: ["system"] });
          }}
        >
          {t("Clear reader cache")}
        </button>
      </div>
    </section>
  );
}

interface MissingComic {
  id: number;
  path: string;
  library: string;
  series: string;
  missing_since: string;
}

/** 0.41: languages the OCR detection gave, per language, with "Detect again" (only comics whose language came
 * from OCR; never one set by hand or by the file). */
function DetectedLanguagesPanel() {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const { data } = useQuery({
    queryKey: ["detected-languages"],
    queryFn: () => api.get<DetectedLanguages>("/admin/detected-languages"),
  });
  const [busy, setBusy] = useState<string | null>(null);
  if (!data || data.items.length === 0) return null;
  const redo = async (language: string) => {
    setBusy(language);
    await run(async () => {
      await api.post("/admin/detected-languages/redetect", { language });
      toast(t("Language detection queued"), "success");
      qc.invalidateQueries({ queryKey: ["detected-languages"] });
      qc.invalidateQueries({ queryKey: ["jobs"] });
    });
    setBusy(null);
  };
  return (
    <section className="panel" id="languages">
      <div className="panel-title">{t("Languages detected by OCR")}</div>
      <p className="muted small">
        {t("Comics whose language the page reading (OCR) decided. \"Detect again\" reads them once more with the current detection; a language set by hand or by the file is never touched. It reads two pages per comic, so many comics take a while.")}
      </p>
      <FoldedList id="detected-languages" count={data.items.length}>
        <div className="table-wrap">
          <table className="table">
            <tbody>
              {data.items.map((row) => (
                <tr key={row.language}>
                  <td>{t("Detected as {language}: {n}", { language: languageLabel(row.language), n: row.count })}</td>
                  <td className="nowrap">
                    <button className="btn btn-small" disabled={busy !== null || data.running} onClick={() => redo(row.language)}>
                      {t("Detect again")}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </FoldedList>
      {data.running && <div className="muted small">{t("Language detection is running or waiting in the jobs list.")}</div>}
    </section>
  );
}

/** 0.28: evident books filed in Comics or Manga (0.27 and older), moved into Books with one click. */
function BooksOutsideBooks() {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const { data } = useQuery({ queryKey: ["books-outside"], queryFn: () => api.get<BooksOutside>("/admin/books-outside-books") });
  const [busy, setBusy] = useState(false);
  if (!data) return null;
  const move = async (ids: number[]) => {
    setBusy(true);
    await run(async () => {
      const res = await api.post<{ moved: number; errors: string[] }>("/admin/books-outside-books/move", { comic_ids: ids });
      if (res.errors.length) toast(serverText(res.errors[0]), "error");
      else toast(t("Moved {n} files to the Books library", { n: res.moved }), "success");
      qc.invalidateQueries();
    });
    setBusy(false);
  };
  return (
    <section className="panel" id="books-outside">
      <div className="row gap wrap center-v">
        <div className="panel-title grow" style={{ margin: 0 }}>
          {t("Fix books outside Books")}
        </div>
        {data.items.length > 1 && data.books_library && (
          <button className="btn btn-small" disabled={busy} onClick={() => move(data.items.map((i) => i.id))}>
            {t("Move all ({n})", { n: data.items.length })}
          </button>
        )}
      </div>
      <p className="muted small">
        {t("Every book lives in the Books library. These files are books (an e-book type, or the format Book) but sit in Comics or Manga; a move takes the book's other formats and attachments along.")}
      </p>
      {!data.books_library ? (
        <div className="warn-text small">{t("There is no Books library switched on")}</div>
      ) : data.items.length === 0 ? (
        <div className="ok-text small">{t("No books outside the Books library.")}</div>
      ) : (
        <FoldedList id="books-outside" count={data.items.length}>
          <div className="table-wrap">
            <table className="table">
              <tbody>
                {data.items.map((b) => (
                  <tr key={b.id}>
                    <td className="small break col-title">
                      <NavLink to={`/comic/${b.id}`}>{b.path}</NavLink>
                      {b.files.length > 1 && <div className="muted">{t("Moves together: {files}", { files: b.files.join(", ") })}</div>}
                    </td>
                    <td className="nowrap">{b.library}</td>
                    <td className="wrap-phone">
                      <button className="btn btn-small" disabled={busy} onClick={() => move([b.id])}>
                        {t("Move to {library}", { library: data.books_library ?? "" })}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </FoldedList>
      )}
    </section>
  );
}
