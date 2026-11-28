/** 0.76 ("set this cover as the series cover"): the series cover chosen by hand (PUT /series/{id}/cover).
 *  Which item offers "Set as series cover", and which cover the series page header shows. The server decides what
 *  may be chosen (an item of the series, a book's own row, admins only) and falls back to the automatic cover when
 *  the chosen item left the series. Checked by scripts/test-series-cover.mjs. */

/** The comic page's part of GET /comics/{id} (admins only; null: not an item of a series). */
export type SeriesCoverState = { series_id: number; chosen: boolean; items?: number } | null | undefined;

/** The comic or book page offers the action: the item belongs to a series and is not its chosen cover already.
 *  0.77: not in a series of one item (its cover is the series cover anyway). */
export function offerOnComic(state: SeriesCoverState): boolean {
  return !!state && !state.chosen && (state.items ?? 2) > 1;
}

/** A row of the series page (its items are the series' own rows, a multi-format book once): admins, and not the
 *  chosen cover already. */
export function offerOnItem(itemId: number, coverComicId: number | null | undefined, isAdmin: boolean, items = 2): boolean {
  return isAdmin && items > 1 && itemId !== (coverComicId ?? null);
}

/** 0.77: the tile of the series page that is the series cover (marked in the covers view): the chosen item,
 *  else the first one in series order. */
export function isCoverTile(itemId: number, coverComicId: number | null | undefined, firstId: number | null | undefined): boolean {
  return itemId === (coverComicId ?? firstId ?? null);
}

/** The series page header: the server's cover (the chosen item's, else the first one), else the first item's. */
export function headerCover(s: { cover_url?: string | null; comics: { cover_url: string | null }[] }): string | null {
  return s.cover_url ?? s.comics[0]?.cover_url ?? null;
}

/** The body of PUT /series/{id}/cover: an item, or null for the automatic cover again. */
export function coverBody(comicId: number | null): { comic_id: number | null } {
  return { comic_id: comicId };
}
