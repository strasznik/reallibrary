// Admin -> Diagnostics (moved out of pages/AdminPage.tsx in 0.90, a chunk loaded on first use): Statistics on top,
// then the health checks, disk access and the untracked trash files.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleCheck, CircleX, Download, Info, RefreshCw, Sparkles, TriangleAlert } from "lucide-react";
import { useState, type ReactNode } from "react";
import { NavLink } from "react-router";
import {
  api,
  type KindStats,
  type StatsByKind,
  type IoStats,
  type SystemInfo,
} from "../../api";
import Maintenance from "../../components/Maintenance";
import FolderUsageChart from "../../components/FolderUsageChart";
import { useRun } from "../../components/Toast";
import { locale, t, tn } from "../../i18n";
import { alertLine, serviceName, type ServiceAlert } from "../../serviceAlerts";
import { UnreadablePanel } from "../../components/Unreadable";
import FoldedList from "../../components/FoldedList";
import { bytes, cx, dateTime } from "../../util";
import { sourceLine, type IsbnSourceState } from "../../isbnLookup";

/** Admin -> Statistics: the numbers only (0.46: the missing files, the folder and database cleanups moved to
 * Diagnostics, their automatic settings to Settings -> Automatic work). */
function System() {
  const { data: sys } = useQuery({ queryKey: ["system"], queryFn: () => api.get<SystemInfo>("/admin/system") });
  if (!sys) return <div className="page-loading" />;
  const rows: [string, ReactNode][] = [
    ["Version", sys.version],
    ["Files in the database (all libraries)", sys.comics],
    ["Series", sys.series],
    ["Waiting for ComicVine", sys.pending_metadata],
    ["Not found on ComicVine", sys.unmatched],
    ["Files with errors", sys.errors],
    ["Missing files", sys.missing],
    ["Cache (covers, extracted comics)", bytes(sys.cache_bytes)],
    ["Free space for data", bytes(sys.data_free_bytes)],
    ["Data folder", sys.data_dir],
    ["OCR (tesseract)", sys.ocr_available ? t("available") : t("not available")],
  ];
  return (
    <div className="settings">
      <section className="panel">
        <div className="panel-title">{t("Statistics")}</div>
        <dl className="facts">
          {rows.map(([k, v]) => (
            <div key={k}>
              <dt>{t(k)}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
      </section>

      <KindStatsPanel />

      <FolderUsageChart />
    </div>
  );
}

// --- diagnostics ---------------------------------------------------------------------------------

interface HealthCheck {
  key: string;
  status: "ok" | "warning" | "error" | "info";
  title: string;
  detail: string;
  /** a sentence after the detail: what it means and what to do */
  note?: string;
  free?: number;
  total?: number;
  db_size?: number;
  trash_size?: number;
  at?: number | null;
  // 0.45: the heartbeat of a job lane (keys lane_main, lane_fast, lane_ai)
  started?: boolean;
  alive?: boolean;
  last_at?: number | null;
  job_id?: number | null;
  job_type?: string | null;
  moved_at?: number | null;
  stalled?: boolean;
  // 0.46: the jobs check
  stuck?: number;
  failed?: number;
  stopped?: number; // 0.90
  // 0.90: a paused ISBN catalogue (keys isbn_source:<source>)
  source?: string;
  label?: string;
  state?: IsbnSourceState["state"];
  paused_until?: number | null;
  waiting?: number;
  age_days?: number;
  // an external service with problems (keys service_alert:<service id>, services/service_alerts.py)
  alert?: ServiceAlert;
  // 0.46: the web check of comics filled while ComicVine was unavailable (key fill_after_ban)
  count?: number;
  job?: "queued" | "running" | null;
  due?: number | null;
  reason?: "no_web" | "budget" | null;
}

/** 0.46: how the web check of the comics filled while ComicVine was unavailable stands, for Diagnostics. */
function fillAfterBanDetail(c: HealthCheck): string {
  const parts = [t("{n} comics", { n: c.count ?? 0 })];
  if (c.job === "running") parts.push(t("The job is running"));
  else if (c.job === "queued") parts.push(t("The job is waiting in the jobs list"));
  else if (c.reason === "no_web") parts.push(t("No switched-on AI provider can search the web (Admin → Metadata and AI: Web search, then Test web search)"));
  else if (c.reason === "budget") parts.push(t("Today's web searches for this job are used up; it continues after midnight"));
  else if (c.due) parts.push(t("Continues by itself at {time}", { time: new Date(c.due * 1000).toLocaleString(locale()) }));
  return parts.join(" · ");
}

/** 0.46: the comics the AI fill left open for ComicVine (ai_fill's cv_pending), for Diagnostics. */
function cvPendingDetail(c: HealthCheck): string {
  const parts = [t("{n} comics", { n: c.count ?? 0 })];
  if (c.job === "running") parts.push(t("The job is running"));
  else if (c.job === "queued") parts.push(t("The job is waiting in the jobs list"));
  else if (c.detail) parts.push(t(c.detail));
  else parts.push(t("Asked by itself, a few comics an hour, while ComicVine is used automatically"));
  return parts.join(" · ");
}

/** 0.46: queues the AI + web search question for the comics filled while ComicVine was unavailable. */
function FillAfterBanButton({ c, onDone }: { c: HealthCheck; onDone: () => void }) {
  const run = useRun();
  const [busy, setBusy] = useState(false);
  const active = c.job === "queued" || c.job === "running";
  const ask = async () => {
    setBusy(true);
    await run(() => api.post("/admin/fill-after-ban", {}), t("Queued: the AI asks with web search about these comics"));
    setBusy(false);
    onDone();
  };
  return (
    <button className="btn btn-small" disabled={busy || active || !!c.reason} onClick={ask}>
      <Sparkles size={14} /> {t("Ask the AI with web search")}
    </button>
  );
}

/** "Got it" for an external service's alert (the banner's button), for Diagnostics. */
function ServiceAlertAck({ id, onDone }: { id: string; onDone: () => void }) {
  const run = useRun();
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const ack = async () => {
    setBusy(true);
    await run(() => api.post("/admin/service-alerts/ack", { id }));
    setBusy(false);
    qc.invalidateQueries({ queryKey: ["service-alerts"] });
    onDone();
  };
  return (
    <button className="btn btn-small" disabled={busy} onClick={ack}>
      {t("Got it")}
    </button>
  );
}

/** 0.45: what a job lane is doing, for Diagnostics. */
function laneDetail(c: HealthCheck): string {
  if (!c.started) return t("Not running in this process");
  const parts: string[] = [];
  if (!c.alive) parts.push(t("The lane has stopped: restart the app"));
  if (c.last_at) parts.push(t("Last activity {time}", { time: new Date(c.last_at * 1000).toLocaleString(locale()) }));
  parts.push(c.job_id != null ? t("Running job #{id} ({type})", { id: c.job_id, type: c.job_type ?? "?" }) : t("Idle"));
  if (c.stalled && c.moved_at)
    parts.push(t("no progress for {n} min", { n: Math.round((Date.now() / 1000 - c.moved_at) / 60) }));
  return parts.join(" · ");
}

interface LogEntry {
  time: string;
  level: string;
  logger: string;
  message: string;
}

const STATUS_ICON = { ok: CircleCheck, warning: TriangleAlert, error: CircleX, info: Info };

// 1.7: the log lines of AI clients: every change ("MCP <tool> key=... old=... new=...") and every refused call
const MCP_FILTER = "MCP";
const STATUS_TEXT = { ok: "OK", warning: "Warning", error: "Problem", info: "Info" };

// human labels for the disk-access counters (kinds come from the server)
const IO_KIND_LABELS: Record<string, string> = {
  archive_open: "archive opened",
  extract: "comic extracted to cache",
  quick_hash: "2 MiB fingerprint",
  full_hash: "full file hashed",
  sidecar_write: "sidecar written",
  archive_write: "archive rewritten",
  file_move: "file moved",
  file_read: "whole file sent to a browser",
  audio_stream: "audio playback",
  video_stream: "video playback",
  archive_member: "archive member",
  file_delete: "file deleted",
  file_write: "file written",
  variant_read: "variant cover read for its thumbnail",
};

// 0.46: every job type (jobs.JOB_LABELS; tests/test_v0_46_settings.py keeps them complete), short for the table
const IO_SOURCE_LABELS: Record<string, string> = {
  web: "Browser (web UI)",
  opds: "OPDS",
  scan: "Scan",
  scan_paths: "Changed files",
  metadata: "ComicVine metadata",
  books_ai: "Books: AI fill queue",
  collected: "Collected issues (OCR)",
  dump_analyze: "Dump proposals",
  dump_apply: "Dump: move to library",
  dump_actions: "Dump: your changes",
  duplicates: "Duplicate search",
  series_report: "Series report",
  corrections_scan: "Looking for corrections of stored values",
  corrections_apply: "Applying corrections",
  corrections_undo: "Undoing corrections",
  backup: "Backup",
  verify_backup: "Verify backup",
  restore: "Backup restore",
  refresh_comic: "Re-reading a comic",
  trash_purge: "Emptying the trash",
  forget_missing: "Forgetting missing files",
  db_cleanup: "Database cleanup",
  write_comicinfo: "Write ComicInfo.xml",
  convert_cbz: "CBR/CB7 → CBZ",
  fill_creators: "Writers and artists",
  fill_descriptions: "Descriptions",
  apply_proposals: "Applying proposals",
  trash_duplicates: "Duplicates to the trash",
  detect_language: "Language detection",
  tag_suggestions: "Tag suggestions",
  page_previews: "Page previews",
  check_new_volumes: "New manga volumes",
  move_thumbs: "Moving thumbnails",
  move_reader_cache: "Moving the reader cache",
  library_move: "Moving a library",
  library_move_scan: "Measuring a library for a move",
  content_hashes: "Page fingerprints",
  reading_plan: "Reading plan (AI)",
  reading_plan_recalc: "Reading plan again (AI)",
  story_dates_ai: "When comics were first published (AI)",
  ai_fill: "AI fill of new comics, manga and books",
  merge_publishers: "Merging publishers",
  reorganize_folders: "Tidying up folders",
  disk_cleanup: "Library folders cleanup",
  isbn_read: "Reading ISBNs",
  contents_reread: "Collected issues again",
  issn_read: "Reading magazine ISSNs",
  reader_ids: "E-book ids for e-readers",
  dump_unzip: "Unpacking ZIPs",
  cover_sizes: "Cover sizes",
  read_retry: "Unreadable files again",
  dump_frame_ai: "Dump frame (AI)",
  tag_cleanup: "Duplicate tags (AI)",
  dump_publishers: "Dump publishers (AI)",
  trash_comics: "Comics to the trash",
  back_to_dump: "Back to the Dump",
  page_sizes: "Page sizes",
  fill_after_ban: "Web check of comics filled without ComicVine",
  cv_pending_fill: "ComicVine for comics the AI left open",
  coverage_recalc: "Recalculating coverage",
  coverage_recalc_ai: "Coverage (AI)",
  dump_run_check: "Run check of Dump frames (AI)",
  series_run_check: "Run check of library series (AI)",
  series_run_check_owner: "Run check of a series (AI Assist)",
  plan_tie_ins: "Tie-ins for a reading plan (AI)",
  book_classify: "Book types and tags (AI)",
  dump_book_types: "Dump book types (AI)",
  dump_kind_check: "Dump kinds (ComicVine, AI)",
  book_titles_ai: "Book names (AI)",
  book_titles_pass: "Book names",
  publisher_names_pass: "Publisher names",
  book_authors_pass: "Book authors",
  dump_repropose: "Refresh Dump proposals",
  tag_cleanup_apply: "Deleting tags",
  tag_universe_cleanup: "Tidy tags",
  tag_universe_undo: "Tidy tags undo",
  series_describe: "Series descriptions (AI)",
  pdf_recount: "Page count of one-page PDFs",
  book_pages: "Text length of e-books",
  author_bio: "Author notes (AI)",
  audiobook_link_ai: "Audiobook links (AI)",
  audiobook_covers: "Audiobook covers from the internet",
  video_link_ai: "Video course links (AI)",
  video_category_ai: "Video course categories (AI)",
  video_subtitles: "Video subtitles (Whisper)",
  video_youtube_subs: "Video subtitles (YouTube)",
  video_thumbs: "Video thumbnails",
  podcast_extract: "Podcast audio extracted",
  article_import: "Articles from the inbox",
  article_fetch: "Saved web pages",
  watch_later_download: "YouTube video downloads",
  watch_later_summary: "YouTube video summaries",
  send_to_kindle: "Send to Kindle",
  convert_book: "Converting for an e-reader",
  fulltext_index: "Text of books for search",
  isbn_lookup: "Books by ISBN (online catalogues)",
  book_quality: "Quality of book versions",
  pdf_epub: "EPUB copies of PDFs",
  pdf_epub_ai: "AI structure of EPUB copies",
};

/** Reads and writes that touched the library disks — the budget the app tries to keep small. */
function IoStatsPanel() {
  const { data, refetch, isFetching } = useQuery({
    queryKey: ["io-stats"],
    queryFn: () => api.get<IoStats>("/admin/io-stats"),
    refetchInterval: 60_000,
  });
  const kinds = data?.kinds ?? Object.keys(IO_KIND_LABELS);
  const kindLabel = (k: string) => t(IO_KIND_LABELS[k] ?? k);
  const sourceLabel = (s: string) => t(IO_SOURCE_LABELS[s] ?? s);
  const grand = kinds.reduce((n, k) => n + (data?.totals[k] ?? 0), 0);
  return (
    <section className="panel">
      <div className="row gap wrap center-v">
        <div className="panel-title grow" style={{ margin: 0 }}>
          {t("Disk access (last {n} h)", { n: data?.window_hours ?? 24 })}
        </div>
        <button className="btn btn-small" onClick={() => refetch()} disabled={isFetching}>
          <RefreshCw size={14} className={isFetching ? "spin" : undefined} /> {t("Refresh")}
        </button>
      </div>
      <p className="muted small">
        {t("Reads and writes that touch the library disks (NAS/HDD). The reader cache and the database are not counted.")}
        {" "}{t("Byte totals cover measured operations only. Downloads use the catalog size. Archive opens and moves may have no byte count.")}
        {data?.since && <> {t("Since {when}.", { when: dateTime(data.since) })}</>}
      </p>
      {data && (
        <>
          <div className="io-totals">
            <span className="chip active">
              {t("Total")}: <b>{grand}</b>
            </span>
            {kinds.map((k) => (
              <span key={k} className="chip">
                {kindLabel(k)}: <b>{data.totals[k] ?? 0}</b>
              </span>
            ))}
          </div>
          {data.rows.length === 0 ? (
            <div className="muted small">{t("No disk access in this window.")}</div>
          ) : (
            <FoldedList id="io-stats" count={data.rows.length}>
              <div className="table-wrap">
                <table className="table io-table">
                  <thead>
                    <tr>
                      <th>{t("Source")}</th>
                      <th className="num">{t("Total")}</th>
                      <th>{t("Read volume")}</th>
                      <th>{t("Write volume")}</th>
                      <th>{t("Measured")}</th>
                      {kinds.map((k) => (
                        <th key={k} className="num">
                          {kindLabel(k)}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {data.rows.map((r) => (
                      <tr key={r.source}>
                        <td>{sourceLabel(r.source)}</td>
                        <td className="num strong">{r.total}</td>
                        <td className="num nowrap">{r.measured ? bytes(r.read) : "—"}</td>
                        <td className="num nowrap">{r.measured ? bytes(r.written) : "—"}</td>
                        <td className="num">{r.measured}/{r.total}</td>
                        {kinds.map((k) => (
                          <td key={k} className={cx("num", !r.counts[k] && "muted")}>
                            {r.counts[k] ?? 0}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </FoldedList>
          )}
        </>
      )}
    </section>
  );
}

const STAT_KINDS: ["comic" | "manga" | "artbook" | "book" | "magazine" | "dump", string][] = [
  ["comic", "Comics"],
  ["manga", "Manga"],
  ["artbook", "Artbooks"],
  ["book", "Books"],
  ["magazine", "Magazines"],
  ["dump", "Dump"],
];

/** Statistics per library kind (0.28): items, files, series, pages (EPUB chapters apart), size, the user's reading. */
function KindStatsPanel() {
  const { data } = useQuery({ queryKey: ["stats-kinds"], queryFn: () => api.get<StatsByKind>("/admin/stats/kinds") });
  if (!data) return null;
  const n = (v: number) => v.toLocaleString(locale());
  const rows: [string, (s: KindStats) => ReactNode][] = [
    ["Items", (s) => n(s.items)],
    ["Files (with other formats and attachments)", (s) => n(s.files)],
    ["Series", (s) => n(s.series)],
    ["Pages", (s) => n(s.pages)],
    ["E-book chapters (EPUB)", (s) => n(s.chapters)],
    ["Size on disk", (s) => bytes(s.size)],
    ["Read", (s) => n(s.read)],
    ["In progress", (s) => n(s.in_progress)],
    ["Unread", (s) => n(s.unread)],
    ["Pages read", (s) => n(s.pages_read)],
    ["Added in the last 30 days", (s) => n(s.added_30d)],
  ];
  const kinds = STAT_KINDS.filter(([k]) => k !== "dump" || data.kinds.dump.files > 0);
  return (
    <section className="panel">
      <div className="panel-title">{t("By library kind")}</div>
      <p className="muted small">
        {t("An item is one comic, volume or book (a book's other formats and attachments are counted as files). E-book chapters are not pages. Reading numbers are yours; the Dump is not read.")}
      </p>
      <div className="table-wrap">
        <table className="table stats-kinds">
          <thead>
            <tr>
              <th />
              {kinds.map(([k, label]) => (
                <th key={k} className="num">
                  {t(label)}
                </th>
              ))}
              <th className="num">{t("Total")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([label, value]) => (
              <tr key={label}>
                <td>{t(label)}</td>
                {kinds.map(([k]) => (
                  <td key={k} className="num">
                    {value(data.kinds[k])}
                  </td>
                ))}
                <td className="num strong">{value(data.total)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

type UntrackedTrash = { root: string; count: number; size: number; items: { path: string; size: number; mtime: string }[] };

/** 0.46: files in the trash folder that no trash item records. Read only, on a click (one walk of the folder). */
function UntrackedTrashFiles() {
  const [asked, setAsked] = useState(false);
  const { data, refetch, isFetching } = useQuery({
    queryKey: ["trash-untracked"],
    queryFn: () => api.get<UntrackedTrash>("/admin/trash/untracked"),
    enabled: asked,
  });
  return (
    <section className="panel">
      <div className="row gap wrap center-v">
        <div className="panel-title grow" style={{ margin: 0 }}>
          {t("Files in the trash folder without a trash item")}
        </div>
        <button className="btn btn-small" disabled={isFetching} onClick={() => (asked ? refetch() : setAsked(true))}>
          <RefreshCw size={14} className={isFetching ? "spin" : undefined} /> {asked ? t("Check again") : t("Look in the trash folder")}
        </button>
      </div>
      <p className="muted small">
        {t("Files someone put into the trash folder by hand, or left there by a crash. The app never moves or deletes them; remove them yourself if you do not need them.")}
      </p>
      {data &&
        (data.count === 0 ? (
          <div className="ok-text small">{t("Every file in the trash folder belongs to a trash item.")}</div>
        ) : (
          <>
            <div className="small mb">
              {t("{n} files ({size}) in {root}", { n: data.count, size: bytes(data.size), root: data.root })}
              {data.count > data.items.length && <span className="muted"> · {t("first {n} shown", { n: data.items.length })}</span>}
            </div>
            <FoldedList id="trash-untracked" defaultOpen count={data.count}>
              <div className="table-wrap">
                <table className="table">
                  <tbody>
                    {data.items.map((f) => (
                      <tr key={f.path}>
                        <td className="small break col-title">{f.path}</td>
                        <td className="nowrap small">{bytes(f.size)}</td>
                        <td className="nowrap small muted wrap-phone">{new Date(f.mtime).toLocaleString(locale())}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </FoldedList>
          </>
        ))}
    </section>
  );
}

function Diagnostics() {
  const { data: checks, refetch, isFetching } = useQuery({
    queryKey: ["health"],
    queryFn: () => api.get<HealthCheck[]>("/admin/health"),
  });
  // 1.7: ?log=mcp (the MCP switch's "What the AI changed") opens the log filtered to the AI clients' lines
  const [level, setLevel] = useState("INFO");
  const [q, setQ] = useState(() => (new URLSearchParams(window.location.search).get("log") === "mcp" ? MCP_FILTER : ""));
  const [live, setLive] = useState(true);
  const { data: logs } = useQuery({
    queryKey: ["logs", level, q],
    queryFn: () => api.get<LogEntry[]>(`/admin/logs?level=${level}&q=${encodeURIComponent(q)}&limit=400`),
    refetchInterval: live ? 5000 : false,
  });
  // 0.48: an anchor is scrolled to by AdminPage's useScrollToHash once the page (Statistics on top too) stopped moving;
  // 0.74: #missing, #cleanup, #db-cleanup lead to Tools

  const detail = (c: HealthCheck) => {
    if (c.free !== undefined && c.total) return `${bytes(c.free)} ${t("free of")} ${bytes(c.total)} — ${c.detail}`;
    if (c.db_size !== undefined) return `${t("Database")}: ${bytes(c.db_size)} · ${t("Trash")}: ${bytes(c.trash_size ?? 0)}`;
    if (c.key === "comicvine_key") return t(c.detail);
    if (c.alert) return [alertLine(c.alert, t, new Date(), locale(), false), c.alert.message].filter(Boolean).join(" · ");
    if (c.key.startsWith("lane_")) return laneDetail(c);
    if (c.key === "fill_after_ban") return fillAfterBanDetail(c);
    if (c.key === "cv_pending") return cvPendingDetail(c);
    // 0.46: the numbers of these come with the check, worded here (the server's text is English)
    if (c.key.startsWith("isbn_source:") && c.source && c.state) {
      return sourceLine({ source: c.source, label: c.label ?? c.source, state: c.state, paused_until: c.paused_until ?? null, waiting: c.waiting ?? 0 }, t, locale());
    }
    if (c.key === "jobs" && c.stuck !== undefined) {
      if (c.stopped) return t("{stuck} running longer than 2 h, {failed} failed, {stopped} stopped in the last 24 h", { stuck: c.stuck, failed: c.failed ?? 0, stopped: c.stopped });
      return t("{stuck} running longer than 2 h, {failed} failed in the last 24 h", { stuck: c.stuck, failed: c.failed ?? 0 });
    }
    if (c.key === "backup" && c.age_days !== undefined) return c.age_days === 0 ? t("Today") : tn(c.age_days, "1 day ago", "{n} days ago");
    if (c.key === "chatgpt" || c.key === "comicvine_pause") return [t(c.detail), c.at && new Date(c.at * 1000).toLocaleString(locale())].filter(Boolean).join(" · ");
    if (c.note) return `${c.detail}. ${t(c.note)}`;
    return t(c.detail); // fixed texts ("Admin → System → Backups → Back up now") have Polish entries; a path stays as it is
  };

  const problems = (checks ?? []).filter((c) => c.status !== "ok");
  const passed = (checks ?? []).filter((c) => c.status === "ok");
  const check = (c: HealthCheck) => {
    const Icon = STATUS_ICON[c.status];
    return (
      <li key={c.key} className={`health-${c.status}`}>
        <Icon size={18} aria-hidden />
        <div className="grow">
          <div className="strong">
            {c.alert ? serviceName(c.alert, t) : t(c.title)} <span className="health-label">{t(STATUS_TEXT[c.status])}</span>
          </div>
          {detail(c) && <div className="muted small break">{detail(c)}</div>}
          {/* 0.46: below the text, not beside it (on a phone the button squeezed the text) */}
          {c.alert && (
            <div className="health-action">
              <ServiceAlertAck id={c.alert.id} onDone={() => refetch()} />
            </div>
          )}
          {c.key === "fill_after_ban" && (
            <div className="health-action">
              <FillAfterBanButton c={c} onDone={() => refetch()} />
            </div>
          )}
        </div>
      </li>
    );
  };

  return (
    <div className="settings">
      <section className="panel">
        <div className="row gap wrap center-v">
          <div className="panel-title grow" style={{ margin: 0 }}>
            {t("Health checks")}
          </div>
          <button className="btn btn-small" onClick={() => refetch()} disabled={isFetching}>
            <RefreshCw size={14} className={isFetching ? "spin" : undefined} /> {t("Check again")}
          </button>
        </div>
        {/* problems first and open; the passing checks below them, folded when there are many */}
        {problems.length > 0 && <ul className="health-list">{problems.map(check)}</ul>}
        {passed.length > 0 && (
          <FoldedList id="health-ok" count={passed.length} summary={t("Checks that passed ({n})", { n: passed.length })}>
            <ul className="health-list">{passed.map(check)}</ul>
          </FoldedList>
        )}
      </section>

      <Maintenance />
      <UnreadablePanel />

      <UntrackedTrashFiles />

      <IoStatsPanel />

      {/* 0.74: the missing files, the folder and database cleanups, books outside Books and "Detect again" are in Tools */}
      <p className="muted small">
        <NavLink to="/admin/tools#tools-repair">{t("Repairs (missing files, cleanups, books outside Books, detecting languages again): Tools")}</NavLink>
      </p>

      <section className="panel" id="logs">
        <div className="row gap-s wrap center-v mb">
          <div className="panel-title grow" style={{ margin: 0 }}>
            {t("Logs")}
          </div>
          <select value={level} onChange={(e) => setLevel(e.target.value)} aria-label={t("Level")}>
            <option value="DEBUG">DEBUG</option>
            <option value="INFO">INFO</option>
            <option value="WARNING">WARNING</option>
            <option value="ERROR">ERROR</option>
          </select>
          <input className="log-search" placeholder={t("Filter…")} value={q} onChange={(e) => setQ(e.target.value)} />
          <button
            className={cx("btn btn-small", q === MCP_FILTER && "active")}
            onClick={() => {
              setLevel("INFO");
              setQ(q === MCP_FILTER ? "" : MCP_FILTER);
            }}
            title={t("What AI clients changed or were refused (MCP)")}
          >
            {t("AI changes")}
          </button>
          <label className="check small">
            <input type="checkbox" checked={live} onChange={(e) => setLive(e.target.checked)} /> {t("Live")}
          </label>
          <a className="btn btn-small" href="/api/admin/logs/download" download>
            <Download size={14} /> {t("Download log file")}
          </a>
        </div>
        <div className="log-view" role="log">
          {logs?.length ? (
            logs.map((l, i) => (
              <div key={i} className={`log-line log-${l.level.toLowerCase()}`}>
                <span className="log-time">{l.time.replace("T", " ")}</span> <span className="log-level">{l.level}</span>{" "}
                <span className="log-logger">{l.logger}</span> {l.message}
              </div>
            ))
          ) : (
            <div className="muted">{t("No log entries.")}</div>
          )}
        </div>
      </section>
    </div>
  );
}

/** /admin/diagnostics: Statistics on top ("#stats", the old /admin/system), then Diagnostics. */
export default function DiagnosticsSection() {
  return (
    <>
      <div id="stats" className="admin-section">
        <System />
      </div>
      <Diagnostics />
    </>
  );
}
