// the read-later queue ("Kolejka") and the favourites ("Ulubione"), per user (api/lists.py).
// The buttons on a series / comic / book / audiobook / course page, the cards and rows the lists are drawn with.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpen, Headphones, Heart, ListChecks, ListPlus, Play } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router";
import { api, type ListItem, type ListKind, type ListMarks } from "../api";
import { t } from "../i18n";
import { continueKey, continueLink, groupOf, itemPage } from "../lists";
import { bookTitle, comicTitle, cx, numberLabel } from "../util";
import { AudiobookCard } from "./Audiobooks";
import { ComicCard, Cover, SeriesCard } from "./Cards";
import { useRun } from "./Toast";
import { VideoCard } from "./Videos";

/** Queries a list change can change: the lists themselves, Home, and a book's reading status ("Want to read" is the
 *  queue for books). */
const LIST_QUERIES = ["lists", "list-marks", "shelves", "book-shelves", "comics", "series", "home", "reading-stats"];

export function useListRefresh() {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ predicate: (q) => LIST_QUERIES.includes(String(q.queryKey[0])) });
}

/** "Add to queue" and the heart for one thing; nothing when it cannot go into a list (the Dump, the trash). */
export function ListButtons({ kind, id, small }: { kind: ListKind; id: number; small?: boolean }) {
  const run = useRun();
  const refresh = useListRefresh();
  const { data } = useQuery({
    queryKey: ["list-marks", kind, id],
    queryFn: () => api.get<ListMarks>(`/lists/marks/${kind}/${id}`),
    staleTime: 0, // finishing the thing elsewhere (the reader, the player) takes it out of the queue
  });
  if (!data?.allowed) return null;
  const toggleQueue = async () => {
    const ok = await run(
      () => (data.queued ? api.del(`/queue/${kind}/${id}`) : api.post("/queue", { kind, id })),
      data.queued ? t("Removed from the queue") : t("Added to the queue"),
    );
    if (ok) await refresh();
  };
  const toggleFavorite = async () => {
    const ok = await run(() => api.put(`/favorites/${kind}/${id}`, { on: !data.favorite }));
    if (ok) await refresh();
  };
  const size = small ? 14 : 16;
  return (
    <>
      <button
        type="button"
        className={cx("btn", small && "btn-small", data.queued && "active")}
        aria-pressed={data.queued}
        onClick={toggleQueue}
        title={data.queued ? t("Take it out of the queue") : t("Put it at the end of the read-later queue")}
        data-testid="queue-toggle"
      >
        {data.queued ? <ListChecks size={size} /> : <ListPlus size={size} />}{" "}
        {data.queued ? t("In the queue (#{n})", { n: data.position ?? "?" }) : t("Add to queue")}
      </button>
      <button
        type="button"
        className={cx("btn", small && "btn-small", "fav-toggle", data.favorite && "active")}
        aria-pressed={data.favorite}
        aria-label={data.favorite ? t("Remove from favourites") : t("Add to favourites")}
        title={data.favorite ? t("Remove from favourites") : t("Add to favourites")}
        onClick={toggleFavorite}
        data-testid="favorite-toggle"
      >
        <Heart size={size} fill={data.favorite ? "currentColor" : "none"} />
      </button>
    </>
  );
}

// --- what an item is ---------------------------------------------------------------------------------------------

function kindLabel(item: ListItem): string {
  switch (groupOf(item)) {
    case "series":
      return t("A series");
    case "book":
      return t("Book");
    case "audiobook":
      return t("Audiobook");
    case "video":
      return t("Video course");
    default:
      return item.comic?.library_kind === "manga" ? t("Manga") : t("Comic");
  }
}

export function itemTitle(item: ListItem): string {
  if (item.series) return item.series.year ? `${item.series.name} (${item.series.year})` : item.series.name;
  if (item.comic) return item.comic.library_kind === "book" ? bookTitle(item.comic) : comicTitle(item.comic);
  if (item.audiobook) return item.audiobook.title;
  return item.video?.title ?? "";
}

/** An audiobook's own (square) cover is shown whole, never cropped to the portrait tile. */
function wholeCover(item: ListItem): boolean {
  return !item.series && !item.comic && !!item.audiobook;
}

function itemCover(item: ListItem): string | null {
  return item.series?.cover_url ?? item.comic?.cover_url ?? item.audiobook?.cover_url ?? item.video?.cover_url ?? null;
}

export function continueLabel(item: ListItem): string {
  return t(continueKey(item));
}

