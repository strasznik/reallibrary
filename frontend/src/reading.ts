// 0.56: shelves, the yearly goal, reading stats and the search inside books: API types and the pure logic
// the pages share (checked by scripts/test-reading.mjs; Node runs this module directly, so no imports of the app).
import type { ComicSummary } from "./api";

export type ShelfStatus = "want" | "reading" | "read" | "dropped";
export const SHELF_STATUSES: ShelfStatus[] = ["want", "reading", "read", "dropped"];

/** English labels (keys of locales/pl.ts): "Chcę przeczytać", "Czytam", "Przeczytane", "Porzucone". */
export const STATUS_LABELS: Record<ShelfStatus, string> = {
  want: "Want to read",
  reading: "Reading",
  read: "Read",
  dropped: "Dropped",
};

export interface OwnShelf {
  id: number;
  name: string;
  count: number;
  /** library id -> its books on the shelf */
  libraries?: Record<string, number>;
}

export interface ShelfCounts {
  statuses: { key: ShelfStatus; count: number; libraries?: Record<string, number> }[];
  shelves: OwnShelf[];
}

/** The lists that show a shelf's books: a list shows one library, so one per library, the fullest first. */
export function shelfPlaces(libraries: Record<string, number> | undefined, all: { id: number; name: string }[]): { id: number; name: string; count: number }[] {
  return all
    .map((l) => ({ id: l.id, name: l.name, count: libraries?.[l.id] ?? 0 }))
    .filter((l) => l.count > 0)
    .sort((a, b) => b.count - a.count);
}

export interface BookShelves {
  comic_id: number;
  status: ShelfStatus | null;
  /** picked by hand (false: it comes from the reading progress) */
  picked: boolean;
  shelf_ids: number[];
}

export interface ReadingStats {
  year: number;
  kind: string;
  goal: number | null;
  finished: number;
  /** those that are in the library; ``finished`` counts the deleted ones too */
  finished_books: (ComicSummary & { finished_on: string })[];
  per_month: number[];
  pages: number;
  estimated_pages: number;
  pages_per_month: number[];
  ebook_share: number;
  days_read: number;
  streak: number;
  longest_streak: number;
  hours: number[];
  log_since: string | null;
  today: string;
}

export type SnippetPiece = [string, boolean];

export interface SearchHit {
  unit: number;
  label: string | null;
  snippet: SnippetPiece[];
  match: string | null;
}

export interface SearchBook {
  comic_id: number;
  kind: "epub" | "pdf";
  file_ext: string;
  hits: SearchHit[];
  more: number;
  book: ComicSummary;
}

export interface SearchAnswer {
  query: string;
  books: SearchBook[];
  total_books: number;
  capped?: boolean;
}

export interface IndexStatus {
  indexed: number;
  no_text: number;
  failed: number;
  chars: number;
  size: number;
  pending: number;
  enabled: boolean;
}

/** What a picked status does to a book: the body of PUT /comics/{id}/shelves. Clicking the status the user picked
 *  takes it away; a status that comes from progress cannot be taken away here (null: nothing to send). */
export function statusClick(current: BookShelves | undefined, clicked: ShelfStatus): { status: string } | null {
  if (current?.status === clicked) return current.picked ? { status: "" } : null;
  return { status: clicked };
}

/** The goal bar: how far, and how many books the year's pace asks for by today (null without a goal). */
export function goalProgress(finished: number, goal: number | null, year: number, today: string) {
  if (!goal) return null;
  const start = Date.UTC(year, 0, 1);
  const end = Date.UTC(year + 1, 0, 1);
  const now = Date.parse(`${today}T12:00:00Z`);
  const elapsed = Math.max(0, Math.min(1, (now - start) / (end - start)));
  const expected = Math.floor(goal * elapsed);
  return {
    fraction: Math.min(1, finished / goal),
    expected,
    ahead: finished - expected,
    left: Math.max(0, goal - finished),
    done: finished >= goal,
  };
}

/** Where the reader opens a search hit: an EPUB at the chapter, looking for the matched word; a PDF at its page.
 *  Both readers save no position while they stay at the hit (a look, not reading). */
export function hitLink(fileId: number, kind: "epub" | "pdf", hit: SearchHit): string {
  if (kind === "pdf") return `/read/${fileId}?page=${hit.unit + 1}&from=search`;
  const qs = new URLSearchParams({ section: String(hit.unit) });
  if (hit.match) qs.set("find", hit.match);
  return `/read/${fileId}?${qs}`;
}

/** Bar heights in percent of the largest value (all zero: all zero). */
export function barHeights(values: number[]): number[] {
  const max = Math.max(0, ...values);
  return values.map((v) => (max > 0 ? Math.round((v / max) * 100) : 0));
}

/** The shelf filter's value for the list: a status key or an own shelf's id; "" = none. */
export function shelfParam(value: string, own: OwnShelf[]): string {
  if ((SHELF_STATUSES as string[]).includes(value)) return value;
  return own.some((s) => String(s.id) === value) ? value : "";
}
