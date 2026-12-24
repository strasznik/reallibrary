import type { ComicQuality, ComicSummary, Format } from "./api";
import { pagesShown, type PageFacts } from "./bookPages";
import { locale, t, tn } from "./i18n";

const FORMAT_LABELS: Record<Format, string> = {
  issue: "Issue",
  one_shot: "One-shot",
  annual: "Annual",
  tpb: "TPB",
  omnibus: "Omnibus",
  story_arc: "Story Arc",
  manga: "Manga volume",
  artbook: "Artbook",
  book: "Book",
  attachment: "Attachment",
  unknown: "Unknown",
};

const MANGA_FORMAT_LABELS: Record<Format, string> = {
  issue: "Chapter",
  one_shot: "One-shot",
  annual: "Annual",
  tpb: "TPB",
  omnibus: "Omnibus",
  story_arc: "Story Arc",
  manga: "Volume",
  artbook: "Artbook",
  book: "Book",
  attachment: "Attachment",
  unknown: "Unknown",
};

export const FORMATS: Format[] = ["issue", "one_shot", "annual", "tpb", "omnibus", "story_arc", "manga", "artbook", "book", "unknown"];

/**
 * The formats a library of this kind offers (the server's models.KIND_FORMATS, 0.28): Books and Artbooks only
 * "book"; a story arc only in Comics; no "book" in Comics or Manga ("book" there means: file it in Books).
 * No kind (the Dump without a target): every format. A comic's current format stays pickable.
 */
const KIND_FORMATS: Record<string, Format[]> = {
  comic: ["issue", "one_shot", "annual", "tpb", "omnibus", "story_arc", "manga", "unknown"],
  manga: ["issue", "one_shot", "tpb", "omnibus", "manga", "unknown"],
  artbook: ["book"],
  book: ["book"],
  magazine: ["issue", "book"],  // "book" = an e-book issue (EPUB, MOBI)
};

export function formatsFor(kind?: string | null, current?: Format | null): Format[] {
  const list = (kind && KIND_FORMATS[kind]) || FORMATS;
  return current && !list.includes(current) && current !== "attachment" ? [...list, current] : list;
}
export const KIND_LABELS: Record<string, string> = { comic: "Comics", manga: "Manga", artbook: "Artbooks", book: "Books", audiobook: "Audiobooks", video: "Videos", magazine: "Magazines", podcast: "Podcasts", article: "Articles", watch_later: "YouTube" };

/** an audiobook's length, "12 h 05 min" / "4 min 10 s". */
export function hms(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h) return t("{h} h {m} min", { h, m: String(m).padStart(2, "0") });
  if (m) return t("{m} min {s} s", { m, s: s % 60 });
  return t("{s} s", { s });
}

/** A player clock: "1:02:03" / "2:03". */
export function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

/** Formats numbered as volumes ("Vol. 2"): collected editions and manga tankobon. */
export const VOLUME_FORMATS: Format[] = ["tpb", "omnibus", "story_arc", "manga"];

export function formatLabel(format: Format, kind?: string | null): string {
  return t((kind === "manga" ? MANGA_FORMAT_LABELS : FORMAT_LABELS)[format] ?? format);
}

/** "7", or "1–10" for a file that holds a range of chapters or volumes. */
export function numberText(c: { number: string | null; number_last?: string | null }): string {
  if (!c.number) return "";
  return c.number_last ? `${c.number}–${c.number_last}` : c.number;
}

export function numberLabel(
  c: Pick<ComicSummary, "number" | "number_kind" | "number_last" | "format"> & { run_volume?: number | null },
): string {
  const n = numberText(c);
  if (!n) return "";
  if (c.number_kind === "vol" || VOLUME_FORMATS.includes(c.format)) return t("Vol. {n}", { n });
  if (c.number_kind === "chapter") return t("Ch. {n}", { n });
  // a creative run of several volumes: the issue's volume year is part of its number ("2011 #1")
  if (c.run_volume) return `${c.run_volume} ${t("#{n}", { n })}`;
  return t("#{n}", { n });
}

/** "Deadpool (1997)": a series name always comes with its start year (two runs can share a name). */
/** 1.3: the years a series ran: "1995–2001", "2019–ongoing", or its start year alone (backend series_years.py). */
export function yearSpan(s: { year?: number | null; end_year?: number | null; ongoing?: boolean }): string | null {
  if (!s.year) return null;
  if (s.ongoing) return t("{year}–ongoing", { year: s.year });
  if (s.end_year && s.end_year > s.year) return `${s.year}–${s.end_year}`;
  return String(s.year);
}

