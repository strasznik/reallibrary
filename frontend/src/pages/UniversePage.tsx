import { useQuery } from "@tanstack/react-query";
import { Globe } from "lucide-react";
import { Link, useParams } from "react-router";
import { api, type ComicSummary } from "../api";
import { universeGroups } from "../bookUniverses";
import { ComicCard, Empty, Grid } from "../components/Cards";
import { LoadError } from "../components/LoadError";
import { t, tn } from "../i18n";

const LIMIT = 500;

/** 0.79: a universe of books: its books across cycles and authors, grouped by cycle (bookUniverses.ts), the
 *  books without a cycle last. The list is GET /comics?universe= (the Books filter's own query). */
export default function UniversePage() {
  const { name = "" } = useParams();
  const query = useQuery({
    queryKey: ["comics", "universe", name],
    queryFn: () =>
      api.get<{ total: number; items: ComicSummary[] }>(`/comics?universe=${encodeURIComponent(name)}&sort=series&limit=${LIMIT}`),
  });
  const books = query.data?.items ?? [];
  const groups = universeGroups(books);
  // two series of one name (runs of other years): the heading names the year too
  const names = groups.map((g) => g.name);
  const label = (g: (typeof groups)[number]) => {
    const year = g.books[0]?.series_year;
    return names.filter((n) => n === g.name).length > 1 && year ? `${g.name} (${year})` : g.name;
  };
  const libraryId = books[0]?.library_id;
  const total = query.data?.total ?? 0;
  return (
    <div className="page">
      {libraryId != null && (
        <div className="crumbs">
          <Link to={`/library/${libraryId}?universe=${encodeURIComponent(name)}`}>{t("Books")}</Link> / {t("Universe")}
        </div>
      )}
      <h1 className="break">
        <Globe size={20} /> {name}
      </h1>
      <div className="muted mb">
        {tn(total, "{n} book", "{n} books")}
        {" · "}
        {tn(groups.filter((g) => g.name).length, "{n} cycle", "{n} cycles")}
        {total > books.length && ` · ${t("first {n} shown", { n: books.length })}`}
      </div>
      {query.isLoading ? (
        <div className="page-loading" />
      ) : query.error && !query.data ? (
        <LoadError error={query.error} onRetry={query.refetch} busy={query.isFetching} />
      ) : !books.length ? (
        <Empty>{t("No books of this universe yet.")}</Empty>
      ) : (
        groups.map((g) => (
          <section key={g.key} className="universe-group">
            <h2>
              {g.name && g.series_id != null ? (
                <Link to={`/series/${g.series_id}`}>{label(g)}</Link>
              ) : (
                t("Books outside a cycle")
              )}{" "}
              <span className="muted small">({g.books.length})</span>
            </h2>
            <Grid>
              {g.books.map((c) => (
                <ComicCard key={c.id} comic={c} />
              ))}
            </Grid>
          </section>
        ))
      )}
    </div>
  );
}
