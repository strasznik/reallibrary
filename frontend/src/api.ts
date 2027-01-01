// Thin fetch wrapper + API types shared by all pages.
import type { KindEvidence } from "./kindEvidence";
import type { PagesKind } from "./bookPages";
import type { RunInfo } from "./components/RunInfo";
import { t } from "./i18n";
import { serverPattern } from "./serverMessages";
import { DATA_CHANGED_EVENT, DATA_VERSION_HEADER, noteDataVersion } from "./dataVersion";

export class ApiError extends Error {
  status: number;
  /** the error answer's JSON body (e.g. ``existing`` of a 409 on a saved article); undefined when it had none */
  data?: Record<string, unknown>;

  constructor(status: number, message: string, data?: Record<string, unknown>) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

type Method = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

export const UNAUTHORIZED_EVENT = "rc:unauthorized";
export const JOB_STARTED_EVENT = "rc:job-started";

// in-flight requests (drives the thin progress bar at the top of the window)
let pending = 0;
const busyListeners = new Set<() => void>();
export const inFlight = () => pending;
export function busySubscribe(fn: () => void) {
  busyListeners.add(fn);
  return () => busyListeners.delete(fn);
}
function setPending(delta: number) {
  pending += delta;
  busyListeners.forEach((fn) => fn());
}

async function request<T>(method: Method, path: string, body?: unknown, keepalive = false): Promise<T> {
  setPending(1);
  try {
    return await send<T>(method, path, body, keepalive);
  } finally {
    setPending(-1);
  }
}

/**
 * A server message in the user's language. Most are fixed texts (keys in locales/pl.ts); a few carry a value
 * after ": " ("Unsupported file type. Allowed: .cbz, …", "cover_scale: a number is required"), so the fixed
 * part is translated and the value kept.
 */
/** 0.38: tag names the user typed that were merged into another tag earlier: the server added the kept tag. */
export interface TagAlias {
  from: string;
  to: string;
}

/** The note shown after a tag edit when merged names were turned into their kept tag (null: none). */
export function aliasNote(res: unknown): string | null {
  const list = (res as { tag_aliases?: TagAlias[] } | null)?.tag_aliases;
  if (!list?.length) return null;
  return list.map((a) => t("“{from}” was merged into “{to}”: added as “{to}”", { from: a.from, to: a.to })).join(" ");
}

export function serverText(message: string): string {
  const whole = t(message);
  if (whole !== message) return whole;
  // 0.45: a pause after ComicVine refused the key names its end ("ComicVine is paused until 16:20 (key blocked ...).")
  const paused = /^ComicVine is paused until (\d{1,2}:\d{2}) \((.+)\)\.$/.exec(message);
  if (paused) return t("ComicVine is paused until {time} ({reason}).", { time: paused[1], reason: t(paused[2]) });
  // messages with a path, an address or a reason inside (serverMessages.ts)
  const known = serverPattern(message, t);
  if (known !== null) return known;
  const i = message.indexOf(": ");
  if (i <= 0) return message;
  const head = message.slice(0, i + 1);
  const tail = message.slice(i + 2);
  if (t(head) !== head) return `${t(head)} ${tail}`;
  if (t(tail) !== tail) return `${head} ${t(tail)}`;
  return message;
}

/** A POST that survives the page being closed (fetch keepalive): a Dump accept still waiting for its undo
 *  window is sent when the user leaves. No response is read. */
export function sendOnLeave(path: string, body: unknown): void {
  try {
    fetch(`/api${path}`, {
      method: "POST",
      credentials: "same-origin",
      keepalive: true,
      headers: { "X-Requested-With": "RealLibrary", "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).catch(() => {});
  } catch {
    /* the browser refused: the files stay in Dump */
  }
}

async function send<T>(method: Method, path: string, body?: unknown, keepalive = false): Promise<T> {
  const request = (cache: RequestCache) =>
    fetch(`/api${path}`, {
      method,
      cache,
      keepalive,
      credentials: "same-origin",
      headers: {
        "X-Requested-With": "RealLibrary",
        ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      },
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  // 0.45: GET /dump sends an ETag; the browser asks with If-None-Match and turns the server's 304 into the stored
  // answer. A 304 that still reaches us (no stored copy) is asked again for the whole answer.
  let res = await request("default");
  if (res.status === 304) res = await request("reload");
  if (res.status === 401 && !path.startsWith("/auth/")) {
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  }
  // 1.7: an AI client changed the library (MCP): the open page refreshes what it shows (dataVersion.ts)
  if (noteDataVersion(res.headers.get(DATA_VERSION_HEADER))) window.dispatchEvent(new Event(DATA_CHANGED_EVENT));
  if (!res.ok) {
    let message = `Error ${res.status}`;
    let body: Record<string, unknown> | undefined;
    try {
      const data = await res.json();
      if (data && typeof data === "object" && !Array.isArray(data)) body = data;
      if (typeof data.detail === "string") message = data.detail;
      else if (Array.isArray(data.detail)) message = data.detail.map((d: { msg: string }) => d.msg).join(", ");
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, serverText(message), body);
  }
  if (res.status === 204) return undefined as T;
  const data = await res.json();
  if (data && typeof data === "object" && "job_id" in data) {
    window.dispatchEvent(new CustomEvent(JOB_STARTED_EVENT, { detail: (data as { job_id: number }).job_id }));
  }
  return data as T;
}

/** Admin -> System -> HTTPS */
export interface CertificateInfo {
  subject: string;
  issuer: string;
  names: string[];
  not_before: string;
  not_after: string;
  days_left: number;
  self_signed: boolean;
}
export interface HttpsStatus {
  enabled: boolean;
  active: boolean;
  supervised: boolean;
  certificate: CertificateInfo | null;
  http_port: number;
  https_port: number;
  https_url: string;
  http_url: string;
}

export const api = {
  get: <T>(path: string) => request<T>("GET", path),
  post: <T>(path: string, body: unknown = {}) => request<T>("POST", path, body),
  put: <T>(path: string, body: unknown = {}) => request<T>("PUT", path, body),
  patch: <T>(path: string, body: unknown = {}) => request<T>("PATCH", path, body),
  del: <T>(path: string) => request<T>("DELETE", path),
  /** A small save that also arrives when the page is closed right after it (a reader's or player's place). */
  save: <T>(path: string, body: unknown, method: "POST" | "PUT" = "POST") => request<T>(method, path, body, true),
};

/** PUT a file as the raw request body, reporting progress (used for uploads). */
export function uploadFile(
  url: string,
  file: Blob,
  onProgress: (fraction: number) => void,
): Promise<unknown> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", url);
    xhr.setRequestHeader("X-Requested-With", "RealLibrary");
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      let data: { detail?: string } = {};
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        /* ignore */
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new ApiError(xhr.status, serverText(data.detail ?? `Error ${xhr.status}`)));
    };
    xhr.onerror = () => reject(new ApiError(0, t("Network error")));
    xhr.send(file);
  });
}

// --- types ---------------------------------------------------------------------

export type Format = "issue" | "one_shot" | "annual" | "tpb" | "omnibus" | "story_arc" | "manga" | "book" | "artbook" | "attachment" | "unknown";
export type LibraryKind = "comic" | "manga" | "book" | "artbook" | "audiobook" | "video" | "magazine" | "podcast" | "article" | "watch_later";

export interface User {
  id: number;
  username: string;
  is_admin: boolean;
}

export interface AuthStatus {
  version: string;
  author: string;
  has_users: boolean;
  /** the first-run setup wizard has not finished: /setup is shown instead of the app */
  setup_pending?: boolean;
  maintenance?: boolean;
  /** the instance's colour palette (a user's own choice on the device wins) */
  default_palette?: string;
  registration_open: boolean;
  user: User | null;
  /** cover size in grids, percent (Admin -> Settings) */
  cover_scale: number;
  /** admins: the chosen reader cache disk is missing, the data folder is used meanwhile */
  reader_cache_fallback: boolean;
  /** admins: the chosen thumbnails disk is missing: covers and page previews show again when it returns */
  thumbs_fallback: boolean;
  /** admins: update tasks with data to fill in (Admin -> Updates) */
  upgrades_pending: number;
  /** admins: the AI provider cannot work (ChatGPT sign-in expired, revoked or missing); `at` in Unix seconds */
  ai_problem: { provider: "chatgpt"; message: string; at: number | null } | null;
  /** admins: the switched-on AI providers in priority order; AI actions use the first unless ai_ask_provider */
  ai_providers: AiProviderBrief[];
  ai_ask_provider?: boolean;
  /** 0.35: admins: deleting a tag asks first (Admin -> Settings); off by default */
  confirm_tag_delete?: boolean;
  /** admins: values found by bulk jobs (writers, descriptions) waiting for review in Admin -> Updates */
  proposals_pending: number;
  /** admins: corrections of stored values to look through (Admin -> Tools -> Corrections) */
  corrections_pending: number;
  /** admins: the notices above every page this account hid, while they say nothing new (notices.ts) */
  notices_hidden?: string[];
  /** 1.3: admins: a newer release of the app (the daily check, setting update_check) */
  new_version?: { version: string; url: string } | null;
  /** admins: the largest upload in GB (Admin -> Settings); bigger files are refused before sending */
  max_upload_gb?: number | null;
  /** signed in: which optional services are set up; an action that needs a missing one is hidden for users and
   * switched off for admins (capabilities.ts). Absent from an older server: nothing is hidden. */
  features?: Partial<Record<"ai" | "comicvine" | "subtitles", boolean>>;
  /** signed in: the app's plain-http address (the server knows the public http port; e-paper readers) */
  http_url?: string | null;
  /** signed in: this user chose the in-app tour in the setup wizard and has not finished or skipped it yet */
  tour_pending?: boolean;
  /** signed in: the app was updated since this user last closed "What's new" (components/WhatsNew.tsx) */
  whats_new?: boolean;
}

/** A file over the upload limit, refused before a byte is sent: the message, or null when it fits. */
export function tooBigToUpload(file: File, limitGb: number | null | undefined): string | null {
  if (!limitGb || file.size <= limitGb * 1024 ** 3) return null;
  return `${(file.size / 1024 ** 3).toFixed(1)} GB > ${limitGb} GB`;
}

export type AiKind = "anthropic" | "openai" | "local" | "chatgpt" | "foundry" | "openrouter";

export interface AiProviderBrief {
  id: string;
  kind: AiKind;
  label: string;
  model: string;
}

/** One provider card in Admin → Metadata and AI. The key never comes back: `has_key` / `key_hint` only. */
export interface AiProviderEntry extends AiProviderBrief {
  base_url: string;
  has_key: boolean;
  key_hint: string;
  /** false = switched off: kept with its key and model, but not offered or used by any AI action */
  enabled: boolean;
  /** 0.43: search the web when the model does not know (openai, chatgpt, anthropic only); used only after the
   *  test passed (`web_search_ok`); a failed test switches it off */
  web_search?: boolean;
  web_search_ok?: boolean | null;
  web_search_checked_at?: string | null;
  web_search_error?: string | null;
  /** 0.45: optional, OpenAI-style kinds only; "" = not set (not sent: the provider's default) */
  reasoning_effort?: "" | "low" | "medium" | "high";
  /** 0.46: "Send the cover image" for this provider (was one global switch) */
  send_cover?: boolean;
  /** which web search step 2 uses: the provider's own, the instance's service (web_search_external) or none */
  web_search_mode?: WebSearchMode;
}

export type WebSearchMode = "native" | "external" | "off";

/** the instance's external web search (SearXNG or Brave Search), as GET /admin/settings sends it */
export interface WebSearchExternal {
  kind: "off" | "searxng" | "brave";
  url: string;
  max_results: number;
  api_key_set: boolean;
  api_key_hint: string;
}

/** POST /admin/web-search/test and /setup/web-search/test */
export interface WebSearchTest {
  ok: boolean;
  error: string | null;
  count: number;
  titles: string[];
}

/** 0.43: fields the AI took from a web search and the pages it cited */
export interface WebSourcesInfo {
  fields: string[];
  sources: { url: string; title: string | null }[];
}

export interface Progress {
  page: number;
  completed: boolean;
  updated_at: string;
  /** only for a place of this device that is not on the server yet: the server's time stamp of the place it started from
   *  ("" = none); `updated_at` is then this device's time */
  from?: string;
  /** finished before and read on since: it opens at this place, not at its beginning */
  again?: boolean;
  /** books (EPUB): the CFI of the place last read; comics never set it */
  location?: string | null;
  /** books: how far through the book (0..1); from the browser's reader or an e-paper reader (KOSync) */
  percentage?: number | null;
}

export interface ComicSummary {
  /** 0.90: the user's own notes or files exist (admins; database only) */
  has_notes?: boolean;
  /** 1.3: a collected edition: the issues it reprints ("#7–12") */
  reprints?: string | null;
  id: number;
  /** 0.43: several comics of one number on a series page / in a duplicates group (services/quality.py) */
  best?: boolean;
  lower_quality?: boolean;
  quality_reason?: string[] | null;
  library_id: number;
  library_kind: LibraryKind | null;
  series_id: number | null;
  series_name: string;
  /** the run's start year: "Deadpool (1997)" and "Deadpool (2026)" are different series */
  series_year: number | null;
  /** the edition line's name when the comic sits in its run under another name ("Example Hero by Ann Writer") */
  edition_line?: string | null;
  /** a creative run of several volumes: the start year of the issue's volume, shown with its number ("2011 #1") */
  run_volume?: number | null;
  title: string | null;
  /** 0.77: the cover month (a magazine tile shows "05/2024") */
  month?: number | null;
  number: string | null;
  number_kind: string;
  /** the last number of a file that holds a range: "Ch. 1–10" is number 1, number_last 10 */
  number_last?: string | null;
  volume: number | null;
  year: number | null;
  format: Format;
  /** real pages; an EPUB's chapters; 1 for other e-books: see pages_kind (bookPages.ts) */
  page_count: number;
  pages_kind?: PagesKind;
  /** a reflowable e-book's pages estimated from its text (1800 characters a page); null: unknown or real pages */
  est_pages?: number | null;
  publisher: string | null;
  cover_url: string;
  added_at: string;
  meta_status: string;
  collected_status: string;
  reading_direction: "ltr" | "rtl";
  language: string | null;
  file_name: string;
  error: string | null;
  /** 0.29: a special of its series (annual, one-shot, #0...): listed apart, outside the numbering */
  special?: boolean;
  /** a fan-made collection: single issues somebody bound into one file, not a published book */
  fan_made?: boolean;
  progress: Progress | null;
}

/** 0.29: a variant cover (an image) of a series, optionally of one of its issues. */
export interface VariantCover {
  id: number;
  series_id: number;
  comic_id: number | null;
  file_name: string;
  label: string | null;
  file_size: number;
  width: number | null;
  height: number | null;
  added_at: string | null;
  /** "#5" of the issue it belongs to (null: the series) */
  comic_label: string | null;
  thumb_url: string;
  image_url: string;
}

export interface CollectedIssue {
  label: string;
  title?: string;
  start?: string;
  end?: string | null;
  year?: number | null;
}

/** Image quality of a file: page resolution and average bytes per page (null when unknown). */
export interface ComicQuality {
  width: number | null;
  height: number | null;
  bytes_per_page: number | null;
}

/** The few tags shown first on the series and comic pages; the rest are folded. */
export interface FrontLine {
  universe: string | null;
  /** set by hand in the series editor (otherwise guessed from the publisher) */
  universe_custom: boolean;
  /** 0.79: a book series' universe: a link to the universe's books (UniversePage) */
  universe_books?: boolean;
  heroes: string[];
  creators: string[];
}

export interface ComicDetail extends ComicSummary {
  front_line?: FrontLine;
  /** 0.29: variant covers linked to this issue; whether it may be marked a special */
  variants?: VariantCover[];
  extras?: boolean;
  /** a magazine issue: the admin may switch it between special and regular */
  special_switch?: boolean;
  /** the file's absolute path; 0.46: null for users who are not admins (they get the file name only) */
  path: string | null;
  /** the name the file arrived with, when the app renamed it (null = never renamed by the app) */
  original_name: string | null;
  /** "about the series": a few sentences from ComicVine (null = not known) */
  series_description: string | null;
  /** 0.45: the series link's "#id · N comics", main authors */
  series_brief?: SeriesBrief | null;
  file_ext: string;
  file_size: number;
  /** the version of the file, named by its addresses (fileAddress.ts) */
  file_version: string;
  sha256: string | null;
  /** the SHA-256 the file entered the library with, when its bytes changed since (null otherwise) */
  original_sha256: string | null;
  month: number | null;
  summary: string | null;
  tags: Record<string, string[]>;
  creators: Record<string, string[]>;
  cv_issue_id: number | null;
  cv_volume_id: number | null;
  cv_url: string | null;
  meta_source: string;
  /** 0.43: fields the AI fill took from a web search, with the pages it cited */
  web_sources?: WebSourcesInfo | null;
  language_source: string | null;
  /** 0.31: the ISBN read from the file (always ISBN-13), where it came from, other ISBNs found in the file */
  isbn: string | null;
  /** a book's edition taken out of its title ("Wydanie II") */
  edition?: string | null;
  isbn_source: string | null;
  isbn_alternates: string[];
  /** a magazine's ISSN read from its file */
  issn?: string | null;
  /** 0.53: a book's type from the user's list (its own row only) */
  book_type?: string | null;
  /** 0.56: metadata by ISBN from the online catalogues: who filled which field, the cover's source */
  isbn_lookup?: IsbnLookupInfo;
  meta_checked_at: string | null;
  collected: { status: string; issues: CollectedIssue[]; raw: string | null; source: string | null };
  cover_page: number;
  locked_fields: string[];
  /** a book's names only guessed from the file name ("title", "creators") */
  unsure_fields?: string[];
  library_name: string | null;
  is_dump: boolean;
  /** what may change the file (an in-place library hides those actions; libraryMode.ts) */
  capabilities?: LibraryCapabilities;
  prev_id: number | null;
  next_id: number | null;
  quality?: ComicQuality;
  /** "Allow spoilers": stored inside-page previews (empty when off or not built yet) */
  previews: { page: number; url: string }[];
  /** Books library: the files of the book this one belongs to (null elsewhere) */
  book_files?: BookFiles | null;
  /** 0.70: reading time CrossPoint Sync readers reported for this book (all its files) */
  reader_stats?: { seconds: number; sessions: number; pages: number; devices: number } | null;
  /** 0.76: admins: this item may be its series' cover ("Set as series cover"); chosen = it is now. null: not an item of a series */
  series_cover?: { series_id: number; chosen: boolean } | null;
  /** libraries that can hold this file (its own one included): the edit dialog offers only these */
  move_targets?: number[];
}

/** One file of a book: the book itself, another format of it, or an attachment. */
export interface BookFile {
  id: number;
  file_name: string;
  file_ext: string;
  file_size: number;
  /** the version of the file, named by its addresses (fileAddress.ts) */
  file_version: string;
  role: "book" | "format" | "attachment";
  label: string | null;
  page_count: number;
  pages_kind?: PagesKind;
  est_pages?: number | null;
  /** 0.59: the format family (EPUB = EPUB/KEPUB, comic archives, Kindle, ...): quality versions share one */
  family?: string;
  /** 0.59: the quality label (the user's, else the automatic one) and what it was measured from */
  quality?: VersionQuality;
  /** 0.59: the user picked this one as the default version of its format */
  version_default?: boolean;
}

/** 0.59: services/book_versions.quality_dict */
export interface VersionQuality {
  /** what the file is called: the user's label, else the automatic one, else the size label */
  label: string | null;
  auto: string | null;
  owner: string | null;
  /** by file size among the book's versions of this format: high / medium / low (null: one file, equal sizes) */
  size?: string | null;
  source?: "owner" | "auto" | "size" | null;
  basis: Record<string, unknown> | null;
  measured: boolean;
}

/** 0.59: one format of a book with two or more quality versions (services/book_versions.view) */
export interface VersionFamily {
  default_id: number | null;
  /** nobody picked the default: the best by quality */
  auto_default: boolean;
  /** the version this user chose to read ("Read this version") */
  chosen_id: number | null;
  /** best first */
  ids: number[];
  max: number;
}

export interface BookFiles {
  /** the book's own row (the file shown in the lists) */
  book_id: number;
  book_title: string;
  /** this file's role in it */
  role: "book" | "format" | "attachment";
  /** the book first, then its other formats and attachments */
  files: BookFile[];
  /** attachments the app thinks belong to this book, waiting for a yes */
  suggested: BookFile[];
  /** a loose file: the book it looks like an attachment of */
  suggested_for: { id: number; title: string } | null;
  /** 0.59: formats with two or more quality versions, by family */
  versions?: Record<string, VersionFamily>;
  /** the file the reader opens for this book: the one read last, else this user's chosen version or the default */
  read_id?: number;
  /** the book's own page: the newest place, when it was made in another file of the book (counted in that file) */
  place?: (Pick<ComicSummary, "page_count" | "pages_kind" | "est_pages"> & { id: number; progress: Progress }) | null;
}

export interface Library {
  id: number;
  name: string;
  kind: LibraryKind;
  is_dump: boolean;
  path: string | null;
  comic_count: number;
  series_count: number;
  exists: boolean;
  /** audiobook libraries and the Dump (its Audiobooks folder) */
  audiobook_count?: number;
  /** video libraries and the Dump (its Videos folder) */
  video_count?: number;
  /** podcast libraries and the Dump (its Podcasts folder) */
  podcast_count?: number;
  /** "managed" (the app files, tidies and trashes) or "in_place" (files stay exactly as they are) */
  mode?: LibraryMode;
  /** what may change its files (backend services/library_caps.py); see libraryMode.ts */
  capabilities?: LibraryCapabilities;
}

export type LibraryMode = "managed" | "in_place";

export interface LibraryCapabilities {
  mode: LibraryMode;
  can_add_files: boolean;
  can_move_files: boolean;
  can_rewrite_files: boolean;
  can_trash_files: boolean;
  /** in place: "remove" hides the item in the app (restorable from the trash page) */
  remove_hides: boolean;
  dump_target: boolean;
  sidecars: boolean;
  /** in place: notes, subtitles, found covers and extracted audio live in the app's data folder */
  extras_in_data: boolean;
}

/** how an in-place library notices outside changes (backend services/change_detect.py) */
export interface LibraryDetection {
  setting: "auto" | "events" | "scheduled" | "manual";
  method: "events" | "scheduled" | "manual";
  reason: "chosen" | "local" | "network" | "fuse" | "unknown" | "watch_off";
  fstype: string | null;
  checked_at: string | null;
  every_hours?: number;
  next_at?: string;
}

export interface SeriesSummary {
  /** 0.90: the user's own notes or files exist (admins; database only) */
  has_notes?: boolean;
  id: number;
  name: string;
  /** 0.46: another series of the library shows the same "Name (year)": show " · #id" too */
  same_label?: boolean;
  library_id: number;
  publisher: string | null;
  publisher_id: number;
  year: number | null;
  /** 1.3: the year of the latest item (a run that ended), or ongoing (series_years.py) */
  end_year?: number | null;
  ongoing?: boolean;
  count: number;
  /** all its comics, when a tag or language filter narrows what the card counts */
  count_all?: number;
  /** specials among them (a magazine's card: "12 issues, 3 specials") */
  special_count?: number;
  read_count: number;
  in_progress: boolean;
  formats: Format[];
  languages: string[];
  /** the writers who appear most often: tells apart series of one name */
  writers: string[];
  cover_url: string;
  next_comic_id: number | null;
  last_added: string;
  last_read: string | null;
  /** the name of the character or title the list was asked for (?title=) */
  title_name?: string;
  /** comics added after the user finished the whole series and not opened since ("NEW" on the card) */
  new_count?: number;
  /** a search that asked for them (?similar=true): nothing matches, this series resembles the text */
  similar?: boolean;
}

/** A character or title above the series (GET /titles, backend services/title_groups.py) */
export interface TitleSummary {
  key: string;
  name: string;
  series: number;
  count: number;
  read_count: number;
  in_progress: boolean;
  new_count: number;
  year: number | null;
  cover_url: string;
  /** the only series of the title: the card opens it */
  series_id: number | null;
  /** nothing matches the search, its series resemble the text */
  similar?: boolean;
}

/** 0.45: how a series is named wherever it is picked or merged (services/series_brief.py). */
export interface SeriesBrief {
  id: number;
  name: string;
  year: number | null;
  /** comics in the series (the Dump line's own count is ``count``) */
  comics?: number;
  count?: number;
  cv_volume_id?: number | null;
  name_locked?: boolean;
  year_locked?: boolean;
  year_locked_by?: "owner" | "rule" | null;
  /** the 1-2 main writers (else artists), and all of them for the tooltip */
  authors?: string[];
  authors_all?: string[];
}

export interface JoinRuns {
  target_id: number;
  source_ids: number[];
  series: SeriesBrief[];
}

/** What a file becomes when its series joins the magazine it belongs to. */
export interface JoinedFile {
  id: number;
  file: string;
  special: boolean;
  number: string | null;
  title: string | null;
  year: number | null;
  month: number | null;
}

/** A series of a Magazines library that belongs to another one there (``/libraries/{id}/magazines-to-join``). */
export interface MagazineToJoin {
  id: number;
  name: string;
  target: { id: number; name: string };
  items: JoinedFile[];
}

export interface SeriesDetail {
  series_plugins?: { id: string; name: string; site: string }[];
  /** 0.90: the user's own notes or files exist (admins; database only) */
  has_notes?: boolean;
  /** what may change the library's files (in place: variant covers only; libraryMode.ts) */
  capabilities?: LibraryCapabilities;
  id: number;
  name: string;
  /** 0.46: another series of the library shows the same "Name (year)": show " · #id" too */
  same_label?: boolean;
  library_id: number;
  library_kind: LibraryKind;
  /** the magazine this one is a part of by its name ("Example Weekly Extra"), offered to the admin */
  parent_magazine?: { id: number; name: string; topic: string; items: JoinedFile[] } | null;
  /** 0.76: the header cover: the item the user chose as the series cover, else the first one */
  cover_url?: string | null;
  /** 0.76: the item chosen as the series cover (null: automatic, the first in series order) */
  cover_comic_id?: number | null;
  publisher: string | null;
  publisher_id: number;
  year: number | null;
  end_year?: number | null;
  ongoing?: boolean;
  /** 0.44: the user set the start year (Dump "Start year", an applied split): no match moves it */
  year_locked?: boolean;
  /** 0.44: the collected editions mix several runs: "Split by runs" is offered */
  mixed_runs?: boolean;
  /** 0.50 item A3: the AI's newest answer whether the series is one run (admins only) */
  run_check?: SeriesRunCheck | null;
  /** 0.79: the book AI's universe proposal while the series has none (admins only) */
  universe_ai?: string | null;
  /** the characters or titles it is shown under, and the one the user chose (services/title_groups.py) */
  titles?: { key: string; name: string }[];
  title_group?: string | null;
  /** 0.45: who locked the start year ("owner" | "rule"), pinned (renamed / merged into) */
  year_locked_by?: "owner" | "rule" | null;
  name_locked?: boolean;
  /** 0.46: "owner" (renamed) or "merge" (merged into or joined: the split hint is not shown, Split from the buttons) */
  name_locked_by?: "owner" | "merge" | null;
  /** 0.46: the start year looks out of date for the comics' years; never changed by itself. ``hidden``: a
   *  merged/joined series or the user's own year: shown only when asked ("Check the start year") */
  year_hint?: { from: number; to: number; year: number; hidden: boolean } | null;
  /** 0.66: a run of collected editions: when the issues it collects came out (information only) */
  run_info?: RunInfo | null;
  /** 0.45: this run is split into several series of its name: "Join runs" merges the sources into the target */
  join_runs?: JoinRuns | null;
  /** 0.45: "#id · N comics", main authors, marks */
  brief?: SeriesBrief;
  cv_volume_id: number | null;
  description: string | null;
  /** the series has no text of its own: `description` is the first comic's */
  description_from_comic: boolean;
  next_comic_id: number | null;
  /** 0.56: a Books series as a book cycle: order, total, missing volumes, the next unread one */
  cycle?: BookCycle | null;
  /** authors: the main writer/author of each item, shown on its card */
  /** run: the numbering a single issue belongs to (matches MissingVolume.run) */
  comics: (ComicSummary & {
    also_in: string[];
    authors?: string[];
    run?: string;
    /** 0.29, Books: every format of the book (its own file first) and how many attachments go with it */
    book_formats?: { type: string; comic_id: number; size: number; file_version: string; pages?: number; pages_kind?: PagesKind; est_pages?: number | null }[];
    /** 0.71: the file's type (".cbz") and size, for the table view */
    file_ext?: string;
    file_size?: number;
    attachments?: number;
  })[];
  /** gaps in the numbering (and ComicVine's count): grey placeholders between the covers */
  missing?: MissingVolume[];
  coverage: Coverage;
  /** 0.46: the last "Recalculate coverage" run (admins only) */
  coverage_recalc?: CoverageRecalc | null;
  edition_labels: Record<string, string>;
  /** tags and creators across all comics of the series, most frequent first */
  tags: Record<string, string[]>;
  creators: Record<string, string[]>;
  /** "Allow spoilers": one preview from up to three comics spread across the series */
  previews: { comic_id: number; page: number; url: string; label: string }[];
  /** manga: volumes ComicVine lists after the last one you have (weekly check, "track_new_volumes") */
  new_volumes?: NewVolume[];
  front_line?: FrontLine;
  /** 0.29: specials of the series (outside the numbering) and its variant covers */
  specials?: (ComicSummary & { also_in: string[]; authors?: string[]; run?: string; file_ext?: string; file_size?: number })[];
  variants?: VariantCover[];
  /** specials and variant covers may be added (comic and manga libraries) */
  extras?: boolean;
}

export interface NewVolume {
  id: number;
  number: string;
  name: string | null;
  date: string | null;
  upcoming: boolean;
  url: string | null;
}

/** 0.46: one file holding a number of the coverage map (a single issue, or a TPB / omnibus / story arc). */
export interface CoverageFile {
  id: number;
  kind: "issue" | "tpb" | "omnibus" | "story_arc";
  /** the marker it counts under: a story arc counts as a TPB */
  mark: "issue" | "tpb" | "omnibus";
  /** a single issue: its file name; an edition: "TPB Vol. 1" (or the file name) */
  label: string;
  file: string;
  language: string | null;
}

export interface CoverageOverlap {
  comic_id: number;
  label: string;
  /** the shared numbers, "1-6", "8" */
  ranges: string[];
  count: number;
  /** every issue of this edition is in the other one */
  full: boolean;
  /** both hold exactly the same issues */
  same: boolean;
}

export interface Coverage {
  numbers: {
    /** the number, or a long gap as one entry ("26–2299", `count` numbers) */
    n: string;
    count?: number;
    status: "issue" | "collected" | "both" | "missing";
    issue_ids: number[];
    collected_in: number[];
    /** 0.46: copies per kind, the files, and whether it is owned more than once (another language does not count) */
    marks?: { issue: number; tpb: number; omnibus: number };
    repeat?: boolean;
    files?: CoverageFile[];
  }[];
  editions: {
    comic_id: number;
    format: Format;
    number: string | null;
    title: string | null;
    language?: string | null;
    status: string;
    ranges: string[];
    other_ranges: string[];
    covers: string[];
    /** numbers also held as single issues (of the edition's language or an unknown one) */
    overlap: string[];
    overlap_ranges?: string[];
    /** 0.46: other editions sharing issues with this one, full containers first */
    overlaps?: CoverageOverlap[];
    contained_in?: number[];
    /** 0.46: where the list came from (ocr, pdf_text, ai, ai_web, comicvine, manual, txt) and a web search's pages */
    source?: string | null;
    sources?: WebSourcesInfo["sources"];
  }[];
  stats: { issue: number; collected: number; both: number; missing: number; repeated?: number; contained?: number };
  max: string | null;
  min?: string; // the first number of the map (magazines: the first issue owned)
  has_collected: boolean;
  unknown_editions: number;
}

/** 0.46: a "Recalculate coverage" run: editions read and the lists each source gave */
export interface CoverageRecalc {
  at: string;
  job_id: number | null;
  redo: boolean;
  editions: number;
  ocr: number;
  ai: number;
  comicvine: number;
  unknown: number;
  kept: number;
  dropped: number;
  /** AI ranges of another title than the series' own (kept: the book may belong to that run) */
  other?: number;
  comicvine_on: boolean;
  /** 0.46: editions handed to the AI step (job coverage_recalc_ai); its counts join these when it ends */
  ai_pending?: number;
  ai_done?: boolean;
  ai_running?: boolean;
  /** the AI step ended without finishing (cancelled, failed, a restart) */
  ai_stopped?: boolean;
}

/** 0.46: what "Recalculate coverage" would read */
export interface CoverageRecalcPlan {
  editions: number;
  without: number;
  with: number;
  owner: number;
  last: CoverageRecalc | null;
}

export interface PublisherSummary {
  id: number;
  name: string;
  series_count: number;
  comic_count: number;
  cover_url: string | null;
}

/** A series worth finishing: a complete run, a run with one gap, or a series that has ended. */
export interface FinishSeries extends SeriesSummary {
  status: "complete" | "one_gap" | "ended";
  missing: string[];
}

export interface HomeData {
  continue: ComicSummary[];
  next_up: ComicSummary[];
  recently_added: ComicSummary[];
  recently_read: ComicSummary[];
  finish?: FinishSeries[];
  /** manga series with a released volume you do not have yet */
  new_volumes?: (SeriesSummary & { new_volumes: NewVolume[] })[];
  because_you_read?: { comic: ComicSummary | null; items: ComicSummary[] };
}

export interface Job {
  id: number;
  type: string;
  label: string;
  status: "queued" | "running" | "done" | "failed" | "interrupted" | "stopped"; // 0.90: "stopped": ended early
  failed_items: number;
  failed_examples: { id: number; error: string }[];
  retry_of: number | null;
  attempt: number;
  retryable: boolean;
  progress: number;
  total: number;
  message: string | null;
  /** ``article_fetch``: the article it saved (``GET /jobs/{id}``) */
  article_id?: number | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  /** 0.39: the server's clock when it answered (timers right on a device with a wrong clock) */
  server_now?: string;
  /** 0.39 (services/job_eta.py): seconds left; how it was estimated; the usual duration of the type */
  eta_s?: number | null;
  eta_kind?: "rate" | "estimating" | "typical" | null;
  typical_s?: number | null;
  /** a queued job: seconds until it starts (what is left of the jobs ahead on its lane) */
  starts_in_s?: number | null;
  lane?: "main" | "fast" | "ai" | "media";
  /** 0.51: queued background work held by the user's pause ("paused" in the jobs dock) */
  held?: boolean;
  /** 0.90: a media-lane job (subtitles, video thumbnails) that "Stop" ends; and whether that was asked */
  stoppable?: boolean;
  stop_requested?: boolean;
}

/** 0.59: a Dump e-book next to a library book of the same format (services/book_versions.dump_hint) */
export interface DumpBookVersion {
  book_id: number;
  title: string;
  family: string;
  format: string;
  /** the book's versions of this format now, and whether one more fits (at most 3) */
  versions: number;
  room: boolean;
  /** 0.66: a plain accept joins it as a quality version (the default); ``own``: the user unticked that */
  on_accept?: boolean;
  own?: boolean;
  /** the size label this file would get among the book's versions of the format, and theirs with it added */
  size_label?: string | null;
  book_sizes?: { id: number; size: number; label: string | null }[];
}

/** the Dump book an attachment goes with (services/dump_attachments.card) */
export interface DumpBookAttachment {
  /** the Dump book's file (its comic id) and the title its card proposes; null: a book already in the library */
  comic_id: number | null;
  file_name: string;
  title: string;
  /** the book is in a Books library already (accepted before): the accept files it next to that book */
  in_library?: boolean;
  /** the library book that book joins as another format: the attachment is linked to it */
  library_book: { id: number; title: string } | null;
}

/** 0.64: the library book a Dump book is another format (or quality) of (services/dump_books.card) */
export interface DumpLibraryBook {
  book_id: number;
  title: string;
  /** the book's own file type ("EPUB") and this file's ("PDF") */
  book_format: string;
  format: string;
  /** "format": joins the book on accept; "version": the same format, the 0.59 quality version box decides */
  joins: "format" | "version";
  /** one more format (or version) fits the book (at most 3) */
  room: boolean;
  how: "isbn" | "title" | "name";
}

export interface DumpItem {
  /** null while the file has no proposal yet (status "new": the dump_analyze job is preparing it, 0.32) */
  id: number;
  /** 0.59: "Add as another quality version" of a library book */
  book_version?: DumpBookVersion | null;
  /** 0.64: the library book this file is (another format: joins it on accept) */
  library_book?: DumpLibraryBook | null;
  /** "queued" (accepted, being moved) never reaches the list: the server hides it until it moved or failed */
  status: "proposed" | "queued" | "applied" | "error" | "new";
  library_id: number | null;
  publisher: string | null;
  series: string | null;
  number: string | null;
  /** the file holds a range of chapters or volumes: its last number */
  number_last?: string | null;
  year: number | null;
  format: Format;
  title: string | null;
  dest_path: string;
  message: string | null;
  edited: string[];
  /** 0.43: versions of one book in the frame (services/quality.py): the best one, a clearly worse one, why */
  best?: boolean;
  lower_quality?: boolean;
  /** the best version's comic id on a lower-quality file: the Dump lists it right below that one */
  better_id?: number | null;
  quality_reason?: string[] | null;
  /** 0.43: the pages the AI's web search cited for the publisher (the "AI" hint), when it searched */
  publisher_sources?: WebSourcesInfo["sources"] | null;
  /** edits stored while another job held the Dump: shown as they will be, saved by the dump_actions job */
  pending?: boolean;
  /** one series (as proposed now), target library and language; recomputed by the server on every list:
   *  two or more items with one key are shown as a group */
  group: string;
  comic: ComicSummary & { file_size: number; path: string; quality?: ComicQuality; summary?: string | null; original_date?: string | null; isbn?: string | null; edition?: string | null };
  sha256: string | null;
  /** the library series this file joins on accept; joins=false: a series of another name linked to the same
   *  ComicVine volume (the Dump page offers its name) */
  /** 0.45: with the series' "#id · N comics", main authors and marks (SeriesBrief) */
  existing_series: (SeriesBrief & { count: number; joins: boolean; book?: boolean; merged?: string }) | null; // merged: why it goes to a series of another name
  /** 0.44: the start year of the series run the user set (null = automatic), the year the app would use (the
   *  field's suggestion), and the start year of a new series this frame makes on accept */
  run_year?: number | null;
  /** a mark of what the card says, sent back with the accept (dumpShown.ts); null: not compared */
  shown?: string | null;
  /** 0.55: the book type picked in the Dump (user: "book_type" in edited; frame AI: "book_type_ai") */
  book_type?: string | null;
  /** 0.56: the author(s) the user typed ("author" in edited; ", " between people), else null */
  author?: string | null;
  /** 0.79: a book's universe on the card (the user's when "universe" is in edited, else followed from the frame) */
  universe?: string | null;
  /** 0.79: the universe of the library series this book joins (the field's placeholder) */
  series_universe?: string | null;
  /** 0.56: the file's own authors (", " between people, "; " only when a comma would pair names) */
  file_authors?: string;
  /** 0.56: the book's cycle (the proposed series when it is more than the book's own title), else null */
  book_cycle?: string | null;
  run_year_hint?: number | null;
  new_run_year?: number | null;
  /** a series is a run: the run matcher's answer for this file (backend services/run_match.py); null: no runs
   *  (manga, books, magazines, annuals) */
  match?: {
    action: "join" | "new" | "abstain";
    run: number | null;
    strength: string;
    reasons: string[];
    candidates: {
      choice: string;
      series_id: number | null;
      run: number | null;
      name: string;
      year: number | null;
      count: number;
      /** numbered volumes of that series named like the file ("Omnibus v01–v04") */
      same_name?: string | null;
    }[];
    /** the run its collected list names, when that is not sure: offered on the card (choice "c") */
    contents?: { choice: string; series_id: number | null; name: string; year: number | null; count: number; new: boolean; reasons: string[] } | null;
    /** the matcher asked and the user has not answered: the accept waits */
    uncertain: boolean;
    choice: string | null;
    target: { series_id: number | null; name: string; year: number | null; count: number; new: boolean } | null;
    check: { level: "impossible" | "warning"; reasons: string[]; series: string | null; year: number | null } | null;
    line: string | null;
  } | null;
  /** 0.66: an applied AI split's information about the run: when the issues it collects came out (not its start) */
  run_info?: RunInfo | null;
  /** an extra from the series folder's "Attachments" (a special: outside the numbering) */
  attachment?: boolean;
  /** a ZIP/RAR/7Z in Dump/Books that goes with the Dump book of the same name (moved along on its accept) */
  book_attachment?: DumpBookAttachment | null;
  /** a proposal going to Magazines; ``hint``: by its name only; ``parent``: the magazine its title reads like a special of */
  magazine?: { hint: boolean; special: boolean; month: number | null; edition?: string | null; parent?: string | null } | null;
  /** 1.4 (was 1.3's book_reason): what each source says the file is, the decision and its certainty, and whether
   * the card offers "Ask the AI" (backend services/kind_evidence.py); null once the user chose library or format */
  kind_evidence?: KindEvidence | null;
  /** images in the series folder's "Covers": the series' variant covers after the accept */
  covers?: number | null;
  /** the comic is already in a library (api/manage._match_dict): the Dump page offers trash / replace / keep both */
  library_match: LibraryMatch | null;
  /** 0.31: a ZIP holding comics or books: waiting to be unpacked, or why it was not */
  unpack?: { status: "pending" | "failed" | "extracted"; note: string | null } | null;
  /** 0.39: the file cannot be read (reason code: components/Unreadable.tsx) */
  unreadable?: { reason: string; error: string | null; where?: string | null } | null;
  /** some pages of the file are damaged (1-based), the others can be read */
  damaged_pages?: number[];
  replace_candidate: {
    id: number;
    file_name: string;
    path: string;
    file_size: number;
    page_count: number;
    pages_kind?: PagesKind;
    est_pages?: number | null;
    library_name: string;
    quality?: ComicQuality;
    original_date?: string | null;
    /** 0.64: the library copy's cover and whether the two covers look alike */
    cover_url?: string;
    covers?: CoverCompare;
  } | null;
  /** 0.64: issues of this name and number in library runs this file may not belong to (a note, no Replace) */
  other_run_issues?: OtherRunIssue[];
}

/** 0.64: the two covers by their stored perceptual hashes (services/replace.cover_compare) */
export interface CoverCompare {
  verdict: "identical" | "similar" | "different" | "unknown";
  distance: number | null;
}

export interface OtherRunIssue {
  id: number;
  file_name: string;
  library_name: string;
  series: string | null;
  run_year: number | null;
  year: number | null;
  file_size: number;
  page_count: number;
  pages_kind?: PagesKind;
  est_pages?: number | null;
  cover_url: string;
  covers: CoverCompare;
}

export interface LibraryMatch {
  id: number;
  path: string;
  file_name: string;
  library_name: string;
  /** identical: same bytes; original: the library copy once had these bytes; pages: same page images */
  match: "identical" | "original" | "pages";
  /** where a historical hash came from: import, before_write, converted, replaced, replace, changed, backfill */
  origin: string | null;
  file_size: number;
  page_count: number;
  pages_kind?: PagesKind;
  est_pages?: number | null;
  quality?: ComicQuality;
  /** the library copy's own file date as it came in */
  original_date?: string | null;
  /** metadata members (ComicInfo.xml, ...) that differ; null for identical files */
  metadata: { changed: string[]; only_here: string[]; only_library: string[] } | null;
}

export interface DumpData {
  /** files in the whole Dump list; `items` holds the requested page (a group is never cut) */
  total: number;
  /** 0.39: frames (groups) in the whole Dump list; a page holds a fixed number of them */
  frames?: number;
  page: number;
  pages: number;
  path: string | null;
  libraries: { id: number; name: string; kind: LibraryKind; path: string }[];
  items: DumpItem[];
  /** 0.41: the groups are those of a moment ago; the server regroups the Dump in the background */
  regrouping?: boolean;
  /** 0.46: what the search / quick filters found (whole frames); null without a search. `total`/`frames` stay the Dump's */
  match?: { frames: number; files: number } | null;
  /** 0.46: the languages of the listed files ("" = unknown), for the language filter */
  languages?: { code: string; files: number }[];
  /** 0.50 item A: per frame key whether it needs the AI's run check ("spread" | "unnumbered" | "titles") and what the
   *  check said; `run_check_available`: the check can run (the accept asks before an unchecked frame only then) */
  run_checks?: Record<string, RunCheckNeed>;
  run_check_available?: boolean;
}

/** 0.50 item A3: the AI's answer for a library series (services/run_check.series_view) */
export interface SeriesRunCheck {
  id: number;
  status: "pending" | "ready" | "failed";
  verdict: "one" | "several" | "unsure" | null;
  runs: {
    name: string;
    start_year: number | null;
    collects: string | null;
    /** the main writers of the run's books */
    writers?: string[];
    evidence_url: string | null;
    comic_ids: number[];
    books: { id: number; number: string | null; year: number | null; title: string | null; format: string }[];
  }[];
  sources: { url: string; title: string | null }[];
  notes: string | null;
  stale: boolean;
  decided: string | null;
  error: string | null;
  checked_at: string | null;
  by: string | null;
  splittable: boolean;
  /** 0.64: the AI said "one run" against strong evidence of the files (services/mixed_runs): shown, never applied */
  against_evidence?: boolean;
  /** 0.63: the newest AI split applied to this series (the "AI Assist" click or "Split"), what it changed, Undo */
  applied?: RunCheckApplied | null;
  /** 0.63: why the user's click did not apply the split (the review stays with "Split") */
  not_applied?: { error: string; skipped: RunCheckSkipped[]; at: string } | null;
}

export interface RunCheckSeries {
  id: number | null;
  name: string | null;
  year: number | null;
}

/** 0.63: a run the split could not apply, with the server's reason */
export interface RunCheckSkipped {
  name: string | null;
  year: number | null;
  comic_ids: number[];
  reason: string;
}

export interface RunCheckApplied {
  check_id: number;
  /** applied by the "AI Assist" click itself (false: the user's "Split") */
  auto: boolean;
  by: string | null;
  at: string | null;
  undone: boolean;
  undone_at: string | null;
  /** the run that stayed in this series */
  stays: RunCheckSeries & { count: number | null };
  /** the series the other runs went to */
  made: (RunCheckSeries & { count: number | null })[];
  /** every comic moved: from -> to; ``here`` = it is still where the split put it */
  moves: { id: number; number: string | null; title: string | null; year: number | null; format: string | null; from: RunCheckSeries; to: RunCheckSeries; here: boolean }[];
  /** every series the split made (``created``) or changed (field before -> after) */
  series: (RunCheckSeries & { created: boolean; year_locked_by: string | null; fields: { field: string; before: unknown; after: unknown }[] })[];
  skipped: RunCheckSkipped[];
  /** after Undo: the comics that stayed where they were moved since */
  not_back: { id: number; reason: string }[];
}

/** 0.50 item A: why a frame needs the AI's run check (every reason, the writer groups) and what the check said */
export interface RunCheckNeed {
  needed: string | null;
  reasons?: string[];
  /** "writers": the groups of files with no writer in common, e.g. ["Jason Aaron", "Nathan Edmondson"] */
  writers?: string[];
  check: RunCheckInfo | null;
}

/** 0.50 item A: the AI + web answer whether a Dump frame is one series run */
export interface RunCheckInfo {
  id: number;
  status: "pending" | "ready" | "failed";
  verdict: "one" | "several" | "unsure" | null;
  runs: number;
  sources: { url: string; title: string | null }[];
  notes: string | null;
  suggestion_id: number | null;
  error: string | null;
  checked_at: string | null;
}

export interface DuplicateMember extends ComicSummary {
  path: string;
  file_size: number;
  file_ext: string;
  library_name: string;
  /** false: the copy is in a regular library (marked on the Duplicates page), true: it waits in the Dump */
  is_dump: boolean;
  /** a copy in an in-place library: "remove" only hides it */
  in_place?: boolean;
  quality?: ComicQuality;
  /** copies of a book in one format by their size: "high" / "medium" / "low" (book_versions.size_labels) */
  size_label?: string | null;
  /** the file's own date as it came in (null: unknown, rewritten before it was recorded) */
  original_date?: string | null;
  /** why "Select all" leaves this file alone next to the best copy (another format of a book, an attachment,
   *  another language); the bulk delete checks it again on the server */
  protected?: string | null;
  /** why the server would not remove this file next to the best copy, even ticked by hand. In a group of two series or
   *  of other editions every copy is ``protected``, but only some are refused */
  refused?: string | null;
}

/** 0.56: services/isbn_lookup.detail */
export interface IsbnLookupInfo {
  /** null: not looked up for this ISBN yet; "skipped": nothing was left to fill */
  status: "found" | "none" | "skipped" | null;
  at: string | null;
  /** per catalogue: found | none | unavailable */
  sources: Record<string, string>;
  /** field -> catalogue that filled it (summary, year, publisher_name, language, tags, authors, series, print_pages, cover) */
  fields: Record<string, string>;
  links: Record<string, string>;
  print_pages: number | null;
  /** file | placeholder | openlibrary | google | null (scanned before 0.56) */
  cover_source: string | null;
  /** field -> catalogue whose value waits as a proposal (a comic's description: Admin -> Updates) */
  proposed?: Record<string, string>;
  /** catalogue -> title of its record under this ISBN, left out because it is another book's */
  other?: Record<string, string>;
  /** the other ISBN of the item (its print edition's) that the catalogues knew instead */
  record_isbn?: string | null;
  /** book | comic | magazine (a magazine is looked up by its ISSN) */
  kind?: "book" | "comic" | "magazine";
  by?: "isbn" | "issn";
}

export interface DuplicateGroup {
  id: number;
  /** 0.56: book_isbn / book_title / book_edition: books; other_series: nearly the same cover in two series (other
   *  editions and two series are shown, never ticked) */
  reason:
    | "identical"
    | "same_pages"
    | "same_issue"
    | "similar_cover"
    | "other_series"
    | "book_isbn"
    | "book_title"
    | "book_edition";
  status: string;
  created_at: string;
  members: DuplicateMember[];
  /** the member the server considers best (higher resolution, then more bytes per page) */
  best_id?: number | null;
  /** its largest file in bytes: groups come largest first, members too (0.34) */
  size?: number;
  /** 0.59: "Keep as quality versions" (books): possible or why not, the book that stays, the copies that join it */
  versions?: { ok: boolean; reason: string | null; book_id: number | null; join: number[]; accept?: { comic_id: number; item_id: number }[] } | null;
}

export interface CvVolume {
  id: number;
  name: string;
  start_year: string | null;
  publisher: string | null;
  count_of_issues: number | null;
  deck: string | null;
  image: string | null;
  /** larger cover for the zoom view, and the original file */
  image_large?: string | null;
  image_full?: string | null;
  url: string | null;
}

export interface CvIssue {
  id: number;
  issue_number: string | null;
  name: string | null;
  cover_date: string | null;
  image: string | null;
  /** larger cover for the zoom view, and the original file */
  image_large?: string | null;
  image_full?: string | null;
}

export interface Settings {
  /** the instance's colour palette (theme.ts PALETTES) */
  default_palette?: string;
  comicvine_api_key_set: boolean;
  comicvine_api_key_hint: string;
  /** the Google Books key of the ISBN lookup (never sent: only whether one is set and its last 4 chars) */
  google_books_api_key_set?: boolean;
  google_books_api_key_hint?: string;
  ai_providers: AiProviderEntry[];
  /** 0.37: seconds "Ask AI" (search) waits before it shows the plain search */
  ai_search_timeout?: number;
  /** 0.38: tag names per AI call of the duplicate-tags search */
  tag_cleanup_batch?: number;
  /** 0.43: web searches per day the AI may run (0 = never) */
  web_search_daily?: number;
  /** 1.7: the MCP endpoint for AI clients (/mcp; keys in Account) */
  mcp_enabled?: boolean;
  /** 0.46: the part of the daily web searches each job may use, whole percent (at most 90 together) */
  web_search_job_shares?: Record<string, number>;
  /** the search service for providers without their own (or instead of it); never the key */
  web_search_external?: WebSearchExternal;
  /** Secure sign-in cookie behind an HTTPS reverse proxy (default RC_COOKIE_SECURE) */
  cookie_secure?: boolean;
  /** manual AI actions ask which provider to use instead of taking #1 of the order */
  ai_ask_provider: boolean;
  allow_registration: boolean;
  /** 0.46, read only: never saved in the panel, so the value is RC_ALLOW_REGISTRATION's */
  allow_registration_from_env?: boolean;
  watch_enabled: boolean;
  watch_force_polling: boolean;
  watch_poll_seconds: number;
  watch_debounce_seconds: number;
  in_place_check_hours: number;
  trash_path: string;
  trash_retention_days: number;
  forget_missing_after_days: number;
  auto_disk_cleanup: boolean;
  auto_tidy_folders: boolean;
  unpack_zips: boolean;
  /** 0.70: after a Dump accept, queue the follow-up jobs (off: they wait for the night or "Run them now") */
  dump_accept_follow_up?: boolean;
  /** 0.70: reverse proxies whose X-Forwarded-For is believed (home-network-only device passwords) */
  trusted_proxies?: string[];
  /** 0.70, read only: accepted comics whose follow-up waits (comics null = a full pass) */
  held_follow_up?: { comics: number | null; hour: number } | null;
  rename_files: boolean;
  write_sidecars: boolean;
  write_comicinfo: boolean;
  comicinfo_convert: boolean;
  /** 0.46: "Fetch series descriptions from ComicVine" (was auto_metadata until 0.73) */
  cv_series_descriptions: boolean;
  /** 0.46 (both were auto_ai until 0.73): new library comics, manga and books get
   *  empty fields from the AI; the AI looks up the publishers of Dump frames */
  auto_ai_fill: boolean;
  auto_ai_publishers: boolean;
  /** 0.50 item A: the AI + web check of series runs (Dump frames, library series) */
  auto_ai_run_check?: boolean;
  /** 0.56: books with an ISBN looked up in the online catalogues (job isbn_lookup) */
  isbn_lookup_auto?: boolean;
  audiobook_web_covers?: boolean;
  auto_ai_language: string;
  /** 0.74: descriptions in the app's language ("app", default) or in each publication's ("publication") */
  description_language_mode?: "app" | "publication";
  /** 0.46: "Use ComicVine automatically", the one switch for every automatic ComicVine request (was
   *  auto_ai_comicvine until 0.73) */
  comicvine_auto: boolean;
  /** 0.46: who fills new comics and manga first (every format alike) */
  metadata_order?: "ai_first" | "comicvine_first";
  /** 1.4: when the AI is asked what a Dump file is (backend services/dump_kind_check.py) */
  ai_kind_vote?: "always" | "unsure" | "click" | "off";
  /** books (0.46: was metadata_source.book until 0.73) */
  book_source: "filename_ai" | "filename";
  cv_overwrite: boolean;
  /** 0.45: ComicVine requests per hour over all resources (10-190, default 150) */
  comicvine_hourly_total?: number;
  comicvine_window_total?: number;
  ocr_enabled: boolean;
  ocr_langs: string;
  detect_language_ocr: boolean;
  default_language: string;
  folder_template: string;
  /** 0.70: Books libraries by author: a book in a cycle / without one */
  folder_template_book: string;
  folder_template_book_single: string;
  file_template_comic: string;
  file_template_manga: string;
  issue_padding: number;
  manga_publishers: string[];
  /** additions of this install to the shipped name-recognition lists (one entry each; Name recognition lists) */
  extra_shop_suffixes: string[];
  extra_tag_stop_words: string[];
  extra_tag_markers: string[];
  extra_scan_words: string[];
  extra_source_tags: string[];
  extra_book_tags: string[];
  extra_publisher_aliases: string[];
  extra_non_publishers: string[];
  extra_magazine_titles: string[];
  /** read only: the shipped entries each overlay adds to (by the overlay's key) */
  shipped_lists?: Record<string, string[]>;
  /** read only: the install language ("en" | "pl"): names on disk and the AI's book tags; never changes */
  install_language?: string;
  auto_backup_days: number;
  backup_keep: number;
  extract_cache_mb: number;
  cache_expire_days: number;
  cover_scale: number;
  allow_spoilers: boolean;
  /** "The Boys" stands under B in lists by name */
  sort_ignore_articles: boolean;
  /** 0.56: index the text of EPUB/PDF books for "Search inside books" */
  fulltext_index: boolean;
  /** 0.35: deleting a tag asks first; off (default): it goes at once */
  confirm_tag_delete: boolean;
  track_new_volumes: boolean;
  /** 1.3: once a day the latest release of the app on GitHub (on by default) */
  update_check?: boolean;
  article_fetch?: boolean;
  watch_later_download?: boolean;
  watch_later_quality?: number;
  watch_later_max_mb?: number;
  watch_later_style?: string;
  watch_later_prompt?: string;
  search_links: SearchLink[];
  /** name of the main search link ("" = the first one that fits) */
  main_search_link: string;
  /** largest upload in GB (Dump upload, replacing a comic's file) */
  max_upload_gb: number;
  last_scan_at: string | null;
  last_backup_at: string | null;
  /** 0.46, read only: the jobs' shares of the daily web searches as fractions (from
   *  web_search_job_shares) */
  web_search_shares?: Record<string, number>;
  /** 0.46, read only: a ComicVine pause (epoch s; reason "blocked" = a ban, "limit" = ComicVine refused,
   *  "" = our own budget) or a rejected key */
  comicvine_state?: { paused_until: number | null; reason: string; key_rejected: boolean };
  /** 0.74, read only: every setting's default (no secrets), for the "changed: n" marks and counts of the technical settings */
  defaults?: Record<string, unknown>;
  /** the state of every setting that is a list or an object, sent back with it (settingsSave.ts) */
  stamps?: Record<string, string>;
  /** 0.53 / 0.56: daily caps set next to their tools (Series descriptions, Authors to merge) */
  series_descriptions_daily?: number;
  author_bios_daily?: number;
}

export interface AdminLibrary {
  id: number;
  name: string;
  path: string;
  kind: LibraryKind;
  is_dump: boolean;
  sort_order: number;
  /** off: hidden everywhere, not scanned or watched; files and rows stay */
  enabled: boolean;
  comic_count: number;
  exists: boolean;
  /** away: its disk is not there; no_files: the folder is, none of the files known in it */
  disk?: "here" | "away" | "no_files";
  /** a move to another folder is not finished (or its old copy waits): shown under the library */
  moving?: boolean;
  mode?: LibraryMode;
  capabilities?: LibraryCapabilities;
  /** in-place libraries only */
  change_detection?: LibraryDetection["setting"];
  detection?: LibraryDetection;
}

/** One entry count of a library move: files (links count as files) and their bytes. */
export interface MoveCount {
  files: number;
  bytes: number;
}

/** Admin -> Libraries -> Move (backend services/library_move.py describe). */
export interface LibraryMove {
  id: number;
  library_id: number;
  library: string | null;
  is_dump: boolean;
  mode: "copy" | "manual";
  status: "measuring" | "planned" | "copying" | "checking" | "checked" | "switched" | "done" | "cancelled";
  source: string;
  target: string;
  /** its job is queued or running */
  busy: boolean;
  job_id: number | null;
  message: string | null;
  plan: {
    files?: number;
    folders?: number;
    bytes?: number;
    need?: number;
    free?: number;
    required?: number;
    fits?: boolean;
    same_disk?: boolean;
    excluded?: string[];
    excluded_count?: number;
    unstorable?: { rel: string; error: string }[];
    warnings?: string[];
    error?: string;
  } | null;
  result: Record<string, unknown> | null;
  counts: Record<string, MoveCount>;
  live: {
    /** "cancel": the removal of the partial copy (it reads every original again); else the copy */
    step?: "cancel";
    files_done: number;
    files_total: number;
    bytes_done: number;
    bytes_total: number;
    current: string;
    speed: number;
    eta_s: number | null;
  } | null;
  actions: ("start" | "measure" | "continue" | "verify" | "cancel" | "check" | "switch" | "remove_old" | "keep_old" | "confirm_gone")[];
  /** a stop that asks the user to look at the library's folder ("confirm_gone" answers it with these numbers) */
  guard?: {
    kind: "identity" | "vanish" | "known" | "damaged";
    count: number | null;
    files: number | null;
    first: string | null;
    empty: boolean | null;
    /** the first paths of exactly the set the stop showed (the log and the guard-list download have them all) */
    sample?: string[] | null;
    /** the stop's own token: the confirmation carries it and covers exactly this stop */
    token?: string | null;
    /** the stop carries its full list of files (the guard-list download answers only then) */
    listed?: boolean;
  } | null;
  old_bytes: number | null;
  /** why "Remove the old copy" deletes nothing now (the old folder leads to the new one, a library uses it, ...) */
  old_copy_problem?: string | null;
  created_at: string | null;
  switched_at: string | null;
  finished_at: string | null;
}

export interface MoveFile {
  rel: string;
  state: string;
  size: number;
  error: string | null;
}

export interface BackupInfo {
  verified?: boolean;
  name: string;
  size: number;
  created_at: string;
}

export interface KindStats {
  items: number;
  files: number;
  series: number;
  pages: number;
  chapters: number;
  size: number;
  read: number;
  in_progress: number;
  unread: number;
  pages_read: number;
  added_30d: number;
  missing: number;
  errors: number;
}

export interface StatsByKind {
  kinds: Record<"comic" | "manga" | "artbook" | "book" | "magazine" | "dump", KindStats>;
  total: KindStats;
}

export interface DetectedLanguages {
  items: { language: string; count: number }[];
  running: boolean;
}

export interface BooksOutside {
  books_library: string | null;
  items: { id: number; path: string; library: string; files: string[] }[];
}

export interface SystemInfo {
  version: string;
  watcher: { state: string; mode: string | null; error: string | null; paths: string[] };
  ocr_available: boolean;
  comics: number;
  missing: number;
  errors: number;
  series: number;
  pending_metadata: number;
  unmatched: number;
  cache_bytes: number;
  data_free_bytes: number;
  data_dir: string;
}

export interface SearchLink {
  name: string;
  url: string;
  kind: LibraryKind | "all";
  /** the main engine chosen in Admin -> Look and reading -> Search links (sent by GET /search-links) */
  main?: boolean;
}

/** A volume or issue the series lacks (services/missing.py): one number, or a long gap as a range. */
export interface MissingVolume {
  format: Format;
  run: string;
  run_year: number | null;
  number: string | null;
  number_value: number;
  first?: number;
  last?: number;
  count?: number;
  label: string;
  query: string;
  /** "collected" (1.3): not missing, an owned collected edition reprints it (in_format, in_number) */
  source: "gap" | "comicvine" | "range" | "collected";
  in_format?: Format;
  in_number?: string | null;
  in_comic?: number;
}

export interface ReleaseIssue {
  id: number;
  number: string | null;
  name: string | null;
  date: string | null;
  upcoming: boolean;
  url: string | null;
}

export interface Releases {
  status: "ok" | "unmatched";
  volumes: {
    volume_id: number;
    name: string;
    start_year: string | null;
    url: string | null;
    count_of_issues: number;
    owned_issues: number;
    collected_only: boolean;
    last_issue: { number: string | null; date: string | null } | null;
    newer: ReleaseIssue[];
    missing: ReleaseIssue[];
  }[];
}

export interface TrashItem {
  id: number;
  file_name: string;
  original_path: string;
  library_name: string;
  file_size: number;
  reason: "manual" | "duplicate" | "dump" | "replaced" | "converted" | "variant";
  trashed_at: string;
  expires_at: string | null;
  snapshot: { series?: string; number?: string | null; title?: string | null; year?: number | null; format?: Format };
  cover_url: string | null;
  /** an item of an in-place library hidden in the app: its file never left its folder (restore only) */
  hidden?: boolean;
}

export interface TrashData {
  retention_days: number;
  path: string;
  items: TrashItem[];
}

export interface TrashSummary {
  count: number;
  size: number;
  retention_days: number;
}

/** 0.36: GET /admin/badges, the sidebar's counts in one poll */
export interface Badges {
  duplicates: number;
  tag_suggestions: number;
  trash: number;
  /** 0.39: Diagnostics -> Unreadable files */
  unreadable: number;
}

/** 0.39: GET /admin/unreadable, one file that cannot be read (services/unreadable.py) */
export interface UnreadableFile {
  id: number;
  path: string;
  file_name: string;
  library: string;
  in_dump: boolean;
  size: number;
  error: string | null;
  reason: string;
  /** reason "partly": the damaged pages (1-based), the others can be read */
  pages: number[];
  /** which reader failed: scan, language, collected, previews, isbn, content_hash, cover_size, reader, pages */
  where: string | null;
  first_seen: string | null;
  last_tried: string | null;
  folder: string;
}

export interface Tag {
  kind: string;
  name: string;
  count: number;
  /** 1.3: every kind the entry stands for ("tag", "character", ...): rename and delete act on "tag" only */
  kinds?: string[];
}

// --- reading lists (story arcs from ComicVine) -----------------------------------------

export interface ArcSummary {
  id: number;
  name: string;
  cv_id: number | null;
  count: number;
  read_count: number;
  cover_url: string | null;
  series: string[];
}

export interface ArcDetail {
  id: number;
  name: string;
  cv_id: number | null;
  count: number;
  read_count: number;
  next_comic_id: number | null;
  comics: ComicSummary[];
}

export interface ArcIssue {
  id: number;
  number: string | null;
  name: string | null;
  series: string | null;
  date: string | null;
  url: string | null;
  owned: boolean;
}

export interface ArcMissing {
  status: "ok" | "unmatched" | "error";
  message?: string;
  total?: number;
  owned?: number;
  issues?: ArcIssue[];
}

// --- disk access counters (admin diagnostics) ---------------------------------------------

export interface IoStats {
  window_hours: number;
  since: string;
  kinds: string[];
  totals: Record<string, number>;
  rows: { source: string; total: number; read: number; written: number; measured: number; counts: Record<string, number> }[];
}

/** A universe for reading plans (services/reading_plans.universes). */
export interface PlanUniverse {
  universe: string;
  kind: "comic" | "manga";
  series_count: number;
  comic_count: number;
  plan_count: number;
  covers: (string | null)[];
  series: string[];
}

export interface ReadingPlanBrief {
  id: number;
  universe: string;
  kind: "comic" | "manga";
  title: string;
  summary: string | null;
  focus: string | null;
  source: string;
  language: string;
  created_at: string;
  steps: number;
  comic_count: number;
  /** last "Recalculate" (the AI drew the order again), and what it changed */
  updated_at: string | null;
  last_diff: { added: number; removed: number; moved: number; steps_before: number; steps_after: number } | null;
  /** an administrator's lock: no recalculation and no delete until it is taken off */
  locked: boolean;
  /** 0.50 item B: a universe's plan, or a character's / an event's (scope_name), and the matching comics added since */
  scope_kind?: "universe" | "character" | "event";
  scope_name?: string | null;
  new_matching?: number;
  /** "published": an order by first publication, worked out when it is opened (ReadingOrder), no AI's plan */
  mode?: "published" | null;
}

/** One comic of an order by first publication (backend services/publication_order.py) */
export interface ReadingOrderItem {
  id: number;
  series_id: number | null;
  series_name: string;
  edition_line: string | null;
  run_volume: number | null;
  title: string | null;
  number: string | null;
  number_kind: ComicSummary["number_kind"];
  number_last: string | null;
  format: ComicSummary["format"];
  language: string | null;
  /** the file's own year: of an edition the year it was printed */
  year: number | null;
  cover_url: string | null;
  progress: ComicSummary["progress"];
  /** the issues an edition collects, "#7–12" */
  issues: string | null;
  writers: string[];
  /** [year, month] its stories were first published, from and to; null: not known */
  first: [number, number | null] | null;
  last: [number, number | null] | null;
  source: "user" | "issue" | "neighbours" | "contents" | "ai" | "estimate" | null;
  /** nothing in it is older than this year (undated ones) */
  since: number | null;
  /** whether the user set its date, its writer */
  set_date: boolean;
  set_writer: boolean;
  guest: boolean;
  moved: boolean;
  new: boolean;
  /** its issues were all read in other editions */
  read_inside: boolean;
}

/** GET /plans/published */
export interface ReadingOrder {
  name: string;
  kind: "comic" | "manga";
  count: number;
  read: number;
  next_id: number | null;
  guests: number;
  with_guests: boolean;
  plan: { id: number; locked: boolean; new: number; changed: boolean } | null;
  blocks: { writers: string[]; from: number | null; to: number | null; items: ReadingOrderItem[] }[];
  undated: ReadingOrderItem[];
  out: ReadingOrderItem[];
  ask_ai: number;
}

/** GET /plans/published/offer */
export interface ReadingOrderOffer {
  name: string;
  kinds: { kind: "comic" | "manga"; count: number }[];
}

/** 0.50 item B: the AI + web tie-ins shown in a plan's preview (job plan_tie_ins) */
export interface PlanTieIns {
  id: number;
  status: "pending" | "ready" | "failed";
  error: string | null;
  scope: string;
  name: string;
  kind: string;
  books: {
    label: string;
    missing: boolean;
    optional: boolean;
    comics: { id: number; series_name: string; number: string | null; title: string | null; year: number | null }[];
  }[];
  sources: { url: string; title: string | null }[];
}

/** 0.50 item B: what a character's or an event's plan would read (POST /plans/candidates), by series */
export interface PlanCandidates {
  scope: "character" | "event";
  name: string;
  kind: "comic" | "manga";
  count: number;
  too_many: boolean;
  series: {
    series_id: number | null;
    name: string;
    year: number | null;
    comics: { id: number; number: string | null; title: string | null; year: number | null; format: string; cover_url: string | null; why: string }[];
  }[];
}

export interface ReadingPlanNode {
  key: string;
  label: string;
  note: string | null;
  phase: string | null;
  comics: ComicSummary[];
  /** the AI named a book the library does not have */
  missing: boolean;
}

export interface ReadingPlanDetail extends ReadingPlanBrief {
  nodes: ReadingPlanNode[];
  edges: { from: string; to: string; optional: boolean }[];
}


/** 0.35: one item or one series of a person's works (author page) */
export interface AuthorWorkGroup {
  series_id: number | null;
  name: string;
  year: number | null;
  years: [number, number] | null;
  /** the person's items here, and every item of the series */
  count: number;
  series_count: number;
  read_count: number;
  roles: string[];
  cover_url: string;
  /** one item: the card opens it; more: the series page */
  comic: ComicSummary | null;
}

/** 0.56: one book cycle (services/book_cycles.view) */
export interface BookCycle {
  is_cycle: boolean;
  total: number | null;
  total_source: string | null;
  owned: number;
  missing: number[];
  next_id: number | null;
  order: number[];
  volumes: { id: number; number: string | null; title: string | null; read: boolean }[];
}

/** 0.56: a book author as an entity (services/book_authors.view) */
export interface AuthorEntity {
  id: number;
  name: string;
  name_locked: boolean;
  bio: string | null;
  bio_source: string | null;
  bio_by_ai: boolean;
  aliases: { key: string; spelling: string; source: string }[];
  books: number;
  merges: { id: number; name: string | null; at: string | null }[];
}

export interface AuthorCard {
  id: number;
  name: string;
  books: number;
  spellings: string[];
}

/** 0.56: one row of "Authors to merge" */
export interface AuthorMergeProposal {
  key: string;
  target: AuthorCard;
  source: AuthorCard;
  why: "same" | "initials" | "surname";
  ambiguous: boolean;
}

export interface AuthorWorks {
  /** 0.56: the book author this name belongs to (every spelling counts) */
  entity?: AuthorEntity | null;
  name: string;
  key: string;
  total: number;
  roles: { role: string; count: number }[];
  libraries: { id: number; name: string; kind: string; count: number; groups: AuthorWorkGroup[] }[];
}

export interface AuthorHit {
  name: string;
  count: number;
}

/** 0.64: Admin -> Libraries -> "Series with mixed runs" (services/mixed_runs.listing) */
export interface MixedRunsRow {
  id: number;
  name: string;
  year: number | null;
  library: string;
  count: number;
  reasons: string[];
  examples: Record<string, string[]>;
  strong: boolean;
  check: {
    id: number;
    status: "pending" | "ready" | "failed";
    verdict: "one" | "several" | "unsure" | null;
    runs: number;
    stale: boolean;
    error: string | null;
    notes: string | null;
    applied: RunCheckApplied | null;
    not_applied: { error: string; skipped: RunCheckSkipped[]; at: string } | null;
  } | null;
  against_evidence: boolean;
  year_hint: { from: number; to: number; year: number } | null;
  splittable: boolean;
}

export interface MixedRunsPage {
  series: MixedRunsRow[];
  pending: number;
}


// --- audiobooks ------------------------------------------------------------------------------------

export interface AudioProgress {
  track: number;
  /** seconds into the track */
  position: number;
  completed: boolean;
  /** seconds from the start of the book */
  elapsed: number;
  share: number;
  updated_at: string;
  /** finished before and listened to since */
  again?: boolean;
}

export interface AudiobookSummary {
  id: number;
  title: string;
  author: string | null;
  narrator: string | null;
  year: number | null;
  /** the series ("Wiedźmin") and the volume in it; proposed in the Dump from the folders */
  series: string | null;
  series_index: number | null;
  duration_s: number;
  track_count: number;
  total_size: number;
  cover_url: string;
  library_id: number;
  is_dump: boolean;
  added_at: string | null;
  missing: boolean;
  progress: AudioProgress | null;
}

export interface AudioTrackInfo {
  idx: number;
  title: string;
  duration_s: number;
  size: number;
  mime: string;
  /** seconds from the start of the book */
  start: number;
  url: string;
}

export interface AudioChapter {
  title: string;
  start: number;
  track: number;
  offset: number;
}

export interface LinkedBook {
  id: number;
  title: string;
  author: string | null;
  year: number | null;
  cover_url: string;
  series_id: number | null;
  file_ext: string;
}

export interface BookSuggestion {
  book_id: number;
  source: "name" | "ai";
  confidence: number | null;
  note: string | null;
  book: LinkedBook;
}

export interface AudiobookDetail extends AudiobookSummary {
  capabilities?: LibraryCapabilities;
  description: string | null;
  is_folder: boolean;
  error: string | null;
  trashed: boolean;
  library_name: string;
  locked: string[];
  stamp: string;
  tracks: AudioTrackInfo[];
  chapters: AudioChapter[];
  path: string | null;
  /** empty track files left out of the audiobook; absent in a copy stored by 0.73 */
  skipped_tracks?: string[];
  /** numbers the names of the tracks leave out, per folder ("" = the audiobook's own) */
  missing_numbers?: { folder: string; numbers: number[] }[];
  books?: LinkedBook[];
  book_suggestions?: BookSuggestion[];
  /** Dump only: where "Accept" puts it */
  destination?: string | null;
  /** admins: "folder" | "embedded" | "placeholder" */
  cover_source?: string;
  /** admins: a cover the app looked for online (services/audiobook_covers.py) */
  web_cover?: AudiobookWebCover | null;
}

export interface AudiobookWebCover {
  state: "found" | "miss" | "not_saved" | "no_auto" | null;
  source: "book" | "itunes" | "openlibrary" | "google" | null;
  file: string | null;
  at: string | null;
  title: string | null;
  can_remove: boolean;
}

export interface DumpAudiobook extends AudiobookSummary {
  rel_path: string;
  is_folder: boolean;
  error: string | null;
  destination: string | null;
  locked: string[];
  /** merged from these parts (playing order), null = not merged */
  parts: { dir: string; title: string }[] | null;
  /** "these look like parts of one audiobook": the folder and its audiobooks in natural order */
  suggest: { parent: string; ids: number[] } | null;
}

/** POST /dump/audiobooks/merge-preview (services/audiobook_merge.preview) */
export interface AudiobookMergePreview {
  mode: "in_place" | "moved";
  folder: string;
  title: string;
  author: string;
  listeners: number;
  parts: {
    id: number;
    rel_path: string;
    name: string;
    title: string;
    own_title: string;
    author: string | null;
    is_folder: boolean;
    track_count: number;
    duration_s: number;
  }[];
}

export interface BookAudiobooks {
  linked: AudiobookSummary[];
  suggested: { audiobook_id: number; source: "name" | "ai"; confidence: number | null; note: string | null; audiobook: AudiobookSummary }[];
}

// --- training videos -------------------------------------------------------------------------------

export interface VideoCourseProgress {
  done: number;
  total: number;
  share: number;
  completed: boolean;
  last_lesson: number;
  last_position: number;
  updated_at: string;
}

export interface VideoSummary {
  /** 0.90: the user's own notes or files exist (admins; database only) */
  has_notes?: boolean;
  id: number;
  title: string;
  author: string | null;
  lesson_count: number;
  chapter_count: number;
  /** of the lessons whose length is known (0: none known) */
  duration_s: number;
  total_size: number;
  cover_url: string;
  library_id: number;
  is_dump: boolean;
  added_at: string | null;
  missing: boolean;
  /** one category of the user's list (Admin → Libraries → Video course categories), null = none */
  category: string | null;
  progress: VideoCourseProgress | null;
}

/** the AI's category proposal for a course (admins): a name of the list, waiting for the user */
export interface VideoCategoryAi {
  category: string;
  confidence: number | null;
  reason: string;
  at: string | null;
}

/** GET /admin/video-categories/ai (and the batch, accept-all answers) */
export interface VideoCategoryAiReview {
  items: (VideoCategoryAi & { id: number; title: string; author: string | null; is_dump: boolean })[];
  /** courses without a category the batch would ask (never asked) */
  eligible: number;
  /** courses only "ask again" adds (the AI had nothing, or the user rejected it) */
  again: number;
  proposals: number;
  job: string | null;
  ai: boolean;
  queued?: number;
  accepted?: number;
}

/** GET /video-categories (and every admin change of the list) */
export interface VideoCategoriesInfo {
  categories: { name: string; courses: number }[];
  uncategorized: number;
  courses_changed?: number;
}

/** POST /videos/{id}/describe-ai: a proposal for the Edit dialog, nothing saved */
export interface VideoAiProposal {
  description: string | null;
  category: string | null;
  /** the category is a NEW name (no category of the list fits): added to the list on Save */
  category_new?: boolean;
  /** the user chose the course's category: the AI proposes none */
  category_kept: boolean;
}

export interface VideoSubtitle {
  n: number;
  lang: string;
  url: string;
  /** the file's name, its SRT download, and whether the app made it with Whisper (admins only) */
  name?: string;
  srt_url?: string;
  generated?: boolean;
  /** how the app made it: "whisper" (transcribed) or "embedded" (extracted from the video file); null = not the app's;
   * "youtube" (the author's subtitles from YouTube) or "youtube_auto" (YouTube's automatic captions) */
  source?: "whisper" | "embedded" | "youtube" | "youtube_auto" | "youtube_translated" | null;
  /** YouTube's automatic captions the app downloaded: labelled "YT auto" for every viewer */
  yt_auto?: boolean;
  /** YouTube's machine translation the app downloaded: labelled "YT translation" for every viewer */
  yt_translated?: boolean;
}

/** Admin → Libraries → Subtitles (Whisper), GET/PUT /admin/whisper (never the API key itself) */
export interface WhisperSettings {
  url: string;
  model: string;
  /** "" = Whisper detects the language */
  language: string;
  api_key_set: boolean;
  api_key_hint: string;
  configured: boolean;
  ffmpeg: boolean;
}

/** Admin → Libraries → Video course covers, GET/PUT /admin/video-covers */
export interface VideoCoverSettings {
  mode: "frame" | "name";
  ffmpeg: boolean;
}

/** GET /videos/{id}/subtitles/job */
export interface SubtitleJob {
  id: number;
  status: string;
  progress: number;
  total: number;
  message: string | null;
  lessons: string[] | null;
  overwrite: boolean;
  mode: "auto" | "extract" | "best";
  /** 0.90: the user pressed "Stop": the job finishes its current step */
  stop_requested?: boolean;
  /** "video_subtitles" (Whisper / extraction) or "video_youtube_subs" (from YouTube) */
  type?: string;
  language?: string | null; // the request's choice ("" = automatic); absent = the course's / the setting's language
  finished_at: string | null;
}

/** where the user is in a lesson, a podcast episode or a saved video */
export interface PlayedPlace {
  position: number;
  completed: boolean;
  updated_at: string;
  /** only while this browser's place is on its way to the server: the time stamp of the server's place it started from
   *  ("" = none) */
  from?: string;
}

export interface VideoLesson {
  idx: number;
  chapter: number;
  title: string;
  /** 0 = not known yet */
  duration_s: number;
  size: number;
  ext: string;
  mime: string;
  key: string;
  name: string;
  /** the file's path in the course (the manual lesson order is stored by it) */
  rel_path: string;
  /** the title is the user's own, not the one from the file's name */
  title_own?: boolean;
  url: string;
  /** the lesson's frame thumbnail (null: "cover from the name", not made yet, or the file is unreadable) */
  thumb_url?: string | null;
  subtitles: VideoSubtitle[];
  /** subtitle streams inside the file as a subtitle job's probe found them (null = not probed) */
  embedded?: { text: string[]; bitmap: number } | null;
  progress: PlayedPlace | null;
  /** 0.90: the file has no picture (a recorded talk, an MP3 in a course): the list shows an audio mark, not a frame */
  audio_only?: boolean;
}

export type AttachmentKind = "pdf" | "text" | "image" | "html" | "zip" | "download";

export interface VideoAttachment {
  path: string;
  name: string;
  folder: string;
  size: number;
  ext: string;
  kind: AttachmentKind;
  /** chapter index, null = the course's */
  chapter: number | null;
  url: string | null;
  download_url: string | null;
}

export interface VideoChapter {
  idx: number;
  title: string;
  /** relative to the course folder; "" = the course folder itself (videos lying directly in it) */
  folder: string;
}

export interface VideoDetail extends VideoSummary {
  capabilities?: LibraryCapabilities;
  description: string | null;
  is_folder: boolean;
  error: string | null;
  trashed: boolean;
  library_name: string;
  locked: string[];
  stamp: string;
  /** the user's lesson order (null = automatic) and what the automatic rule gives now */
  lesson_order: "name" | "date" | "manual" | null;
  lesson_order_auto: "name" | "date";
  /** the course's subtitle language (null = the default) and the ZIP of all its subtitles */
  subtitle_language?: string | null;
  subtitles_zip_url?: string;
  /** the course cover: its own choice (null = as in the settings), the settings' default, where the picture
   * comes from ("folder" = a picture in the course folder, always shown) */
  cover_mode?: "frame" | "name" | null;
  cover_mode_default?: "frame" | "name";
  cover_source?: "folder" | "placeholder";
  /** admins only: whether frames can be grabbed, and whether some are still to be made */
  thumbs?: { ffmpeg: boolean; pending: boolean };
  /** admins only: whether subtitles can be made */
  whisper?: { configured: boolean; ffmpeg: boolean; default_language: string };
  /** admins only: whether subtitles can be read from YouTube (yt-dlp installed) */
  youtube?: { available: boolean };
  chapters: VideoChapter[];
  lessons: VideoLesson[];
  attachments: VideoAttachment[];
  attachments_truncated: boolean;
  files_base: string | null;
  path: string | null;
  books?: LinkedBook[];
  book_suggestions?: BookSuggestion[];
  destination?: string | null;
  /** admins: the AI's category proposal waiting (null: none) */
  category_ai?: VideoCategoryAi | null;
}

export interface DumpVideo extends VideoSummary {
  rel_path: string;
  is_folder: boolean;
  error: string | null;
  attachment_count: number;
  destination: string | null;
  locked: string[];
  /** the AI's category proposal: the card's select shows it, the accept applies it */
  category_ai?: VideoCategoryAi | null;
}

export interface BookVideos {
  linked: VideoSummary[];
  suggested: { course_id: number; source: "name" | "ai"; confidence: number | null; note: string | null; course: VideoSummary }[];
}

export interface ZipListing {
  members: { name: string; size: number; dir: boolean; kind: AttachmentKind | "dir"; encrypted: boolean; safe: boolean }[];
  total: number;
  truncated: boolean;
  error: string | null;
}

/** Admin -> Tools -> "Publisher names" (GET /admin/publisher-names, services/publisher_names.py) */
export interface PublisherNameGroup {
  key: string;
  rule: string | null;
  name: string | null;
  variants: { name: string; count: number }[];
  changes: number;
  locked: number;
}

/** Admin -> Tools -> "Book authors" (services/book_author_names.py) */
export interface BookAuthorsPlan {
  pending: boolean;
  locked: { comic_id: number; title: string; file_name: string; names: string[]; proposed: string[] }[];
}

export interface PublisherNamesPlan {
  pending: boolean;
  auto: PublisherNameGroup[];
  merges: PublisherNameGroup[];
  similar: PublisherNameGroup[];
  locked: { key: string; kind: "comic" | "item"; id: number; comic_id: number; label: string; value: string; proposed: string | null }[];
  /** a place only ("place") or places / a series name in it ("places"); never changed without a click */
  unclear: {
    key: string;
    name: string;
    reason: "place" | "places";
    proposal: string | null;
    variants: { name: string; count: number }[];
    books: number;
    locked: number;
    comic_id: number;
    label: string;
  }[];
  fixes: {
    id: number;
    key: string;
    kind: string;
    name: string | null;
    variants: { name: string; count: number }[];
    comics: number;
    items: number;
    created_at: string | null;
    undone_at: string | null;
  }[];
  /** comic (not book) publishers the shared publisher list writes another way; a click queues the publisher merge */
  listed_comics?: { key: string; name: string; target: string; comics: number; parent: string | null }[];
}

/** Admin -> Tools -> "Book names" (GET /admin/book-names, services/book_titles.py) */
export interface BookNameRow {
  comic_id: number;
  series_id: number | null;
  file_name: string;
  title: string | null;
  series: string | null;
  new_title: string;
  new_series: string;
  edition: string | null;
  source: string | null;
  locked: string[];
}

export interface BookRenameRow {
  id: number;
  comic_id: number;
  old_title: string | null;
  new_title: string | null;
  old_series: string | null;
  new_series: string | null;
  source: string | null;
  by: string | null;
  at: string | null;
}

export interface BookNamesPlan {
  review: BookNameRow[];
  renames: BookRenameRow[];
  ai: { job: string | null; answers: number };
}

/** 0.79: a universe of books with its number of series and books (GET /books/universes). */
export interface BookUniverse {
  name: string;
  series: number;
  books: number;
}

/** the read-later queue and the favourites (api/lists.py): what an item can be. */
export type ListKind = "series" | "comic" | "audiobook" | "video";

/** One item of the queue or the favourites: the summary its card already shows. */
export interface ListItem {
  kind: ListKind;
  id: number;
  added_at: string;
  /** the queue only: 1 = next */
  position?: number;
  comic?: ComicSummary;
  series?: SeriesSummary;
  /** a series: the comic to read next (the first one again when everything is read: ``again``) */
  next?: ComicSummary | null;
  again?: boolean;
  audiobook?: AudiobookSummary;
  video?: VideoSummary;
}

/** One thing's place in the user's lists (GET /lists/marks/{kind}/{id}). */
export interface ListMarks {
  kind: ListKind;
  id: number;
  queued: boolean;
  position: number | null;
  favorite: boolean;
  /** false: it cannot go into a list (in the Dump, in the trash) */
  allowed: boolean;
}

export interface ListsHome {
  queue: ListItem[];
  queue_total: number;
  favorites: ListItem[];
  favorites_total: number;
}

/** one OpenRouter model of the picker (GET /admin/ai/models, POST /setup/ai/test): USD per 1M tokens. */
export interface OpenRouterModel {
  id: string;
  name: string;
  context_length: number | null;
  input_per_m: number | null;
  output_per_m: number | null;
  image: boolean;
  free: boolean;
  web_search_price: number | null;
}

// --- podcasts (api/podcasts.py) ---------------------------------------------------------------------------------

export interface PodcastProgress {
  done: number;
  total: number;
  /** idx of the episode heard last, and where in it */
  last_episode: number;
  last_position: number;
  /** the episode heard last is not finished ("Continue" on Home) */
  in_progress: boolean;
  updated_at: string;
}

export interface PodcastSummary {
  id: number;
  title: string;
  /** the host */
  author: string | null;
  episode_count: number;
  duration_s: number;
  total_size: number;
  cover_url: string;
  library_id: number;
  is_dump: boolean;
  added_at: string | null;
  missing: boolean;
  progress: PodcastProgress | null;
}

export interface PodcastMedia {
  name: string;
  ext: string;
  mime: string;
  size: number;
  duration_s: number;
  url: string;
}

export interface PodcastEpisode {
  /** 0 = the oldest */
  idx: number;
  key: string;
  title: string;
  number: number | null;
  /** YYYY-MM-DD from the name or the tags, else the file's own date (``date_from_file``) */
  date: string | null;
  date_from_file: boolean;
  duration_s: number;
  audio: PodcastMedia | null;
  video: PodcastMedia | null;
  /** the audio is the app's checked extract of this video: "Delete the video, keep the audio" is offered */
  extracted: boolean;
  /** the extract kept the video's sound as it is (false: converted to AAC) */
  extract_copied: boolean | null;
  progress: PlayedPlace | null;
}

export interface PodcastDetail extends PodcastSummary {
  capabilities?: LibraryCapabilities;
  description: string | null;
  error: string | null;
  trashed: boolean;
  library_name: string;
  locked: string[];
  /** how the episodes are in time order: "date" | "number" | "name" | "file_date" */
  order_rule: string;
  oldest_first: boolean;
  episodes: PodcastEpisode[];
  path: string | null;
  /** admins */
  cover_source?: string;
  ffmpeg?: boolean;
  extract_job?: { id: number; status: string } | null;
  /** Dump only: where "Accept" puts it */
  destination?: string | null;
}

export interface DumpPodcast extends PodcastSummary {
  rel_path: string;
  error: string | null;
  video_count: number;
  destination: string | null;
  locked: string[];
}

// --- saved articles (backend api/articles.py) --------------------------------------------------------------------

/** One row of the Articles list (``GET /articles``). Dates are UTC ISO strings. */
export interface ArticleItem {
  id: number;
  title: string;
  site: string | null;
  url: string | null;
  saved_at: string | null;
  published_at: string | null;
  read: boolean;
  read_at: string | null;
  /** how far the reader got (0..1) */
  percentage: number | null;
  /** when that was saved (`from`: PlayedPlace); `again`: read before, and read on since */
  place_at: string | null;
  from?: string;
  again?: boolean;
  words: number;
  source: "url" | "bookmarklet" | "file-md" | "file-mhtml";
  missing: boolean;
  has_mhtml: boolean;
}

export interface ArticleList {
  items: ArticleItem[];
  total: number;
  library_id: number | null;
  /** the server may fetch pages (setting article_fetch) */
  fetch: boolean;
  /** nothing matches the search, these resemble the text */
  similar?: boolean;
}

export interface ArticleDetail extends ArticleItem {
  byline: string | null;
  excerpt: string | null;
  language: string | null;
  images: number;
  images_skipped: number;
  /** pictures left as links to their web addresses (a dropped file, fetching off) */
  remote_images?: number;
  original_name: string | null;
  library_id: number;
  /** an admin or the person who saved it: rename and delete */
  can_change: boolean;
  stamp: string;
  path: string | null;
}

/** what saving a page answers: the job that fetches or files it (and the article when it is filed at once) */
export interface ArticleSaved {
  job_id?: number | null;
  article_id?: number | null;
}

export type ArticleFilter = "all" | "unread" | "read";
export type ArticleSort = "saved" | "published";

export interface ArticleKindleCheck {
  ok: boolean;
  reason?: string;
  setup?: "smtp" | "address";
  size?: number;
  max_mb?: number;
}

export const articleApi = {
  /** ``similar``: when nothing matches ``q``, the articles that resemble it (flagged in the answer) */
  list: (p: { q?: string; similar?: boolean; filter?: ArticleFilter; sort?: ArticleSort; offset?: number; limit?: number }) => {
    const qs = new URLSearchParams();
    if (p.q) qs.set("q", p.q);
    if (p.q && p.similar) qs.set("similar", "true");
    if (p.filter && p.filter !== "all") qs.set("filter", p.filter);
    if (p.sort && p.sort !== "saved") qs.set("sort", p.sort);
    if (p.offset) qs.set("offset", String(p.offset));
    qs.set("limit", String(p.limit ?? 50));
    return api.get<ArticleList>(`/articles?${qs}`);
  },
  get: (id: number) => api.get<ArticleDetail>(`/articles/${id}`),
  content: (id: number) => api.get<{ html: string; stamp: string }>(`/articles/${id}/content`),
  setRead: (id: number, read: boolean) => api.put<ArticleItem>(`/articles/${id}/state`, { read }),
  /** `based_on`: the time stamp of the place the page started from (placeKeeper.ts) */
  savePlace: (id: number, body: { percentage: number; based_on: string }) =>
    api.save<ArticleItem & { elsewhere?: boolean }>(`/articles/${id}/state`, body, "PUT"),
  rename: (id: number, title: string) => api.patch<{ ok: boolean; title: string }>(`/articles/${id}`, { title }),
  remove: (id: number) => api.del<{ ok: boolean; trash_id: number | null }>(`/articles/${id}`),
  save: (url: string, again = false) => api.post<ArticleSaved>("/articles", { url, again }),
  capture: (body: { url: string; title?: string; html?: string; again?: boolean }) =>
    api.post<ArticleSaved>("/articles/capture", body),
  storePictures: (id: number) => api.post<{ job_id: number | null }>(`/articles/${id}/pictures`),
  originalLink: (id: number) => api.post<{ url: string }>(`/articles/${id}/original/link`),
  kindleCheck: (id: number) => api.get<ArticleKindleCheck>(`/articles/${id}/kindle`),
  sendKindle: (id: number) => api.post<{ job_id: number | null }>(`/articles/${id}/kindle`),
  epubUrl: (id: number) => `/api/articles/${id}/epub`,
  originalDownloadUrl: (id: number) => `/api/articles/${id}/original/download`,
};

// --- EXPERIMENTAL Watch later (api/watch_later.py) -------------------------------------------------------------------

export type WatchFilter = "all" | "unwatched" | "watched";
export type WatchStatus = "queued" | "downloading" | "ready" | "failed" | "stopped";

/** One row of the Watch later list (``GET /watch-later``). Dates are UTC ISO strings. */
export interface WatchItem {
  id: number;
  video_id: string;
  title: string;
  channel: string | null;
  url: string;
  /** the start of YouTube's description (links, hashtags and timestamps left out) */
  short: string;
  duration_s: number;
  upload_date: string | null;
  saved_at: string | null;
  status: WatchStatus;
  error: string | null;
  /** a running download: percent and the job's message */
  progress: { percent: number; message: string | null } | null;
  height: number;
  missing: boolean;
  thumb_url: string | null;
  watched: boolean;
  position: number;
  has_summary: boolean;
}

export interface WatchList {
  items: WatchItem[];
  total: number;
  library_id: number | null;
  /** downloads switched on (watch_later_download) */
  download: boolean;
  /** this user may save (an administrator, downloads on, a library) */
  can_save: boolean;
  quality: number;
  qualities: number[];
  /** the install's default list style (watch_later_style) */
  style: string;
  styles: string[];
}

export interface WatchSubtitle {
  n: number;
  lang: string;
  source: "youtube" | "youtube_auto" | null;
  yt_auto: boolean;
  url: string;
  srt_url: string;
  name: string;
}

export interface WatchSummary {
  html: string;
  markdown: string;
  prompt: string | null;
  language: string | null;
  at: string | null;
}

export interface WatchDetail extends WatchItem {
  description: string | null;
  language: string | null;
  quality: number;
  width: number;
  vcodec: string | null;
  acodec: string | null;
  file_size: number;
  ext: string;
  mime: string;
  video_url: string | null;
  download_url: string | null;
  subtitles: WatchSubtitle[];
  summary: WatchSummary | null;
  summary_job: number | null;
  /** when the position was saved last (`from`: PlayedPlace) */
  updated_at: string | null;
  from?: string;
  can_change: boolean;
  library_id: number;
  path: string | null;
}

export interface WatchSaved {
  id: number;
  job_id: number | null;
  /** e.g. "Only this video is saved, not the playlist it was opened from" */
  note: string | null;
}

export interface WatchPrompt {
  prompt: string;
  default: string;
  saved: boolean;
  languages: Record<string, string>;
}

export interface WatchAdminStatus {
  ytdlp: string | null;
  deno: boolean;
  ffmpeg: boolean;
  cookies: { present: boolean; uploaded_at: string | null; lines: number | null };
  library: boolean;
  download: boolean;
}

export const watchApi = {
  list: (p: { q?: string; filter?: WatchFilter; offset?: number; limit?: number }) => {
    const qs = new URLSearchParams();
    if (p.q) qs.set("q", p.q);
    if (p.filter && p.filter !== "all") qs.set("filter", p.filter);
    if (p.offset) qs.set("offset", String(p.offset));
    qs.set("limit", String(p.limit ?? 50));
    return api.get<WatchList>(`/watch-later?${qs}`);
  },
  get: (id: number) => api.get<WatchDetail>(`/watch-later/${id}`),
  save: (body: { url: string; quality?: number; title?: string; again?: boolean }) => api.post<WatchSaved>("/watch-later", body),
  retry: (id: number) => api.post<{ id: number; job_id: number | null }>(`/watch-later/${id}/retry`),
  setWatched: (id: number, watched: boolean) => api.put<WatchItem>(`/watch-later/${id}/state`, { watched }),
  remove: (id: number) => api.del<{ ok: boolean; trash_id: number | null }>(`/watch-later/${id}`),
  prompt: () => api.get<WatchPrompt>("/watch-later-prompt"),
  summarise: (id: number, body: { prompt: string; language: string; save_default: boolean; provider?: string }) =>
    api.post<{ job_id: number | null }>(`/watch-later/${id}/summary`, body),
  summaryUrl: (id: number) => `/api/watch-later/${id}/summary.md`,
  admin: () => api.get<WatchAdminStatus>("/watch-later-admin"),
  putCookies: (text: string) => api.put<{ ok: boolean; cookies: WatchAdminStatus["cookies"] }>("/watch-later-admin/cookies", { text }),
  deleteCookies: () => api.del<{ ok: boolean; cookies: WatchAdminStatus["cookies"] }>("/watch-later-admin/cookies"),
};