/** One line under the title: what is next in a series, how far the user is. */
export function itemLine(item: ListItem): string {
  if (item.series) {
    const s = item.series;
    const next = item.next ? numberLabel(item.next) || item.next.title || "" : "";
    const parts = [t("{n}/{total} read", { n: s.read_count, total: s.count })];
    if (next) parts.unshift(item.again ? t("Everything read · from {n}", { n: next }) : t("Next: {n}", { n: next }));
    return parts.join(" · ");
  }
  if (item.comic) {
    const c = item.comic;
    const where = c.progress?.percentage ? `${Math.round(c.progress.percentage * 100)}%` : "";
    // a book in a cycle names the cycle; a book alone (its stand-in series carries its own title) does not repeat it
    const cycle = c.library_kind === "book" && c.title && c.series_name !== c.title ? c.series_name : "";
    return [cycle, c.year, where].filter(Boolean).join(" · ");
  }
  if (item.audiobook) {
    const a = item.audiobook;
    const share = a.progress?.share ? `${Math.round(a.progress.share * 100)}%` : "";
    return [a.author, share].filter(Boolean).join(" · ");
  }
  const v = item.video;
  if (!v) return "";
  return [v.author, v.progress ? t("{n} of {total} lessons watched", { n: v.progress.done, total: v.progress.total }) : ""]
    .filter(Boolean).join(" · ");
}

/** A list item as the card its kind always has (Home's rows, the favourites grid). */
export function ListItemCard({ item }: { item: ListItem }) {
  if (item.series) return <SeriesCard series={item.series} />;
  if (item.comic) return <ComicCard comic={item.comic} />;
  if (item.audiobook) return <AudiobookCard book={item.audiobook} />;
  if (item.video) return <VideoCard course={item.video} />;
  return null;
}

/** The first item of the queue, shown big: what to read next. */
export function QueueNext({ item }: { item: ListItem }) {
  const Icon = item.kind === "audiobook" ? Headphones : item.kind === "video" ? Play : BookOpen;
  return (
    <div className="queue-next" data-testid="queue-next">
      <Link to={itemPage(item)} className="queue-next-cover" aria-label={itemTitle(item)}>
        <Cover src={itemCover(item)} alt={itemTitle(item)} className={wholeCover(item) ? "cover-whole" : undefined} />
      </Link>
      <div className="queue-next-text">
        <div className="eyebrow">{t("Next in the queue")} · {kindLabel(item)}</div>
        <Link to={itemPage(item)} className="queue-next-title">
          {itemTitle(item)}
        </Link>
        <div className="muted small">{itemLine(item)}</div>
        <Link to={continueLink(item)} className="btn btn-primary btn-small">
          <Icon size={14} /> {continueLabel(item)}
        </Link>
      </div>
    </div>
  );
}

/** A row of the queue page and of the favourites list: small cover, kind, title, line, and the caller's buttons. */
export function ListRow({ item, children, next }: { item: ListItem; children?: ReactNode; next?: boolean }) {
  return (
    <li className={cx("list-row", next && "is-next")} data-testid="list-row" data-kind={item.kind} data-id={item.id}>
      {item.position != null && <span className="list-pos">{item.position}</span>}
      <Link to={itemPage(item)} className="list-cover" aria-label={itemTitle(item)}>
        <Cover src={itemCover(item)} alt={itemTitle(item)} className={wholeCover(item) ? "cover-whole" : undefined} />
      </Link>
      <div className="list-text">
        <span className="fmt">{kindLabel(item)}</span>
        <Link to={itemPage(item)} className="list-title">
          {itemTitle(item)}
        </Link>
        <div className="muted small">{itemLine(item)}</div>
      </div>
      <div className="list-actions">{children}</div>
    </li>
  );
}

/** The selection bars: put every ticked thing at the end of the queue / among the favourites (in the order shown). */
export function BulkListButtons({ kind, ids, disabled, onDone }: { kind: ListKind; ids: number[]; disabled?: boolean; onDone?: () => void }) {
  const run = useRun();
  const refresh = useListRefresh();
  const apply = async (path: string, ok: string) => {
    if (await run(() => api.post(path, { kind, ids, on: true }), ok)) {
      await refresh();
      onDone?.();
    }
  };
  return (
    <>
      <button className="btn btn-small" disabled={disabled || !ids.length} onClick={() => apply("/queue/apply", t("Added to the queue"))} data-testid="bulk-queue">
        <ListPlus size={14} /> {t("Add to queue")}
      </button>
      <button className="btn btn-small" disabled={disabled || !ids.length} onClick={() => apply("/favorites/apply", t("Added to favourites"))} data-testid="bulk-favorite">
        <Heart size={14} /> {t("Add to favourites")}
      </button>
    </>
  );
}
