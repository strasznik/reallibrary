// the read-later queue and favourites: the pure logic the cards, rows and pages share (checked by
// scripts/test-lists.mjs; Node runs this module directly, so no imports of the app).
import type { ListItem } from "./api";

/** The filter groups of the favourites: a comic row splits into issues/volumes and books. */
export type ListGroup = "series" | "comic" | "book" | "audiobook" | "video";
export const LIST_GROUPS: ListGroup[] = ["series", "comic", "book", "audiobook", "video"];
// English UI strings: pass them through t() when rendering
export const GROUP_LABELS: Record<ListGroup, string> = {
  series: "Series",
  comic: "Comics and manga",
  book: "Books",
  audiobook: "Audiobooks",
  video: "Video courses",
};

export function groupOf(item: ListItem): ListGroup {
  if (item.kind === "comic") return item.comic?.library_kind === "book" ? "book" : "comic";
  return item.kind;
}

/** The item's own page. */
export function itemPage(item: ListItem): string {
  return { series: `/series/${item.id}`, comic: `/comic/${item.id}`, audiobook: `/audiobook/${item.id}`, video: `/video/${item.id}` }[item.kind];
}

/** Where "Continue" goes: the reader at the series' next comic or at the comic; the audiobook's / course's page
 *  (their players are there). */
export function continueLink(item: ListItem): string {
  if (item.kind === "series") return item.next ? `/read/${item.next.id}` : `/series/${item.id}`;
  if (item.kind === "comic") return `/read/${item.id}`;
  return itemPage(item);
}

/** Has the user begun it (a page past the first, a percentage, a position, a lesson)? */
export function started(item: ListItem): boolean {
  if (item.series) return item.series.read_count > 0 || item.series.in_progress;
  if (item.comic) {
    const p = item.comic.progress;
    return !!p && (p.completed || p.page > 0 || !!p.percentage);
  }
  if (item.audiobook) return (item.audiobook.progress?.elapsed ?? 0) > 0;
  return !!item.video?.progress;
}

/** The "Continue" button's English label (pass it through t()). */
export function continueKey(item: ListItem): string {
  if (item.kind === "series" && item.again) return "Read again";
  if (item.kind === "audiobook") return started(item) ? "Continue listening" : "Listen";
  if (item.kind === "video") return started(item) ? "Continue watching" : "Watch";
  return started(item) ? "Continue" : "Start reading";
}
