// A log of what was applied (Admin -> Tools), newest first: the newest portion, and "Show older" for the next ones, so
// that everything in it can be taken back however old it is. The server answers {total, items} and with `before` (the id
// of the last entry shown) the entries older than that one.
import { useInfiniteQuery, type QueryKey } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { LoadError } from "./LoadError";

interface Portion<T> {
  total: number;
  items: T[];
}

export function useLog<T extends { id: number }>({ queryKey, url, enabled = true }: { queryKey: QueryKey; url: string; enabled?: boolean }) {
  const query = useInfiniteQuery({
    queryKey,
    queryFn: ({ pageParam }) => api.get<Portion<T>>(`${url}?before=${pageParam}`),
    initialPageParam: 0,
    getNextPageParam: (last, pages) =>
      last.items.length && pages.reduce((n, p) => n + p.items.length, 0) < last.total ? last.items[last.items.length - 1].id : undefined,
    enabled,
  });
  const rows = query.data?.pages.flatMap((p) => p.items) ?? [];
  let foot: ReactNode = null;
  if (query.error) foot = <LoadError error={query.error} onRetry={query.refetch} busy={query.isFetching} />;
  else if (query.hasNextPage)
    foot = (
      <button className="btn btn-small" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()} data-testid="log-older">
        {t("Show older ({n} of {total})", { n: rows.length, total: query.data!.pages[0].total })}
      </button>
    );
  return {
    rows,
    /** entries in the whole log */
    total: query.data?.pages[0]?.total ?? 0,
    /** goes under the rows: "Show older", or why the log could not be loaded */
    foot,
  };
}
