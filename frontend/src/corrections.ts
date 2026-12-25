// The corrections review (components/Corrections.tsx; backend services/corrections.py): how an old and a new value read
// for a person, and which rows a click means. Pure (words come in as functions): scripts/test-corrections.mjs.

export type Values = Record<string, unknown>;

export interface CorrectionRow {
  id: number;
  entity: "comic" | "series" | "audiobook" | "course";
  entity_id: number;
  label: string;
  old: Values;
  new: Values;
  /** a server sentence (serverText) */
  reason: string;
  /** ticked by itself: false for a doubtful one and for a field the user locked */
  sure: boolean;
  /** its fields the user locked */
  locked: string[];
  status: "open" | "left" | "applied" | "undone";
}

export interface CorrectionKind {
  key: string;
  label: string;
  hint: string;
  count: number;
  sure: number;
  locked: number;
  /** the highest id of its rows: "every ticked one" means up to this one */
  newest: number;
  left: number;
  error: string | null;
}

export interface CorrectionRun {
  id: number;
  kind: string;
  label: string;
  by: string | null;
  at: string;
  applied: number;
  undone: number;
  notes: { label: string; reason: string; undo: boolean }[];
}

export interface Overview {
  kinds: CorrectionKind[];
  at: string | null;
  scanning: boolean;
  writing: boolean;
}

/** The page of the corrected item. */
export const PAGE_OF: Record<CorrectionRow["entity"], string> = {
  comic: "/comic", series: "/series", audiobook: "/audiobook", course: "/video",
};

/** English names of the fields (keys of locales/pl.ts); one missing here is shown as its column is called. */
export const FIELD_LABELS: Record<string, string> = {
  title: "Title", name: "Name", series_name: "Series", series: "Series", series_index: "Number", number: "Number",
  number_kind: "Kind of number", volume: "Volume", year: "Year", run_start: "Start year", month: "Month",
  publisher_name: "Publisher", format: "Format", edition: "Edition", edition_line: "Edition line", language: "Language",
  isbn: "ISBN", issn: "ISSN", summary: "Description", description: "Description", creators: "Creators",
  creators_json: "Creators", author: "Author", authors: "Creators", narrator: "Narrator", tags: "Tags",
  genres: "Genres", collected: "Collected issues", collected_json: "Collected issues", category: "Category",
  universe: "Universe", tracks: "Tracks", chapters: "Chapters", special: "Special", page_count: "Pages",
  print_pages: "Printed pages", cover_page: "Cover", number_last: "Last number", isbn_alternates: "Other ISBNs",
  reading_direction: "Reading direction", file_direction: "Page order in the file",
  part_of: "Part of", joined: "Joined with",
  own_notes: "My notes",
  variant_covers: "Variant covers",
};

const DIRECTIONS = { ltr: "Left to right", rtl: "Right to left" };
/** Stored codes a person reads as words. */
export const VALUE_LABELS: Record<string, Record<string, string>> = {
  number_kind: { issue: "Issue", vol: "Volume", chapter: "Chapter", none: "" },
  reading_direction: DIRECTIONS,
  file_direction: DIRECTIONS,
};

/** How a value of a field is said: the words that are not in the value itself. */
export interface Words {
  t: (text: string) => string;
  role: (key: string) => string;
  format: (key: string) => string;
  language: (code: string) => string;
}

export interface Change {
  field: string;
  /** "" = empty */
  old: string;
  new: string;
  /** entries of a list both sides share, left out of ``old`` and ``new`` */
  same: number;
}

const isDict = (v: unknown): v is Values => typeof v === "object" && v !== null && !Array.isArray(v);
const isEmpty = (v: unknown) => v === null || v === undefined || v === "" || (Array.isArray(v) && !v.length)
  || (isDict(v) && !Object.keys(v).length);

/** A column that holds JSON as text ("creators_json") is read as what it holds. */
function parsed(field: string, value: unknown): unknown {
  if (typeof value !== "string" || !field.endsWith("_json")) return value;
  try {
    return JSON.parse(value);
  } catch {
    return value;
  }
}

/** One value as text: a list with commas, a dict as "key: value; key: value". */
export function readable(field: string, value: unknown, words: Words): string {
  if (isEmpty(value)) return "";
  if (Array.isArray(value)) return value.map((v) => readable("", v, words)).filter(Boolean).join(", ");
  if (isDict(value)) {
    const people = field.startsWith("creators") || field === "authors";
    return Object.keys(value).filter((k) => !isEmpty(value[k]))
      .map((k) => `${people ? words.role(k) : k}: ${readable("", value[k], words)}`).join("; ");
  }
  if (typeof value === "boolean") return words.t(value ? "yes" : "no");
  const label = VALUE_LABELS[field]?.[String(value)];
  if (label !== undefined) return label && words.t(label);
  if (field === "format") return words.format(String(value));
  if (field === "language") return words.language(String(value));
  return String(value);
}

