// 0.56: send to reader (Kindle by e-mail, a KEPUB for Kobo) and imported highlights. Types of the /api/reader
// endpoints and the pure decisions the components show; scripts/test-send-to-reader.mjs checks them.

export interface KindleInfo {
  ok: boolean;
  reason?: string;
  /** what is missing first: the admin's SMTP server, or the user's own Kindle address */
  setup?: "smtp" | "address";
  too_big?: boolean;
  ext?: string;
  size?: number;
  /** the file's size inside an e-mail, what the limit is about */
  mailed?: number;
  convert?: string | null;
  max_mb?: number;
}

export interface KoboInfo {
  ok: boolean;
  reason?: string;
  ext?: string;
  convert?: string | null;
  ready?: boolean;
  file_id?: number;
  kepubify?: boolean;
}

export interface SendInfo {
  kindle: KindleInfo;
  kobo: KoboInfo;
  highlights: number;
}

export interface ReaderTools {
  kepubify: boolean;
  ebook_convert: boolean;
}

export interface MeReader {
  kindle_email: string;
  smtp_configured: boolean;
  from_addr: string;
  max_mb: number | null;
  tools: ReaderTools;
}

export interface SmtpSettings {
  host: string;
  port: number;
  security: "starttls" | "ssl" | "none";
  user: string;
  from_addr: string;
  max_mb: number;
  password_set: boolean;
  configured: boolean;
  amazon_max_mb: number;
  tools: ReaderTools;
}

export interface ReaderJob {
  id: number;
  type: string;
  status: "queued" | "running" | "done" | "failed" | "interrupted" | "stopped";
  message: string | null;
  progress?: number | null;
  total?: number | null;
}

export interface Highlight {
  id: number;
  comic_id: number | null;
  book_title: string;
  book_author: string | null;
  text: string;
  note: string | null;
  chapter: string | null;
  page: string | null;
  location: string | null;
  created_at: string | null;
  imported_at: string | null;
  source: "koreader" | "kindle" | "crosspoint";
}

export interface HighlightList {
  total: number;
  items: Highlight[];
}

export interface ImportedBook {
  title: string;
  author: string | null;
  comic_id: number | null;
  highlights: number;
}

export interface ImportResult {
  books: number;
  added: number;
  updated: number;
  unchanged: number;
  matched: ImportedBook[];
  unmatched: ImportedBook[];
}

type T = (text: string, params?: Record<string, string | number | null | undefined>) => string;

export const megabytes = (bytes: number): string => (bytes / 1024 / 1024).toFixed(1);

/** The Kindle button: enabled, or why not (translated with the given t). */
export function kindleState(info: KindleInfo | undefined, t: T): { enabled: boolean; hint: string } {
  if (!info) return { enabled: false, hint: "" };
  if (info.ok) {
    const type = (info.ext ?? "").replace(/^\./, "").toUpperCase();
    return {
      enabled: true,
      hint: info.convert
        ? t("Converted to EPUB, then sent by e-mail to your Kindle address")
        : t("Sent as {type} by e-mail to your Kindle address", { type }),
    };
  }
  if (info.setup === "smtp") return { enabled: false, hint: t("E-mail is not set up yet (an administrator does it in Admin → System → E-mail)") };
  if (info.setup === "address") return { enabled: false, hint: t("Add your Kindle address in My account first") };
  if (info.too_big && info.size != null)
    return {
      enabled: false,
      hint: t("The file is {size} MB, {mailed} MB in an e-mail; an e-mail may have at most {max} MB. Copy it over USB or use Amazon's Send to Kindle website.", {
        size: megabytes(info.size),
        mailed: megabytes(info.mailed ?? info.size),
        max: info.max_mb ?? "?",
      }),
    };
  return { enabled: false, hint: info.reason ? t(info.reason) : "" };
}

/** The Kobo button's label and what a click does: "download" (nothing to convert, or converted already) or
 *  "convert" (a job, then the download). */
export function koboState(info: KoboInfo | undefined, t: T): { enabled: boolean; action: "download" | "convert"; label: string; hint: string } {
  if (!info || !info.ok) return { enabled: false, action: "download", label: t("Download for Kobo"), hint: info?.reason ? t(info.reason) : "" };
  const kepub = info.ext === ".kepub.epub";
  return {
    enabled: true,
    action: info.ready ? "download" : "convert",
    label: kepub ? t("Download for Kobo (KEPUB)") : t("Download for Kobo"),
    hint: kepub
      ? t("KEPUB: Kobo's own reader shows page numbers and reading statistics. Copy it to the Kobo over USB.")
      : t("The plain EPUB (kepubify is not installed). Copy it to the Kobo over USB."),
  };
}

/** "page 12 · location 170-172 · Chapter 1" */
export function highlightWhere(h: Pick<Highlight, "page" | "location" | "chapter">, t: T): string {
  return [h.page && t("page {n}", { n: h.page }), h.location && t("location {n}", { n: h.location }), h.chapter]
    .filter(Boolean)
    .join(" · ");
}

/** One line after an import: "12 new, 3 updated, 40 already there; 1 book not in the library". */
export function importSummary(r: ImportResult, t: T): string {
  const parts = [t("{n} new", { n: r.added })];
  if (r.updated) parts.push(t("{n} updated", { n: r.updated }));
  if (r.unchanged) parts.push(t("{n} already there", { n: r.unchanged }));
  let out = parts.join(", ");
  if (r.unmatched.length) out += "; " + t("not found in the library: {titles}", { titles: r.unmatched.map((b) => b.title).join(", ") });
  return out;
}

/** Files the highlights import takes (the file input's accept). */
export const HIGHLIGHT_FILES = ".txt,.json,.md,.markdown,.lua";
/** Largest file read in the browser (a whole Kindle's clippings stay far below). */
export const HIGHLIGHT_MAX_BYTES = 15 * 1024 * 1024;
