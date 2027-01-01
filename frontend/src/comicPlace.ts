/**
 * The place in a comic or book, for the page reader and the EPUB reader: the item's details with the newest place known
 * (offline.ts), and the keeper that saves the next ones (placeKeeper.ts). Every save goes into the cached details and
 * the downloaded copy at once, so the item's page and the next opening start from it.
 */
import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef } from "react";
import { useSearchParams } from "react-router";
import type { ComicDetail, Progress } from "./api";
import * as offline from "./offline";
import { usePlace, type OpenPlace } from "./usePlace";
import type { Known, PlaceKeeper } from "./placeKeeper";
import type { SavedProgress } from "./progressQueue";

const detailKey = (id: number) => ["comic", String(id)];

/** The details for a reader; `fresh`: asked for again now (the route, as a reader opens). */
export function useReaderDetail(id: number, fresh = false) {
  const qc = useQueryClient();
  return useQuery({
    queryKey: detailKey(id),
    queryFn: () => offline.openComic(id, (late) => qc.setQueryData(detailKey(id), late)),
    networkMode: "always",
    retry: (count, err) => !(err instanceof TypeError) && count < 2,
    ...(fresh ? { staleTime: 0 } : {}),
  });
}

const same = (a: SavedProgress, b: SavedProgress) => a.page === b.page && (a.location ?? null) === (b.location ?? null);

/** the stored progress as a reader's place; a finished item without one ("Mark as read") has only the mark */
export function knownPlace(p: Progress | null): Known<SavedProgress> {
  if (!p) return { place: null, stamp: "" };
  const mark = p.completed && p.page === 0 && !p.location && !p.percentage;
  const place: SavedProgress = { page: p.page, ...(p.location ? { location: p.location } : {}),
                                 ...(p.percentage != null ? { percentage: p.percentage } : {}) };
  return { place: mark ? null : place, stamp: p.from ?? p.updated_at };
}

const LISTS = ["home", "series-detail", "series", "comics"];

/** The cached details get the newest place; they are fetched again when they are shown the next time. */
function patch(qc: QueryClient, id: number): void {
  qc.setQueryData<ComicDetail>(detailKey(id), (d) => d && offline.withNewestPlace(d));
  void qc.invalidateQueries({ queryKey: detailKey(id), refetchType: "none" });
}

export function useComicPlace(id: number, comic: ComicDetail | undefined, delayMs?: number): OpenPlace<SavedProgress> {
  const qc = useQueryClient();
  const book = useRef(0); // the page of the book this file belongs to shows the place too
  book.current = comic?.id === id ? (comic.book_files?.book_id ?? id) : id;
  const place = usePlace<SavedProgress>(`comic:${id}`, {
    same,
    delayMs,
    keep: (p, from) => {
      offline.keepProgress(id, p, from);
      patch(qc, id);
    },
    send: async (p, from) => {
      const answer = await offline.sendProgress(id, p, from);
      if (!answer) return null; // no connection: it waits in the queue
      patch(qc, id);
      if (book.current !== id) void qc.invalidateQueries({ queryKey: detailKey(book.current), refetchType: "none" });
      void qc.invalidateQueries({ predicate: (q) => LISTS.includes(String(q.queryKey[0])) });
      if (answer.completed) void qc.invalidateQueries({ queryKey: ["next", id] }); // the next item not finished yet
      return { ...knownPlace(answer), elsewhere: answer.elsewhere };
    },
  });
  const progress = comic?.id === id ? comic.progress : null;
  useEffect(() => {
    if (progress) place.keeper.heard(knownPlace(progress));
  }, [progress, place.keeper]);
  return place;
}

/** The user moves in a reader: the place is saved from now on, and a reload opens it. The names in the address that
 *  opened another place (a page picked in the gallery, a hit of "Search inside books") go: that was a look. */
export function useMoved(keeper: PlaceKeeper<SavedProgress>, ...lookedAt: string[]): () => void {
  const params = useSearchParams();
  const latest = useRef(params);
  latest.current = params;
  const names = lookedAt.join();
  return useCallback(() => {
    keeper.touch();
    const [search, setSearch] = latest.current;
    const looked = names.split(",").filter((name) => search.has(name));
    if (!looked.length) return;
    const rest = new URLSearchParams(search);
    looked.forEach((name) => rest.delete(name));
    setSearch(rest, { replace: true });
  }, [keeper, names]);
}
