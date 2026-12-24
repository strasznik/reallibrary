import { useQueries, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, type ComicSummary } from "../api";
import { joinPages, pagesNear } from "../portions";
import { usePortion } from "./usePortion";

const PAGE = 60;
const NEAR = 1200; // px above and below the screen

interface CoverPage {
  total: number;
  items: ComicSummary[];
  similar?: boolean;
}

/**
 * The covers of `GET /comics?{filters}`, a page of 60 at a time while the user scrolls. Every page is a query of its own:
 * after a change (a finished job, an edit, coming back to the tab) only the pages on the screen or near it are asked for
 * again, the others when the user gets to them. `box`: goes on the element around the grid.
 */
export function useCoverPages(filters: string, on: boolean) {
  const qc = useQueryClient();
  const { shown, grow } = usePortion("covers", 1);
  const [near, setNear] = useState<readonly number[]>([]);
  const numbers = on ? Array.from({ length: shown }, (_, i) => i) : [];
  const keyOf = (page: number) => ["comics", filters, page * PAGE];
  const pages = useQueries({
    queries: numbers.map((page) => ({
      queryKey: keyOf(page),
      queryFn: () => api.get<CoverPage>(`/comics?${filters}&offset=${page * PAGE}&limit=${PAGE}`),
      enabled: near.includes(page) || qc.getQueryData(keyOf(page)) === undefined,
    })),
  });
  const { items, starts } = joinPages(pages.map((p) => p.data?.items));
  // the number of files as the page that was read last says it
  const newest = pages.reduce<(typeof pages)[number] | undefined>((a, b) => (b.data && b.dataUpdatedAt > (a?.dataUpdatedAt ?? 0) ? b : a), undefined);
  const total = newest?.data?.total;

  // which pages the user looks at: from the place of their first and last card
  const box = useRef<HTMLDivElement>(null);
  const layout = `${filters}|${starts.join()}|${items.length}`;
  useEffect(() => {
    if (!on) return;
    const look = () => {
      const cards = box.current?.firstElementChild?.children;
      if (!cards?.length) return;
      const place = (i: number) => cards[Math.max(0, Math.min(i, cards.length - 1))].getBoundingClientRect();
      const found = pagesNear(
        starts.map((from, i) => ({ top: place(from).top, bottom: place((starts[i + 1] ?? items.length) - 1).bottom })),
        window.innerHeight,
        NEAR,
      );
      setNear((old) => (old.join() === found.join() ? old : found));
    };
    let timer: ReturnType<typeof setTimeout> | undefined;
    const later = () => {
      timer ??= setTimeout(() => {
        timer = undefined;
        look();
      }, 200);
    };
    look();
    window.addEventListener("scroll", later, { passive: true });
    window.addEventListener("resize", later);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("scroll", later);
      window.removeEventListener("resize", later);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [on, layout]);

  return {
    items,
    total,
    similar: pages[0]?.data?.similar,
    isLoading: on && !!pages[0]?.isLoading,
    /** a page that could not be read, to try again */
    failed: pages.find((p) => p.error && !p.data),
    hasMore: on && total !== undefined && shown * PAGE < total && pages.at(-1)?.data !== undefined,
    shown,
    grow,
    box,
    /** every loaded cover as it is now: the pages that a change has made old are read again first */
    upToDate: async (): Promise<ComicSummary[]> => {
      await Promise.all(pages.filter((_, i) => qc.getQueryState(keyOf(i))?.isInvalidated).map((p) => p.refetch()));
      return joinPages(numbers.map((page) => qc.getQueryData<CoverPage>(keyOf(page))?.items)).items;
    },
  };
}
