// Home's search results for comics and manga: the hits as series or as volumes (every matching item as a cover, the
// library's Covers card), narrowed by the format chips, and "Open in <library>" to carry the same search to the
// library page, where it can be saved as a view. The layout and the formats live in the address (view=, format=,
// the library page's keys); the layout picked last is remembered in this browser. Logic: libraryViews.ts.
import { keepPreviousData, useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ArrowUpRight } from "lucide-react";
import { Link, useSearchParams } from "react-router";
import { useUser } from "../App";
import { api, type ComicSummary, type Library, type SeriesSummary } from "../api";
import { t } from "../i18n";
import {
  openInLibraries,
  openInLink,
  parseFormats,
  readLayout,
  searchBlockTitle,
  searchFormatChips,
  searchLayout,
  searchLayoutKey,
  searchSorts,
  toggleFormat,
  writeLayout,
  type Layout,
} from "../libraryViews";
import { cx } from "../util";
import { ComicCard, Empty, Grid, SeriesCard, SimilarNote } from "./Cards";
import ReadingOrderLink from "./ReadingOrderLink";
import { useEndMark, usePortion } from "./usePortion";

const PAGE = 48; // volumes read at a time
const PORTION = 96; // series drawn at a time: a letter or two match most of a library

type Counted = { total: number; items: ComicSummary[]; libraries?: { library_id: number; count: number }[]; similar?: boolean };

/** The comic and manga hits of a search (``kinds``: the comic kinds of the user's libraries). */
export function useComicHits(q: string, sort: string, kinds: readonly string[]) {
  const [params] = useSearchParams();
  const user = useUser();
  const storage = typeof localStorage === "undefined" ? undefined : localStorage;
  const layout = searchLayout(params.get("view"), readLayout(storage, searchLayoutKey(user.id)));
  const format = parseFormats(params.get("format")).join(",");
  const on = !!q && kinds.length > 0;
  const sorts = searchSorts(sort);
  const base = new URLSearchParams({ q, kind: kinds.join(","), similar: "true" });
  if (format) base.set("format", format);
  const seriesQs = new URLSearchParams(base);
  seriesQs.set("sort", sorts.series);
  const comicsQs = new URLSearchParams(base);
  comicsQs.set("sort", sorts.comics);
  const series = useQuery({
    queryKey: ["series", "search", seriesQs.toString()],
    queryFn: () => api.get<SeriesSummary[]>(`/series?${seriesQs}`),
    enabled: on,
    placeholderData: keepPreviousData, // the switch and the chips stay put while a new choice loads
  });
  // how many items match, and in which libraries (both layouts show it: the switch, the "Open in" buttons)
  const counted = useQuery({
    queryKey: ["comics", "search-count", base.toString()],
    queryFn: () => api.get<Counted>(`/comics?${base}&limit=1&per_library=true`),
    enabled: on,
    placeholderData: keepPreviousData,
  });
  const volumes = useInfiniteQuery({
    queryKey: ["comics", "search", comicsQs.toString()],
    queryFn: ({ pageParam }) => api.get<Counted>(`/comics?${comicsQs}&offset=${pageParam}&limit=${PAGE}`),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0);
      return loaded < last.total ? loaded : undefined;
    },
    enabled: on && layout === "comics",
    placeholderData: keepPreviousData,
  });
  const settled = !on || (!!series.data && !!counted.data);
  const updating = series.isPlaceholderData || counted.isPlaceholderData || volumes.isPlaceholderData;
  // shown while something matches, or while formats are ticked (so they can be unticked again)
  const shown = on && settled && (!!format || !!series.data?.length || !!counted.data?.total);
  return { on, layout, format, sort, kinds, series, counted, volumes, settled, shown, updating };
}

export type ComicHits = ReturnType<typeof useComicHits>;

