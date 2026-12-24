import { useQuery } from "@tanstack/react-query";
import { PenLine, Play } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { useUser } from "../App";
import { readSearchSort, SEARCH_SORTS, searchKinds, searchSortKey, searchSorts, writeSearchSort, type SearchSort } from "../libraryViews";
import { api, articleApi, type AudiobookSummary, type AuthorHit, type ComicSummary, type FinishSeries, type HomeData, type Library, type ListsHome, type PodcastSummary, type SeriesSummary, type VideoSummary } from "../api";
import { ListItemCard, QueueNext } from "../components/Lists";
import { ArticleRow } from "../components/Articles";
import { AudiobookCard } from "../components/Audiobooks";
import { VideoCard } from "../components/Videos";
import { PodcastCard } from "../components/Podcasts";
import { ComicCard, Empty, Grid, hideBrokenImage, SeriesCard, Shelf, SimilarNote } from "../components/Cards";
import { authorPath } from "../components/AuthorLinks";
import { QuickSearch } from "../components/ExternalSearch";
import { LoadError } from "../components/LoadError";
import { SearchComicHits, useComicHits } from "../components/SearchComicHits";
import { comicTitle, positionLabel } from "../util";
import { t } from "../i18n";

export default function HomePage() {
  const home = useQuery({ queryKey: ["home"], queryFn: () => api.get<HomeData>("/home") });
  const { data, isLoading } = home;
  const { data: libraries } = useQuery({ queryKey: ["libraries"], queryFn: () => api.get<Library[]>("/libraries") });
  const [params, setParams] = useSearchParams();
  const q = params.get("q") ?? "";
  // the results' order: the one picked last (this browser), "Best match" at first (services/browse_sort.py)
  const user = useUser();
  const storage = typeof localStorage === "undefined" ? undefined : localStorage;
  const [sort, setSortState] = useState<SearchSort>(() => readSearchSort(storage, searchSortKey(user.id)));
  const setSort = (v: SearchSort) => {
    setSortState(v);
    writeSearchSort(storage, searchSortKey(user.id), v);
  };
  const sorts = searchSorts(sort);
  // comics and manga: as series or as volumes, by format (components/SearchComicHits.tsx); the other kinds of items
  // keep their Series and Files sections below
  const kinds = searchKinds(libraries);
  const comicBlock = useComicHits(q, sort, kinds.comic);
  const otherOn = !!q && !!libraries && (!kinds.comic.length || kinds.other.length > 0);
  const otherKind = kinds.comic.length ? `&kind=${kinds.other.join(",")}` : "";
  const seriesHits = useQuery({
    queryKey: ["series", "search", q, sorts.series, otherKind],
    queryFn: () => api.get<SeriesSummary[]>(`/series?q=${encodeURIComponent(q)}&similar=true&sort=${sorts.series}${otherKind}`),
    enabled: otherOn,
  });
  // 0.35: people whose name matches: a chip opens the author page
  const authorHits = useQuery({
    queryKey: ["authors", "search", q],
    queryFn: () => api.get<AuthorHit[]>(`/authors?q=${encodeURIComponent(q)}`),
    enabled: q.trim().length >= 2,
  });
  // audiobooks have shelves and search results of their own (they are not comics)
  const hasAudiobooks = !!libraries?.some((l) => l.kind === "audiobook" && (l.audiobook_count ?? 0) > 0);
  const audioHome = useQuery({
    queryKey: ["audiobooks", "home"],
    queryFn: () => api.get<{ continue: AudiobookSummary[]; recent: AudiobookSummary[] }>("/audiobooks/home"),
    enabled: hasAudiobooks,
  });
  const audioHits = useQuery({
    queryKey: ["audiobooks", "search", q],
    queryFn: () => api.get<{ total: number; items: AudiobookSummary[] }>(`/audiobooks?q=${encodeURIComponent(q)}&limit=48`),
    enabled: !!q && hasAudiobooks,
  });
  // training videos, the same way
  const hasVideos = !!libraries?.some((l) => l.kind === "video" && (l.video_count ?? 0) > 0);
  const videoHome = useQuery({
    queryKey: ["videos", "home"],
    queryFn: () => api.get<{ continue: VideoSummary[]; recent: VideoSummary[] }>("/videos/home"),
    enabled: hasVideos,
  });
  const videoHits = useQuery({
    queryKey: ["videos", "search", q],
    queryFn: () => api.get<{ total: number; items: VideoSummary[] }>(`/videos?q=${encodeURIComponent(q)}&limit=48`),
    enabled: !!q && hasVideos,
  });
  // podcasts too (an optional kind: nothing is asked while no podcast library holds one)
  const hasPodcasts = !!libraries?.some((l) => l.kind === "podcast" && (l.podcast_count ?? 0) > 0);
  const podcastHome = useQuery({
    queryKey: ["podcasts", "home"],
    queryFn: () => api.get<{ continue: PodcastSummary[]; recent: PodcastSummary[] }>("/podcasts/home"),
    enabled: hasPodcasts,
  });
  const podcastHits = useQuery({
    queryKey: ["podcasts", "search", q],
    queryFn: () => api.get<{ total: number; items: PodcastSummary[] }>(`/podcasts?q=${encodeURIComponent(q)}&limit=48`),
    enabled: !!q && hasPodcasts,
  });
  // the read-later queue and the favourites (api/lists.py); a row is hidden while empty
  const lists = useQuery({ queryKey: ["lists", "home"], queryFn: () => api.get<ListsHome>("/lists/home"), staleTime: 0 });
  const comicHits = useQuery({
    queryKey: ["comics", "search", q, sorts.comics, otherKind],
    queryFn: () =>
      api.get<{ total: number; items: ComicSummary[]; similar?: boolean }>(
        `/comics?q=${encodeURIComponent(q)}&similar=true&sort=${sorts.comics}&limit=48${otherKind}`,
      ),
    enabled: otherOn,
  });
  // saved articles, by title, author or site
  const hasArticles = !!libraries?.some((l) => l.kind === "article" && l.comic_count > 0);
  const articleHits = useQuery({
    queryKey: ["articles", "search", q],
    queryFn: () => articleApi.list({ q, limit: 20 }),
    enabled: !!q && hasArticles,
  });

  // a search that failed is said, with "Try again": it is not "Nothing found"
  const searches = [comicBlock.series, comicBlock.counted, comicBlock.volumes, seriesHits, comicHits, authorHits, audioHits, videoHits, podcastHits, articleHits];
  const failed = q ? searches.filter((s) => s.error && !s.data) : [];

  if (home.error && !data) return <div className="page"><LoadError error={home.error} onRetry={home.refetch} busy={home.isFetching} /></div>;
  if (isLoading || !data) return <div className="page-loading" />;
  const hero = data.continue[0];
  const finish = data.finish ?? [];
  const newVolumes = data.new_volumes ?? [];
  const because = data.because_you_read;
  // audiobooks, video courses and podcasts have shelves of their own: a library of only those is not empty
  const empty = !data.continue.length && !data.next_up.length && !data.recently_added.length
    && !hasAudiobooks && !hasVideos && !hasPodcasts
    && !libraries?.some((l) => (l.kind === "article" || l.kind === "watch_later") && l.comic_count > 0); // saved articles and videos live on their library's page

  return (
    <div className="page">
      <QuickSearch
        onLibrarySearch={(text) => {
          // a new search keeps the chosen layout and formats (view=, format=)
          const next = new URLSearchParams(text ? params : undefined);
          if (text) next.set("q", text);
          setParams(next);
        }}
      />

      {q && (
        <section className="search-results">
          <div className="shelf-head">
            <h2>{t("Results for “{q}”", { q })}</h2>
            <div className="row gap-s wrap search-sort">
              <select value={sort} onChange={(e) => setSort(e.target.value as SearchSort)} aria-label={t("Sort")} data-testid="search-sort">
                {SEARCH_SORTS.map(([v, label]) => (
                  <option key={v} value={v}>
                    {t(label)}
                  </option>
                ))}
              </select>
              <button className="btn btn-ghost btn-small" onClick={() => setParams({})}>
                {t("Clear")}
              </button>
            </div>
          </div>
          {authorHits.data && authorHits.data.length > 0 && (
            <div className="group">
              <h3 className="group-title">{t("Authors")}</h3>
              <div className="chips">
                {authorHits.data.map((a) => (
                  <Link key={a.name} className="chip chip-creator" to={authorPath(a.name)} title={t("Other works by {name}", { name: a.name })}>
                    <PenLine size={13} /> {a.name} <span className="muted">{a.count}</span>
                  </Link>
                ))}
              </div>
            </div>
          )}
          <SearchComicHits q={q} hits={comicBlock} libraries={libraries} />
          {seriesHits.data && seriesHits.data.length > 0 && (
            <div className="group">
              <h3 className="group-title">{t("Series")}</h3>
              <SimilarNote on={seriesHits.data[0].similar} />
              <Grid>
                {seriesHits.data.map((s) => (
                  <SeriesCard key={s.id} series={s} />
                ))}
              </Grid>
            </div>
          )}
          {comicHits.data && comicHits.data.items.length > 0 && (
            <div className="group">
              <h3 className="group-title">
                {t("Files")} <span className="muted">{comicHits.data.total}</span>
              </h3>
              <SimilarNote on={comicHits.data.similar} />
              <Grid>
                {comicHits.data.items.map((c) => (
                  <ComicCard key={c.id} comic={c} />
                ))}
              </Grid>
            </div>
          )}
          {audioHits.data && audioHits.data.items.length > 0 && (
            <div className="group">
              <h3 className="group-title">
                {t("Audiobooks")} <span className="muted">{audioHits.data.total}</span>
              </h3>
              <Grid>
                {audioHits.data.items.map((a) => (
                  <AudiobookCard key={a.id} book={a} />
                ))}
              </Grid>
            </div>
          )}
          {videoHits.data && videoHits.data.items.length > 0 && (
            <div className="group">
              <h3 className="group-title">
                {t("Video courses")} <span className="muted">{videoHits.data.total}</span>
              </h3>
              <Grid>
                {videoHits.data.items.map((c) => (
                  <VideoCard key={c.id} course={c} />
                ))}
              </Grid>
            </div>
          )}
          {podcastHits.data && podcastHits.data.items.length > 0 && (
            <div className="group">
              <h3 className="group-title">
                {t("Podcasts")} <span className="muted">{podcastHits.data.total}</span>
              </h3>
              <Grid>
                {podcastHits.data.items.map((p) => (
                  <PodcastCard key={p.id} podcast={p} />
                ))}
              </Grid>
            </div>
          )}
          {articleHits.data && articleHits.data.items.length > 0 && (
            <div className="group">
              <h3 className="group-title">
                {t("Articles")} <span className="muted">{articleHits.data.total}</span>
              </h3>
              <div className="article-list">
                {articleHits.data.items.map((a) => <ArticleRow key={a.id} item={a} sort="saved" />)}
              </div>
            </div>
          )}
          {failed.length > 0 && (
            <LoadError error={failed[0].error} onRetry={() => Promise.all(failed.map((s) => s.refetch()))} busy={failed.some((s) => s.isFetching)} />
          )}
          {!failed.length && (!otherOn || (seriesHits.data && comicHits.data)) && comicBlock.settled && !comicBlock.shown
            && !seriesHits.data?.length && !comicHits.data?.items.length && !authorHits.data?.length
            && !audioHits.data?.items.length && !videoHits.data?.items.length && !podcastHits.data?.items.length
            && !articleHits.data?.items.length
            && !!libraries && <Empty>{t("Nothing found in your library.")}</Empty>}
        </section>
      )}

      {!q && hero && (
        <Link to={`/read/${hero.id}`} className="hero">
          <img key={`bg-${hero.cover_url}`} className="hero-bg" src={hero.cover_url} alt="" aria-hidden onError={hideBrokenImage} />
          <img key={hero.cover_url} className="hero-cover" src={hero.cover_url} alt={hero.series_name} onError={hideBrokenImage} />
          <div className="hero-text">
            <div className="eyebrow">{t("Continue reading")}</div>
            <div className="hero-title">{comicTitle(hero)}</div>
            {hero.title && <div className="muted">{hero.title}</div>}
            <div className="hero-progress">
              <div style={{ width: `${((hero.progress!.page + 1) / hero.page_count) * 100}%` }} />
            </div>
            <div className="muted small">
              {positionLabel(hero, hero.progress!.page + 1, hero.page_count)}
            </div>
            <span className="btn btn-primary">
              <Play size={16} /> {t("Continue")}
            </span>
          </div>
        </Link>
      )}

      {!q && empty && (
        <Empty>
          <h2>{t("Your library is empty")}</h2>
          <p>
            {t("Put files (CBZ, CBR, CB7, PDF…) into a library folder or into Dump — the app will find them.")}
            {libraries && (
              <>
                {" "}
                {t("Libraries")}: {libraries.filter((l) => !l.is_dump).map((l) => l.name).join(", ")}.
              </>
            )}
          </p>
        </Empty>
      )}

      {data.continue.length > 1 && (
        <Shelf title={t("Reading now")}>
          {data.continue.slice(1).map((c) => (
            <ComicCard key={c.id} comic={c} to={`/read/${c.id}`} />
          ))}
        </Shelf>
      )}
      {/* the newest works of the libraries, right under what is being read */}
      {data.recently_added.length > 0 && (
        <Shelf title={t("Newest")} tour="recent">
          {data.recently_added.map((c) => (
            <ComicCard key={c.id} comic={c} />
          ))}
        </Shelf>
      )}
      {!q && !!audioHome.data?.continue.length && (
        <Shelf title={t("Listening now")}>
          {audioHome.data.continue.map((a) => (
            <AudiobookCard key={a.id} book={a} />
          ))}
        </Shelf>
      )}
      {!q && !!videoHome.data?.continue.length && (
        <Shelf title={t("Watching now")}>
          {videoHome.data.continue.map((c) => (
            <VideoCard key={c.id} course={c} />
          ))}
        </Shelf>
      )}
      {!q && !!podcastHome.data?.continue.length && (
        <Shelf title={t("Podcasts in progress")}>
          {podcastHome.data.continue.map((p) => (
            <PodcastCard key={p.id} podcast={p} />
          ))}
        </Shelf>
      )}
      {!q && !!lists.data?.queue.length && (
        <section className="home-queue" data-testid="home-queue">
          <div className="shelf-head">
            <h2>{t("Queue")}</h2>
            <Link className="btn btn-ghost btn-small" to="/lists">
              {t("See all ({n})", { n: lists.data.queue_total })}
            </Link>
          </div>
          <QueueNext item={lists.data.queue[0]} />
        </section>
      )}
      {!q && (lists.data?.queue.length ?? 0) > 1 && (
        <Shelf title={t("Then in the queue")}>
          {lists.data!.queue.slice(1).map((item) => (
            <ListItemCard key={`${item.kind}-${item.id}`} item={item} />
          ))}
        </Shelf>
      )}
      {!q && !!lists.data?.favorites.length && (
        <Shelf
          title={t("Favourites")}
          action={<Link className="btn btn-ghost btn-small" to="/lists?tab=favorites">{t("See all ({n})", { n: lists.data.favorites_total })}</Link>}
        >
          {lists.data.favorites.map((item) => (
            <ListItemCard key={`${item.kind}-${item.id}`} item={item} />
          ))}
        </Shelf>
      )}
      {data.next_up.length > 0 && (
        <Shelf title={t("Next up")}>
          {data.next_up.map((c) => (
            <ComicCard key={c.id} comic={c} highlight={t("Next")} />
          ))}
        </Shelf>
      )}
      {newVolumes.length > 0 && (
        <Shelf title={t("New volumes")}>
          {newVolumes.map((s) => (
            <SeriesCard
              key={s.id}
              series={s}
              badge={s.new_volumes.length === 1
                ? t("Vol. {n} is out", { n: s.new_volumes[0].number })
                : t("{n} new volumes", { n: s.new_volumes.length })}
            />
          ))}
        </Shelf>
      )}
      {finish.length > 0 && (
        <Shelf title={t("Finish these")}>
          {finish.map((s) => (
            <SeriesCard key={s.id} series={s} badge={finishBadge(s)} />
          ))}
        </Shelf>
      )}
      {because?.comic && because.items.length > 0 && (
        <Shelf title={t("Because you read “{title}”", { title: comicTitle(because.comic) })}>
          {because.items.map((c) => (
            <ComicCard key={c.id} comic={c} />
          ))}
        </Shelf>
      )}
      {!q && !!audioHome.data?.recent.length && (
        <Shelf title={t("New audiobooks")}>
          {audioHome.data.recent.map((a) => (
            <AudiobookCard key={a.id} book={a} />
          ))}
        </Shelf>
      )}
      {!q && !!videoHome.data?.recent.length && (
        <Shelf title={t("New video courses")}>
          {videoHome.data.recent.map((c) => (
            <VideoCard key={c.id} course={c} />
          ))}
        </Shelf>
      )}
      {!q && !!podcastHome.data?.recent.length && (
        <Shelf title={t("New podcasts")}>
          {podcastHome.data.recent.map((p) => (
            <PodcastCard key={p.id} podcast={p} />
          ))}
        </Shelf>
      )}
      {data.recently_read.length > 0 && (
        <Shelf title={t("Recently finished")}>
          {data.recently_read.map((c) => (
            <ComicCard key={c.id} comic={c} />
          ))}
        </Shelf>
      )}
    </div>
  );
}

/** Why a series is on the "Finish these" shelf. */
function finishBadge(s: FinishSeries): string {
  if (s.status === "complete") return t("Complete run");
  if (s.status === "one_gap") return t("1 missing: #{n}", { n: s.missing[0] ?? "?" });
  return t("Series ended");
}
