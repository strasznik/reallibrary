// "Queue and favourites": the whole read-later queue (reorder, remove, continue) and the whole
// favourites list (filter by type, remove). Per user (api/lists.py).
import { useQuery } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, ArrowUpToLine, BookOpen, Headphones, Heart, ListX, Play } from "lucide-react";
import { Link, useSearchParams } from "react-router";
import { api, type ListItem } from "../api";
import { Empty } from "../components/Cards";
import { continueLabel, ListRow, useListRefresh } from "../components/Lists";
import { LoadError } from "../components/LoadError";
import { continueLink, GROUP_LABELS, groupOf, LIST_GROUPS, type ListGroup } from "../lists";
import { useRun } from "../components/Toast";
import { t } from "../i18n";
import { cx } from "../util";

type Tab = "queue" | "favorites";

export default function ListsPage() {
  const [params, setParams] = useSearchParams();
  const tab: Tab = params.get("tab") === "favorites" ? "favorites" : "queue";
  const set = (key: string, value: string | null) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  };
  return (
    <div className="page lists-page">
      <div className="page-head">
        <div>
          <h1>{t("Queue and favourites")}</h1>
          <div className="muted">{t("What you want to read next, in your order, and what you love. Only you see them.")}</div>
        </div>
      </div>
      <div className="toolbar">
        <div className="segmented" role="tablist">
          <button role="tab" aria-selected={tab === "queue"} className={cx(tab === "queue" && "active")} onClick={() => set("tab", null)}>
            {t("Queue")}
          </button>
          <button role="tab" aria-selected={tab === "favorites"} className={cx(tab === "favorites" && "active")} onClick={() => set("tab", "favorites")}>
            {t("Favourites")}
          </button>
        </div>
      </div>
      {tab === "queue" ? <QueueList /> : <FavoriteList group={(params.get("type") as ListGroup | null) ?? null} onGroup={(g) => set("type", g)} />}
    </div>
  );
}

function ContinueButton({ item }: { item: ListItem }) {
  const Icon = item.kind === "audiobook" ? Headphones : item.kind === "video" ? Play : BookOpen;
  return (
    <Link to={continueLink(item)} className="btn btn-small btn-primary" data-testid="queue-continue">
      <Icon size={14} /> <span className="btn-label">{continueLabel(item)}</span>
    </Link>
  );
}

function QueueList() {
  const run = useRun();
  const refresh = useListRefresh();
  const { data, isLoading, error, refetch, isFetching } = useQuery({ queryKey: ["lists", "queue"], queryFn: () => api.get<{ total: number; items: ListItem[] }>("/queue"), staleTime: 0 });
  if (error && !data) return <LoadError error={error} onRetry={refetch} busy={isFetching} />;
  if (isLoading || !data) return <div className="page-loading" />;
  const items = data.items;
  if (!items.length) {
    return (
      <Empty>
        <h2>{t("The queue is empty")}</h2>
        <p>{t("Use “Add to queue” on a series, a comic, a book, an audiobook or a course. Finished things leave the queue by themselves.")}</p>
      </Empty>
    );
  }
  const move = async (item: ListItem, to: "up" | "down" | "top") => {
    if (await run(() => api.post(`/queue/${item.kind}/${item.id}/move`, { to }))) await refresh();
  };
  const remove = async (item: ListItem) => {
    if (await run(() => api.del(`/queue/${item.kind}/${item.id}`), t("Removed from the queue"))) await refresh();
  };
  return (
    <>
      <ol className="list-rows" aria-label={t("Queue")}>
        {items.map((item, i) => (
          <ListRow key={`${item.kind}-${item.id}`} item={item} next={i === 0}>
            <ContinueButton item={item} />
            <button className="icon-btn" disabled={i === 0} onClick={() => move(item, "top")} title={t("To the top")} aria-label={t("To the top")} data-testid="queue-top">
              <ArrowUpToLine size={16} />
            </button>
            <button className="icon-btn" disabled={i === 0} onClick={() => move(item, "up")} title={t("Move up")} aria-label={t("Move up")} data-testid="queue-up">
              <ArrowUp size={16} />
            </button>
            <button className="icon-btn" disabled={i === items.length - 1} onClick={() => move(item, "down")} title={t("Move down")} aria-label={t("Move down")} data-testid="queue-down">
              <ArrowDown size={16} />
            </button>
            <button className="icon-btn" onClick={() => remove(item)} title={t("Take it out of the queue")} aria-label={t("Take it out of the queue")} data-testid="queue-remove">
              <ListX size={16} />
            </button>
          </ListRow>
        ))}
      </ol>
      <p className="muted small">{t("Finished things leave the queue by themselves. For a book the queue is the same as “Want to read”.")}</p>
    </>
  );
}

function FavoriteList({ group, onGroup }: { group: ListGroup | null; onGroup: (g: ListGroup | null) => void }) {
  const run = useRun();
  const refresh = useListRefresh();
  const { data, isLoading, error, refetch, isFetching } = useQuery({ queryKey: ["lists", "favorites"], queryFn: () => api.get<{ total: number; items: ListItem[] }>("/favorites"), staleTime: 0 });
  if (error && !data) return <LoadError error={error} onRetry={refetch} busy={isFetching} />;
  if (isLoading || !data) return <div className="page-loading" />;
  const counts = new Map<ListGroup, number>();
  for (const item of data.items) counts.set(groupOf(item), (counts.get(groupOf(item)) ?? 0) + 1);
  const shown = group ? data.items.filter((i) => groupOf(i) === group) : data.items;
  const remove = async (item: ListItem) => {
    if (await run(() => api.put(`/favorites/${item.kind}/${item.id}`, { on: false }), t("Removed from favourites"))) await refresh();
  };
  if (!data.items.length) {
    return (
      <Empty>
        <h2>{t("No favourites yet")}</h2>
        <p>{t("Tap the heart on a series, a comic, a book, an audiobook or a course.")}</p>
      </Empty>
    );
  }
  return (
    <>
      <div className="chips list-filter" role="group" aria-label={t("Type")}>
        <button type="button" className={cx("chip", !group && "active")} onClick={() => onGroup(null)}>
          {t("All")} <span className="muted">{data.items.length}</span>
        </button>
        {LIST_GROUPS.filter((g) => counts.get(g)).map((g) => (
          <button key={g} type="button" className={cx("chip", group === g && "active")} onClick={() => onGroup(g)} data-testid={`fav-filter-${g}`}>
            {t(GROUP_LABELS[g])} <span className="muted">{counts.get(g)}</span>
          </button>
        ))}
      </div>
      <ul className="list-rows" aria-label={t("Favourites")}>
        {shown.map((item) => (
          <ListRow key={`${item.kind}-${item.id}`} item={item}>
            <ContinueButton item={item} />
            <button className="icon-btn fav-toggle active" onClick={() => remove(item)} title={t("Remove from favourites")} aria-label={t("Remove from favourites")} data-testid="fav-remove">
              <Heart size={16} fill="currentColor" />
            </button>
          </ListRow>
        ))}
      </ul>
    </>
  );
}