export function seriesLabel(c: { series_name: string; series_year?: number | null }): string {
  return c.series_year ? `${c.series_name} (${c.series_year})` : c.series_name;
}

export function comicTitle(c: ComicSummary): string {
  const n = numberLabel(c);
  return [seriesLabel(c), n].filter(Boolean).join(" ");
}

/** A book is known by its own title ("The Quiet House"); comics, and books without one, by series + number. */
export function bookTitle(c: ComicSummary): string {
  return c.title?.trim() || comicTitle(c);
}

export function bytes(n: number): string {
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(v >= 100 ? 0 : 1)} ${units[i]}`;
}

/** A file's length as text: "329 pages", "~312 pages" (an e-book: estimated from its text), "19 chapters" (an
 *  EPUB without an estimate), or "" (nothing known: a MOBI's page count is always 1). Never an EPUB's chapters as
 *  pages. ``short``: the bare number for real pages (a table column). */
export function pagesLabel(p: PageFacts, short = false): string {
  const shown = pagesShown(p);
  if (!shown) return "";
  if (shown.unit === "estimate") return tn(shown.n, "~{n} page", "~{n} pages");
  if (shown.unit === "chapters") return tn(shown.n, "{n} chapter", "{n} chapters");
  return short ? String(shown.n) : t("{n} pages", { n: shown.n });
}

/** The tooltip of an estimated page count (undefined for real pages and chapters). */
export function pagesHint(p: PageFacts): string | undefined {
  return pagesShown(p)?.unit === "estimate" ? t("Estimated: 1800 characters per page") : undefined;
}

/** "Page 3 of 20", or "Chapter 3 of 19" for an EPUB (its reading position is a chapter). */
export function positionLabel(p: PageFacts, n: number, total: number): string {
  return pagesShown({ ...p, est_pages: null })?.unit === "chapters"
    ? t("Chapter {n} of {total}", { n, total })
    : t("Page {n} of {total}", { n, total });
}

/** "1988×3056 px" and "46 KB/page" — only the parts that are known (the server sends none for a reflowable
 *  e-book: its cover's pixels and bytes per chapter are no quality). */
export function qualityParts(q: ComicQuality | null | undefined): string[] {
  if (!q) return [];
  const parts: string[] = [];
  if (q.width && q.height) parts.push(`${q.width}×${q.height} px`);
  if (q.bytes_per_page) parts.push(t("{size}/page", { size: bytes(q.bytes_per_page) }));
  return parts;
}

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" });
}

/** A file's own date, day only ("14.07.2017"); "—" when unknown. */
export function fileDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleDateString(locale(), { dateStyle: "medium" });
}

/** Which of the dates is the newest (more than a minute apart); null when unknown or equal. */
export function newestIndex(dates: (string | null | undefined)[]): number | null {
  const times = dates.map((d) => (d ? Date.parse(d) : NaN));
  const known = times.filter((x) => Number.isFinite(x));
  if (known.length < 2) return null;
  const max = Math.max(...known);
  if (known.filter((x) => max - x < 60_000).length > 1) return null; // a tie: nothing is newer
  return times.indexOf(max);
}

export function readState(c: ComicSummary): "read" | "reading" | "unread" {
  if (c.progress?.completed) return "read";
  if (c.progress && c.progress.page > 0) return "reading";
  return "unread";
}

export function progressFraction(c: ComicSummary): number {
  if (c.progress?.completed) return 1;
  if (!c.progress || c.page_count <= 1) return 0;
  return Math.min(1, (c.progress.page + 1) / c.page_count);
}

// values are English UI strings — pass them through t() when rendering
export const TAG_KIND_LABELS: Record<string, string> = {
  character: "Characters",
  team: "Teams",
  arc: "Story arcs",
  concept: "Concepts",
  location: "Locations",
  genre: "Genre",
  tag: "Tags",
};

export const CREATOR_LABELS: Record<string, string> = {
  author: "Author",
  writer: "Writer",
  penciller: "Penciller",
  artist: "Artist",
  inker: "Inker",
  colorist: "Colorist",
  letterer: "Letterer",
  cover: "Cover",
  editor: "Editor",
};

export const LANGUAGES: [string, string][] = [
  ["en", "English"],
  ["pl", "Polish"],
  ["ja", "Japanese"],
  ["de", "German"],
  ["fr", "French"],
  ["es", "Spanish"],
  ["it", "Italian"],
];

/** more language names, for the subtitle dialogs' language select only (not offered as a comic language). */
export const MORE_LANGUAGE_NAMES: [string, string][] = [
  ["uk", "Ukrainian"],
  ["ru", "Russian"],
  ["cs", "Czech"],
  ["sk", "Slovak"],
  ["nl", "Dutch"],
  ["pt", "Portuguese"],
];

/** languages only a file's name or script tells (backend data/languages.json): shown, never offered. */
const TOLD_LANGUAGE_NAMES: [string, string][] = [
  ["zh", "Chinese"],
  ["ko", "Korean"],
];

export function languageLabel(code: string | null | undefined): string {
  if (!code) return t("Unknown");
  const hit = [...LANGUAGES, ...MORE_LANGUAGE_NAMES, ...TOLD_LANGUAGE_NAMES].find(([c]) => c === code);
  return hit ? t(hit[1]) : code.toUpperCase();
}

export const LANGUAGE_SOURCES: Record<string, string> = {
  comicinfo: "from ComicInfo.xml",
  sidecar: "from the .comicvine.json file",
  filename: "detected from the file name",
  folder: "detected from the folder name",
  pdf_text: "detected from the PDF text",
  // 0.79: an e-book's own metadata, and its body text when that metadata names several languages or contradicts it
  epub: "from the book's metadata",
  mobi: "from the book's metadata",
  fb2: "from the book's metadata",
  opf: "from the book's metadata",
  epub_text: "detected from the book's text",
  mobi_text: "detected from the book's text",
  opf_text: "detected from the book's text",
  fb2_text: "detected from the book's text",
  title: "detected from the title",
  format: "from another format of the book",
  isbn: "from the book catalogues",
  isbn_group: "guessed from the ISBN",
  publisher: "guessed from the publisher",
  ocr: "detected by OCR",
  default: "assumed (OCR was not sure)",
  manual: "set by hand",
  ai: "suggested by AI",
};

/** 0.31: where a comic's ISBN came from (Comic.isbn_source) */
export const ISBN_SOURCES: Record<string, string> = {
  filename: "from the file name",
  epub: "from the EPUB",
  pdf: "from the PDF",
  mobi: "from the MOBI/AZW file",
  fb2: "from the FB2 file",
  comicinfo: "from ComicInfo.xml",
  indicia: "from the indicia page",
  ai: "picked by AI from the file's ISBNs",
  manual: "set by hand",
};

/** An ISBN-10 or -13 with a correct check digit, as its ISBN-13 digits; null otherwise (the server checks too). */
export function isbn13(value: string): string | null {
  const d = value.replace(/^\s*(urn:)?isbn(-1[03])?:?/i, "").replace(/[\s\-\u2010-\u2013]/g, "").toUpperCase();
  const check13 = (s: string) => String((10 - ([...s].reduce((n, c, i) => n + Number(c) * (i % 2 ? 3 : 1), 0) % 10)) % 10);
  if (/^97[89]\d{10}$/.test(d)) return check13(d.slice(0, 12)) === d[12] ? d : null;
  if (/^\d{9}[\dX]$/.test(d)) {
    const sum = [...d].reduce((n, c, i) => n + (10 - i) * (c === "X" ? 10 : Number(c)), 0);
    if (sum % 11) return null;
    const twelve = "978" + d.slice(0, 9);
    return twelve + check13(twelve);
  }
  return null;
}

/** 0.90: an ISSN as the server stores it ("NNNN-NNNC", check digit verified; "0000-0000" names no periodical), or
 *  null (backend services/issn.normalize_issn). */
export function issnNorm(value: string): string | null {
  const d = value.replace(/^\s*(urn:)?issn:?/i, "").replace(/[\s\-\u2010-\u2014]/g, "").toUpperCase();
  if (!/^\d{7}[\dX]$/.test(d) || d === "00000000") return null;
  const sum = [...d.slice(0, 7)].reduce((n, c, i) => n + (8 - i) * Number(c), 0);
  const check = (11 - (sum % 11)) % 11;
  return (check === 10 ? "X" : String(check)) === d[7] ? `${d.slice(0, 4)}-${d.slice(4)}` : null;
}

export function cx(...classes: (string | false | null | undefined)[]): string {
  return classes.filter(Boolean).join(" ");
}
