// magazines (backend services/magazines.py): the series page's issue order and the Dump's
// proposals. Everything in Dump/Magazines goes to the Magazines library; a file elsewhere whose name or embedded title looks like an issue ("lm123_epub.epub",
// "LinuxMagazine nr 123") is proposed for Magazines with `magazine.hint` (the card's "Magazine?" chip): the user
// accepts it like any proposal (0.79: no extra confirm) or sends it back to Books. Pure helpers, checked by
// scripts/test-magazine.mjs.

/** A dated weekly's number is its cover date ("2024-11-16", 0.90): it sorts by date, never as issue 2024. */
const ISSUE_DAY = /^\d{4}-\d{2}-(\d{2})$/;

export interface MagazineMark {
  hint: boolean;
  special: boolean;
  month: number | null;
  edition?: string | null;
}

/** An issue number as people say it: "01" -> "1", "007-008" -> "7-8"; a dated weekly's date ("2024-11-16") stays
 *  (backend ``magazines.plain_number``). */
export function issueNumber(number: string | null | undefined): string {
  const n = (number ?? "").trim();
  if (ISSUE_DAY.test(n) || !/^\d+(-\d+)?$/.test(n)) return n;
  return n.split("-").map((p) => String(parseInt(p, 10))).join("-");
}

/** The cover date in words for the series page: "May 2024", "16 November 2024" for a dated weekly, else the year. */
export function coverMonth(c: { number?: string | null; year?: number | null; month?: number | null }, locale: string): string {
  const day = ISSUE_DAY.exec(c.number ?? "")?.[1];
  if (!c.year) return "";
  if (!c.month) return String(c.year);
  const date = new Date(Date.UTC(c.year, c.month - 1, day ? Number(day) : 1));
  return new Intl.DateTimeFormat(locale, { timeZone: "UTC", month: "long", year: "numeric", ...(day ? { day: "numeric" } : {}) }).format(date);
}

/** What a Dump card says the file is: a special with its topic, an issue with its number and date, or nothing known. */
export function issueFacts(item: { number?: string | null; year?: number | null; title?: string | null; magazine?: MagazineMark | null }):
  { special: boolean; number: string; date: string; topic: string } | null {
  const m = item.magazine;
  if (!m) return null;
  const dated = ISSUE_DAY.test(item.number ?? "");
  return {
    special: m.special,
    number: m.special ? "" : issueNumber(item.number),
    date: dated ? "" : coverDate(item.year, m.month),
    topic: item.title?.trim() ?? "",
  };
}

/** The Books library a "Not a magazine" click sends the file to: the first one in the libraries' order. */
export function booksLibraryId(libraries: { id: number; kind: string; is_dump?: boolean; enabled?: boolean }[]): number | null {
  return libraries.find((l) => l.kind === "book" && !l.is_dump && l.enabled !== false)?.id ?? null;
}

/** "05/2024" for the card: the cover month the name gave (the proposal holds the year only). */
export function coverDate(year: number | null | undefined, month: number | null | undefined): string {
  if (!year) return "";
  return month ? `${String(month).padStart(2, "0")}/${year}` : String(year);
}

/** The series page: a magazine's issues by number, then by cover date (a dated issue without a number by its date). */
export function sortIssues<T extends { number?: string | null; year?: number | null; month?: number | null; id: number }>(items: T[]): T[] {
  const num = (c: T) => {
    if (ISSUE_DAY.test(c.number ?? "")) return Infinity;
    const v = parseFloat(c.number ?? "");
    return Number.isFinite(v) ? v : Infinity;
  };
  const date = (c: T) =>
    ((c.year ?? 9999) * 100 + (c.month ?? 0)) * 100 + Number(ISSUE_DAY.exec(c.number ?? "")?.[1] ?? 0);
  return [...items].sort((a, b) => num(a) - num(b) || date(a) - date(b) || a.id - b.id);
}

/** 0.77: a magazine's series page groups its issues by cover year, oldest first like the issues (reading
 *  order); issues without a year last. Keeps the order inside a year. */
export function byYear<T extends { year?: number | null }>(items: T[]): { year: number | null; items: T[] }[] {
  const groups = new Map<number | null, T[]>();
  for (const c of items) {
    const y = c.year ?? null;
    groups.set(y, [...(groups.get(y) ?? []), c]);
  }
  return [...groups.entries()]
    .sort(([a], [b]) => (a ?? Infinity) - (b ?? Infinity))
    .map(([year, list]) => ({ year, items: list }));
}

/** 0.77: a magazine's coverage map is folded by default (the issue grid says little before the first owned issue). */
export function coverageOpenByDefault(libraryKind: string | null | undefined): boolean {
  return libraryKind !== "magazine";
}

/** 0.77: the missing issues a year group shows: each missing number once, in the group of the owned issue just before
 *  it (the highest owned number below it), else in the first group. ``groups``: the owned numbers per group, in order. */
export function missingInGroup(groups: (string | null | undefined)[][], missing: number, group: number): boolean {
  let best = -1;
  let bestNumber = -Infinity;
  groups.forEach((numbers, i) => {
    for (const n of numbers) {
      const v = parseFloat(n ?? "");
      if (Number.isFinite(v) && v < missing && v > bestNumber) {
        bestNumber = v;
        best = i;
      }
    }
  });
  return (best < 0 ? 0 : best) === group;
}
