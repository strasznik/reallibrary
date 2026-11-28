// 0.71: the series page's table view: one row per item (a book with all its formats and attachments stays
// ONE row), columns title, file type, size, pages, sortable by a click on the header. Pure (no i18n, no React), so
// scripts/test-series-table.mjs checks it with Node.

import type { PageFacts, PagesKind } from "./bookPages";

export type SeriesView = "covers" | "table";
export type SortKey = "title" | "type" | "size" | "pages";
export type SortDir = "asc" | "desc";
export interface Sort {
  key: SortKey;
  dir: SortDir;
}

/** What a row needs from a series item (GET /series/{id} "comics" and "specials") */
export interface TableItem {
  id: number;
  file_name: string;
  file_ext?: string;
  file_size?: number;
  page_count: number;
  /** what page_count counts and an e-book's estimated pages (bookPages.ts) */
  pages_kind?: PagesKind | null;
  est_pages?: number | null;
  /** Books: every format of the book, its own file first */
  book_formats?: { type: string; comic_id: number; size: number; pages?: number; pages_kind?: PagesKind | null; est_pages?: number | null }[];
  attachments?: number;
}

export interface TableFile {
  comicId: number;
  type: string;
  size: number;
  /** page_count: real pages, an EPUB's chapters, 1 for other e-books (see pages_kind) */
  pages: number;
  pages_kind?: PagesKind | null;
  est_pages?: number | null;
}

/** The facts of one file for bookPages.pagesShown (an older answer without the kind: by the file type). */
export function fileFacts(f: TableFile): PageFacts {
  return { page_count: f.pages, pages_kind: f.pages_kind, est_pages: f.est_pages, file_ext: `.${f.type.toLowerCase()}` };
}

/** pages_kind / est_pages of an answer that has them (absent keys stay absent). */
function facts(x: { pages_kind?: PagesKind | null; est_pages?: number | null }): Pick<TableFile, "pages_kind" | "est_pages"> {
  return x.pages_kind === undefined ? {} : { pages_kind: x.pages_kind, est_pages: x.est_pages ?? null };
}

export interface TableRow<T extends TableItem = TableItem> {
  item: T;
  /** shown and sorted: "#5 – Title" (the caller makes it, numbers and titles are translated) */
  label: string;
  /** the item's own file first, then the book's other formats */
  files: TableFile[];
  attachments: number;
  /** files that go to the trash with it when "with its other formats and attachments" is ticked */
  otherFiles: number;
}

export const VIEW_KEY = "rc-series-view";

export function fileType(ext: string | undefined, fileName: string): string {
  const e = ext || (fileName.includes(".") ? fileName.slice(fileName.lastIndexOf(".")) : "");
  return e.replace(/^\./, "").toUpperCase();
}

export function tableRows<T extends TableItem>(items: T[], label: (item: T) => string): TableRow<T>[] {
  return items.map((item) => {
    const files: TableFile[] = item.book_formats?.length
      ? item.book_formats.map((f, i) => ({
          comicId: f.comic_id,
          type: f.type,
          size: f.size,
          // older answers had no pages per format: the book's own count for its own file
          pages: f.pages ?? (i === 0 ? item.page_count : 0),
          ...facts(f),
        }))
      : [{ comicId: item.id, type: fileType(item.file_ext, item.file_name), size: item.file_size ?? 0, pages: item.page_count, ...facts(item) }];
    const attachments = item.attachments ?? 0;
    return { item, label: label(item) || item.file_name, files, attachments, otherFiles: files.length - 1 + attachments };
  });
}

const REFLOWABLE = /^(EPUB|KEPUB|MOBI|AZW3?|PRC|PDB|FB2|FB2\.ZIP|TXT|RTF|DOCX|ODT|HTML?)$/;

/** bookPages.pagesSortValue for a row's file (kept here: this module imports nothing at run time). */
function sortPages(f: TableFile): number {
  const real = f.pages_kind ? f.pages_kind === "pages" : !REFLOWABLE.test(f.type);
  return real ? f.pages : (f.est_pages ?? 0);
}

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

function compare(a: TableRow, b: TableRow, key: SortKey): number {
  switch (key) {
    case "title":
      return collator.compare(a.label, b.label) || collator.compare(a.item.file_name, b.item.file_name);
    case "type":
      return collator.compare(a.files.map((f) => f.type).join("/"), b.files.map((f) => f.type).join("/"));
    case "size":
      return a.files[0].size - b.files[0].size;
    case "pages":
      // an e-book by its estimated pages (unknown: 0), never an EPUB's chapters against a PDF's pages
      return sortPages(a.files[0]) - sortPages(b.files[0]);
  }
}

/** Sorted copy (stable: ties keep the series order); ``null`` = the series order as the server sends it. */
export function sortRows<R extends TableRow>(rows: R[], sort: Sort | null): R[] {
  if (!sort) return rows;
  const sign = sort.dir === "asc" ? 1 : -1;
  return rows
    .map((row, i) => ({ row, i }))
    .sort((a, b) => sign * compare(a.row, b.row, sort.key) || a.i - b.i)
    .map((x) => x.row);
}

/** A click on a header: ascending, then descending, then back to the series order. Size and pages start with the
 *  biggest (the one to compare against). */
export function nextSort(current: Sort | null, key: SortKey): Sort | null {
  const first: SortDir = key === "size" || key === "pages" ? "desc" : "asc";
  if (!current || current.key !== key) return { key, dir: first };
  if (current.dir === first) return { key, dir: first === "asc" ? "desc" : "asc" };
  return null;
}

/** The view remembered on this device (storage may be missing or throw: private mode, blocked site data). */
export function readView(storage: Pick<Storage, "getItem"> | undefined): SeriesView {
  try {
    return storage?.getItem(VIEW_KEY) === "table" ? "table" : "covers";
  } catch {
    return "covers";
  }
}

export function writeView(storage: Pick<Storage, "setItem"> | undefined, view: SeriesView): void {
  try {
    storage?.setItem(VIEW_KEY, view);
  } catch {
    /* storage unavailable */
  }
}
