import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Podcast, Search, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router";
import { api, type DumpPodcast, type Library, type PodcastSummary } from "../api";
import { t, tn } from "../i18n";
import { bytes, hms } from "../util";
import { Cover, Empty, Grid } from "./Cards";
import { Confirm, TrashNote } from "./Modal";
import { useRun, useToast } from "./Toast";

export function podcastLine(p: Pick<PodcastSummary, "author" | "episode_count" | "duration_s">): string {
  return [p.author, tn(p.episode_count, "{n} episode", "{n} episodes"), p.duration_s ? hms(p.duration_s) : null]
    .filter(Boolean).join(" · ");
}

/** One podcast in a grid or on a shelf: cover, title, host, episodes, length; a line for an episode in progress. */
export function PodcastCard({ podcast, to }: { podcast: PodcastSummary; to?: string }) {
  const sub = podcastLine(podcast);
  const p = podcast.progress;
  return (
    <Link to={to ?? `/podcast/${podcast.id}`} className="card" data-testid="podcast-card">
      <div className="card-cover">
        <Cover src={podcast.cover_url} alt={podcast.title} />
        <div className="card-badges">
          <span className="fmt fmt-podcast" title={t("Podcast")}>
            <Podcast size={11} />
          </span>
        </div>
        {p && p.total > 0 && p.done > 0 && (
          <div className="progress-line" title={t("{a} of {b} episodes heard", { a: p.done, b: p.total })}>
            <div style={{ width: `${Math.min(1, p.done / p.total) * 100}%` }} />
          </div>
        )}
      </div>
      <div className="card-text">
        <div className="card-title" title={podcast.title}>{podcast.title}</div>
        <div className="card-sub" title={sub}>{sub || " "}</div>
      </div>
    </Link>
  );
}

const SORTS = [
  ["title", "Title"],
  ["author", "Host"],
  ["added_desc", "Recently added"],
  ["recent", "Recently heard"],
] as const;
const PAGE = 120;