export function SearchComicHits({ q, hits, libraries }: { q: string; hits: ComicHits; libraries: Library[] | undefined }) {
  const [params, setParams] = useSearchParams();
  const user = useUser();
  const storage = typeof localStorage === "undefined" ? undefined : localStorage;
  const { layout, format, series, counted, volumes } = hits;
  const seriesList = series.data ?? [];
  // the series come all at once (their number, the libraries they are in); their cards are drawn in portions
  const cards = usePortion("search-series", PORTION);
  const seriesEnd = useEndMark(hits.shown && layout === "series" && seriesList.length > cards.shown, cards.grow, cards.shown);
  if (!hits.shown) return null;
  const chips = searchFormatChips(hits.kinds);
  const picked = parseFormats(format);
  const set = (patch: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) {
      if (v === null || v === "") next.delete(k);
      else next.set(k, v);
    }
    setParams(next, { replace: true });
  };
  const pick = (v: Layout) => {
    writeLayout(storage, searchLayoutKey(user.id), v);
    set({ view: v });
  };
  const total = counted.data?.total ?? 0;
  const withHits = layout === "series"
    ? seriesList.map((s) => s.library_id)
    : (counted.data?.libraries ?? []).map((l) => l.library_id);
  const targets = openInLibraries(libraries, withHits);
  const items = volumes.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <div className={cx("group search-comics", hits.updating && "is-updating")} data-testid="search-comics"
         aria-busy={hits.updating || undefined}>
      <h3 className="group-title">{t(searchBlockTitle(hits.kinds))}</h3>
      <div className="search-comics-bar">
        <div className="segmented" role="group" aria-label={t("Layout")} data-testid="search-layout">
          {(
            [
              ["series", "Series", seriesList.length],
              ["comics", "Volumes", total],
            ] as const
          ).map(([v, label, n]) => (
            <button key={v} type="button" className={cx(layout === v && "active")} aria-pressed={layout === v}
                    data-layout={v} onClick={() => pick(v)}>
              {t(label)} <span className="muted">{n}</span>
            </button>
          ))}
        </div>
        <ReadingOrderLink name={q} className="btn btn-small" />
        {targets.map((l) => (
          <Link key={l.id} className="btn btn-small search-open-in" data-testid="open-in"
                to={openInLink(l, { q, layout, format, sort: hits.sort })}
                title={t("The same search on the library page, where it can be saved as a view")}>
            <ArrowUpRight size={14} /> {t("Open in {name}", { name: l.name })}
          </Link>
        ))}
      </div>
      {chips.length > 0 && (
        <div className="chips format-chips" role="group" aria-label={t("Formats")} data-testid="search-formats">
          <button type="button" className={cx("chip", !picked.length && "active")} aria-pressed={!picked.length}
                  onClick={() => set({ format: null })}>
            {t("Any format")}
          </button>
          {chips.map(([f, label]) => {
            const active = picked.includes(f);
            return (
              <button key={f} type="button" className={cx("chip", active && "active")} aria-pressed={active} data-format={f}
                      onClick={() => set({ format: toggleFormat(format, f, chips.map(([x]) => x)) })}>
                {t(label)}
              </button>
            );
          })}
        </div>
      )}
      <SimilarNote on={counted.data?.similar} />
      {layout === "series" ? (
        seriesList.length ? (
          <>
            <Grid>
              {seriesList.slice(0, cards.shown).map((s) => (
                <SeriesCard key={s.id} series={s} />
              ))}
            </Grid>
            <div ref={seriesEnd} style={{ height: 1 }} />
          </>
        ) : (
          <Empty>
            {t("No series match your search.")}{" "}
            {total > 0 && (
              <button type="button" className="btn btn-small" onClick={() => pick("comics")}>
                {t("Show the volumes ({n})", { n: total })}
              </button>
            )}
          </Empty>
        )
      ) : volumes.isLoading ? (
        <div className="page-loading" />
      ) : items.length ? (
        <>
          <Grid>
            {items.map((c) => (
              <ComicCard key={c.id} comic={c} />
            ))}
          </Grid>
          {volumes.hasNextPage && (
            <div className="row center mt">
              <button type="button" className="btn" disabled={volumes.isFetchingNextPage} onClick={() => void volumes.fetchNextPage()}>
                {t("Show more ({n} of {total})", { n: items.length, total: volumes.data?.pages[0]?.total ?? total })}
              </button>
            </div>
          )}
        </>
      ) : (
        <Empty>{t("No volumes match.")}</Empty>
      )}
    </div>
  );
}