/** What a list or a dict lost and gained; what both sides share is only counted. */
function split(a: unknown, b: unknown): { old: unknown; new: unknown; same: number } {
  if (Array.isArray(a) && Array.isArray(b)) {
    const key = (v: unknown) => JSON.stringify(v);
    const [left, right] = [new Set(a.map(key)), new Set(b.map(key))];
    const old = a.filter((v) => !right.has(key(v)));
    const added = b.filter((v) => !left.has(key(v)));
    // the same entries in another order: the order is the change
    return old.length || added.length ? { old, new: added, same: b.length - added.length } : { old: a, new: b, same: 0 };
  }
  if (isDict(a) && isDict(b)) {
    const differs = (k: string) => JSON.stringify(a[k] ?? null) !== JSON.stringify(b[k] ?? null);
    const only = (v: Values) => Object.fromEntries(Object.entries(v).filter(([k]) => differs(k)));
    return { old: only(a), new: only(b), same: 0 };
  }
  return { old: a, new: b, same: 0 };
}

/** The fields of a correction that change, ready to show. */
export function changes(row: Pick<CorrectionRow, "old" | "new">, words: Words): Change[] {
  return Object.keys(row.new).filter((field) => JSON.stringify(row.old[field] ?? null) !== JSON.stringify(row.new[field] ?? null))
    .map((field) => {
      const part = split(parsed(field, row.old[field]), parsed(field, row.new[field]));
      return { field, old: readable(field, part.old, words), new: readable(field, part.new, words), same: part.same };
    });
}

export const fieldLabel = (field: string, t: Words["t"]): string =>
  field in FIELD_LABELS ? t(FIELD_LABELS[field]) : field.replace(/_json$/, "").replaceAll("_", " ");

// --- the ticks: a list of thousands is loaded page by page, so the ticks are "as proposed, but these" --------------

export interface Ticks {
  /** what is ticked without being named: nothing, every row that is sure, or every row */
  base: "none" | "sure" | "all";
  /** rows ticked by hand */
  on: readonly number[];
  /** rows of ``base`` unticked by hand */
  off: readonly number[];
}

export const AS_PROPOSED: Ticks = { base: "sure", on: [], off: [] };
export const NONE: Ticks = { base: "none", on: [], off: [] };
export const ALL: Ticks = { base: "all", on: [], off: [] };

const inBase = (ticks: Ticks, row: Pick<CorrectionRow, "sure">) => ticks.base === "all" || (ticks.base === "sure" && row.sure);

export function isTicked(ticks: Ticks, row: Pick<CorrectionRow, "id" | "sure">): boolean {
  return ticks.on.includes(row.id) || (inBase(ticks, row) && !ticks.off.includes(row.id));
}

export function toggle(ticks: Ticks, row: Pick<CorrectionRow, "id" | "sure">): Ticks {
  const without = (list: readonly number[]) => list.filter((id) => id !== row.id);
  if (!isTicked(ticks, row)) {
    return inBase(ticks, row) ? { ...ticks, off: without(ticks.off) } : { ...ticks, on: [...ticks.on, row.id] };
  }
  return ticks.on.includes(row.id) ? { ...ticks, on: without(ticks.on) } : { ...ticks, off: [...ticks.off, row.id] };
}

export function ticked(ticks: Ticks, kind: Pick<CorrectionKind, "sure" | "count">): number {
  const base = { none: 0, sure: kind.sure, all: kind.count }[ticks.base];
  return ticks.on.length + (base && Math.max(0, base - ticks.off.length));
}

/** After "Apply selected": what was unticked by hand is still in the list and stays unticked; "all" is over with the rows it
 *  was said of. */
export const applied = (ticks: Ticks): Ticks => (ticks.base === "all" ? onNewList(ticks) : { ...ticks, on: [] });

/** After a row left the list. */
export const dropped = (ticks: Ticks, id: number): Ticks =>
  ({ ...ticks, on: ticks.on.filter((x) => x !== id), off: ticks.off.filter((x) => x !== id) });

/** After the list was made anew: nothing a person unticked is ticked again behind their back, and "all" meant the rows
 *  of the old list. */
export const onNewList = (ticks: Ticks): Ticks => (ticks.base !== "none" && !ticks.off.length ? AS_PROPOSED : NONE);

/** What the server is asked to write: never a row that came into the list after the page was loaded. */
export function selection(ticks: Ticks, kind: Pick<CorrectionKind, "key" | "newest">) {
  return { kind: kind.key, ids: [...ticks.on], ticked: ticks.base === "sure", every: ticks.base === "all", without: [...ticks.off], up_to: kind.newest };
}