/** A podcast library's page: search, sort, the grid of podcasts. */
export function PodcastLibrary({ library }: { library: Library }) {
  const [q, setQ] = useState("");
  const [draft, setDraft] = useState("");
  const [sort, setSort] = useState<string>("title");
  useEffect(() => {
    const id = window.setTimeout(() => setQ(draft.trim()), 300);
    return () => window.clearTimeout(id);
  }, [draft]);
  const query = useInfiniteQuery({
    queryKey: ["podcasts", library.id, q, sort],
    queryFn: ({ pageParam }) => api.get<{ total: number; items: PodcastSummary[] }>(
      `/podcasts?library_id=${library.id}&q=${encodeURIComponent(q)}&sort=${sort}&offset=${pageParam}&limit=${PAGE}`),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0);
      return loaded < last.total && last.items.length ? loaded : undefined;
    },
  });
  const { isLoading, error, refetch, isFetchingNextPage, hasNextPage, fetchNextPage } = query;
  const data = query.data
    ? { total: query.data.pages[0]?.total ?? 0, items: query.data.pages.flatMap((p) => p.items) }
    : undefined;
  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>{library.name}</h1>
          <div className="muted">{tn(data?.total ?? library.podcast_count ?? 0, "{n} podcast", "{n} podcasts")}</div>
        </div>
      </div>
      <div className="toolbar wrap">
        <label className="search grow">
          <Search size={16} />
          <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder={t("Search title or host")}
                 aria-label={t("Search title or host")} data-testid="podcasts-search" />
        </label>
        <select value={sort} onChange={(e) => setSort(e.target.value)} aria-label={t("Sort")}>
          {SORTS.map(([k, label]) => <option key={k} value={k}>{t(label)}</option>)}
        </select>
      </div>
      {isLoading ? (
        <div className="page-loading" />
      ) : error && !data ? (
        <Empty>
          <p>{t("The podcasts could not be loaded.")}</p>
          <button className="btn" onClick={() => void refetch()}>{t("Try again")}</button>
        </Empty>
      ) : !data?.items.length ? (
        <Empty>
          {q
            ? t("Nothing found in your library.")
            : t("No podcasts yet. Put a folder per podcast (its audio and video files are the episodes) into Dump/Podcasts, or into this library's folder.")}
        </Empty>
      ) : (
        <>
          <Grid>
            {data.items.map((p) => <PodcastCard key={p.id} podcast={p} />)}
          </Grid>
          {hasNextPage && (
            <div className="row center gap-s audio-more">
              <button className="btn" disabled={isFetchingNextPage} onClick={() => void fetchNextPage()}>
                {t("Show more ({n} of {total})", { n: data.items.length, total: data.total })}
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

/** Dump/Podcasts: what waits, where "Accept" puts it (one folder per podcast in the podcast library). */
export function DumpPodcasts() {
  const qc = useQueryClient();
  const { data } = useQuery({
    queryKey: ["dump-podcasts"],
    queryFn: () => api.get<{ items: DumpPodcast[]; library: { id: number; name: string } | null; folder: string }>("/dump/podcasts"),
    refetchInterval: 30_000,
  });
  if (!data?.items.length) return null;
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["dump-podcasts"] });
    qc.invalidateQueries({ queryKey: ["libraries"] });
    qc.invalidateQueries({ queryKey: ["podcasts"] });
  };
  return (
    <section className="dump-audiobooks" data-testid="dump-podcasts">
      <h2 className="row gap-s center-v">
        <Podcast size={20} /> {t("Podcasts")} <span className="muted">{data.items.length}</span>
      </h2>
      {!data.library && <div className="alert alert-error small">{t("There is no podcast library switched on: accepting is not possible.")}</div>}
      {data.items.map((p) => <DumpPodcastRow key={p.id} item={p} canAccept={!!data.library} onDone={refresh} />)}
    </section>
  );
}

function DumpPodcastRow({ item, canAccept, onDone }: { item: DumpPodcast; canAccept: boolean; onDone: () => void }) {
  const run = useRun();
  const toast = useToast();
  const [trashing, setTrashing] = useState(false);
  const accept = async () => {
    if (await run(() => api.post(`/dump/podcasts/${item.id}/accept`), t("Moved into the library: {name}", { name: item.title }))) onDone();
  };
  return (
    <div className="dump-audiobook card-row" data-testid="dump-podcast">
      <Link to={`/podcast/${item.id}`} className="dump-audiobook-cover" title={t("Open and listen")}>
        <Cover src={item.cover_url} alt={item.title} />
      </Link>
      <div className="grow dump-audiobook-body">
        <div className="small muted break" title={item.rel_path}>{item.rel_path}</div>
        <div><Link to={`/podcast/${item.id}`}><b>{item.title}</b></Link></div>
        <div className="small muted">
          {podcastLine(item)}
          {item.video_count ? ` · ${tn(item.video_count, "{n} video", "{n} videos")}` : ""}
          {` · ${bytes(item.total_size)}`}
        </div>
        {item.destination && <div className="small muted break" title={item.destination}>→ {item.destination}</div>}
        {item.error && <div className="small warn-text">{t(item.error)}</div>}
        <div className="row gap-s wrap">
          <button className="btn btn-small btn-primary" disabled={!canAccept} onClick={accept} data-testid="accept-podcast">
            <Check size={14} /> {t("Accept")}
          </button>
          <button className="btn btn-small" onClick={() => setTrashing(true)}><Trash2 size={14} /> {t("Move to trash")}</button>
        </div>
        {trashing && (
          <Confirm
            title={t("Move to trash")}
            confirmLabel="Move to trash"
            danger
            onClose={() => setTrashing(false)}
            text={<><p>{t("“{title}” and all its episodes go to the trash.", { title: item.title })}</p><TrashNote /></>}
            onConfirm={async () => {
              await api.post(`/podcasts/${item.id}/trash`);
              toast(t("Moved to the trash"), "success");
              onDone();
            }}
          />
        )}
      </div>
    </div>
  );
}
