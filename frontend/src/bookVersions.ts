/**
 * 0.59 (one book can be in the same format in 3 different qualities, marked with an icon so the reader can choose
 * which one to read): what the book page shows about quality versions (backend: services/book_versions.py and
 * services/book_quality.py). Pure functions: the translator comes in as ``t`` (scripts/test-book-versions.mjs).
 */
import type { BookFile, VersionFamily } from "./api";

type T = (text: string, params?: Record<string, string | number>) => string;

/** label -> its English name (the UI translates it) */
export const QUALITY_NAMES: Record<string, string> = {
  high: "High quality",
  medium: "Medium quality",
  low: "Low quality",
  "4k": "4K",
  hd: "HD",
  sd: "SD",
  digital: "Digital (text)",
  scan_hd: "HD scan",
  scan: "Scanned",
  retail: "Retail",
  converted: "Converted",
  ocr: "OCR",
};

/** what the user may pick: Low / Medium / High first, then the automatic names (backend: OWNER_LABELS) */
export const OWNER_CHOICES = ["high", "medium", "low", "4k", "hd", "sd", "digital", "scan_hd", "scan", "retail", "converted", "ocr"];

/** the same order as the backend's SCORE: what makes the default version */
const SCORE: Record<string, number> = { high: 100, "4k": 90, digital: 85, retail: 85, hd: 75, scan_hd: 70, medium: 50, sd: 40, converted: 40, scan: 30, ocr: 20, low: 10 };

export type Tone = "good" | "mid" | "weak" | "unknown";

/** the badge's colour: good (the best kinds), mid, weak; unknown = not measured / nothing to tell */
export function tone(label: string | null | undefined): Tone {
  if (!label || !(label in SCORE)) return "unknown";
  const s = SCORE[label];
  return s >= 70 ? "good" : s >= 40 ? "mid" : "weak";
}

export function qualityName(label: string | null | undefined, t: T): string {
  return label && QUALITY_NAMES[label] ? t(QUALITY_NAMES[label]) : t("Quality not known");
}

/** What a file's quality is called and where each name comes from (backend: book_versions.quality_dict):
 *  the user's label alone; else the automatic label with the size label next to it; else the size label (versions
 *  of one format by their size: the largest "high", the smallest "low"); nothing known = no chip. */
export interface QualityChip {
  label: string;
  by: "owner" | "auto" | "size";
}

export function qualityChips(q: { owner?: string | null; auto?: string | null; size?: string | null } | null | undefined): QualityChip[] {
  if (!q) return [];
  if (q.owner) return [{ label: q.owner, by: "owner" }];
  const out: QualityChip[] = [];
  if (q.auto) out.push({ label: q.auto, by: "auto" });
  if (q.size) out.push({ label: q.size, by: "size" });
  return out;
}

const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

/** One short line: what the automatic label was measured from. */
export function basisText(basis: Record<string, unknown> | null | undefined, t: T): string {
  if (!basis) return "";
  const parts: string[] = [];
  if (basis.kind === "pdf") {
    const dpi = num(basis.dpi);
    if (dpi) parts.push(t("{n} dpi", { n: dpi }));
    if (num(basis.image_pages)) parts.push(t("scanned pages {n}/{total}", { n: num(basis.image_pages)!, total: num(basis.sampled) ?? 0 }));
    if (basis.ocr_text || (num(basis.text_pages) ?? 0) > 0) parts.push(t("text layer"));
  } else if (basis.kind === "epub") {
    if (basis.picture_book && num(basis.image_px)) parts.push(t("pictures {n} px", { n: num(basis.image_px)! }));
    parts.push(t("contents {n}", { n: num(basis.toc) ?? 0 }));
    if (num(basis.fonts)) parts.push(t("fonts {n}", { n: num(basis.fonts)! }));
    if (basis.cover) parts.push(t("cover"));
    const markers = Array.isArray(basis.markers) ? basis.markers.length : 0;
    if (markers) parts.push(t("conversion marks {n}", { n: markers }));
    if (basis.ocr_marker) parts.push(t("OCR program"));
  } else if (basis.kind === "pages") {
    const px = Array.isArray(basis.px) ? basis.px : [];
    if (px.length === 2) parts.push(`${px[0]}×${px[1]} px`);
  } else if (basis.kind === "error") {
    parts.push(t("could not be measured"));
  }
  return parts.join(" · ");
}

export interface FormatGroup {
  family: string;
  /** best first when the family has versions, else as the server listed them */
  files: BookFile[];
  /** two or more quality versions */
  info: VersionFamily | null;
}

/** The book's formats (attachments left out), one group per family, in the order the server listed them. */
export function formatGroups(files: BookFile[], versions: Record<string, VersionFamily> | undefined): FormatGroup[] {
  const out: FormatGroup[] = [];
  for (const f of files) {
    if (f.role === "attachment") continue;
    const family = f.family ?? f.file_ext.replace(/^\./, "");
    let g = out.find((x) => x.family === family);
    if (!g) {
      g = { family, files: [], info: versions?.[family] ?? null };
      out.push(g);
    }
    g.files.push(f);
  }
  for (const g of out) {
    if (!g.info) continue;
    const order = g.info.ids;
    g.files.sort((a, b) => (order.indexOf(a.id) + 1 || 99) - (order.indexOf(b.id) + 1 || 99));
  }
  return out;
}

/** Whether one more version of ``ext`` fits the book (backend: book_versions.check_room). */
export function canAddVersion(groups: FormatGroup[], family: string): boolean {
  const g = groups.find((x) => x.family === family);
  return !!g && g.files.length < (g.info?.max ?? 3);
}

/** how many formats (families) one book keeps (backend: book_versions.MAX_FORMATS) */
export const MAX_FORMATS = 4;

/** the family of a file type (backend: book_duplicates.FAMILIES) */
export function familyOf(ext: string): string {
  const e = ext.toLowerCase();
  const fam: Record<string, string> = {
    ".epub": "epub", ".kepub": "epub", ".mobi": "kindle", ".azw": "kindle", ".azw3": "azw3", ".prc": "kindle", ".pdb": "kindle",
    ".fb2": "fb2", ".fb2.zip": "fb2", ".djvu": "djvu", ".djv": "djvu", ".cbz": "pages", ".cbr": "pages", ".cb7": "pages", ".cbt": "pages",
  };
  return fam[e] ?? e.replace(/^\./, "");
}
