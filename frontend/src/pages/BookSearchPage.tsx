// 0.56: "Search inside books": the text of EPUB and PDF books (services/fulltext.py). A hit opens the reader at
// the chapter (EPUB, the matched word looked up there) or the page (PDF).
import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { Link, useSearchParams } from "react-router";
import { api } from "../api";
import { useUser } from "../App";
import { Cover, Empty } from "../components/Cards";
import { LoadError } from "../components/LoadError";
import SearchBox from "../components/SearchBox";
import { useRun } from "../components/Toast";
import { t } from "../i18n";
import { hitLink, type IndexStatus, type SearchAnswer } from "../reading";
import { bytes, comicTitle } from "../util";

export default function BookSearchPage() {
  const user = useUser();
  const run = useRun();
  const [params, setParams] = useSearchParams();
  const q = params.get("q") || "";

  const { data: status, refetch } = useQuery({
    queryKey: ["fulltext-status"],
    queryFn: () => api.get<IndexStatus>("/fulltext/status"),
  });
  const { data: found, isFetching, error, refetch: searchAgain } = useQuery({
    queryKey: ["fulltext", q],
    queryFn: () => api.get<SearchAnswer>(`/fulltext?q=${encodeURIComponent(q)}`),
    enabled: !!q,
  });

  const indexNow = async () => {
    if (await run(() => api.post("/fulltext/index"), t("Indexing started: see the jobs list"))) {
      void refetch();
    }
  };

  return (
    <div className="page book-search">
      <div className="page-head">
        <div>
          <h1>{t("Search inside books")}</h1>
          <div className="muted small">
            {status
              ? [
                  t("{n} books indexed", { n: status.indexed }),
                  status.no_text ? t("{n} without a text layer (scans: not searchable)", { n: status.no_text }) : "",
                  status.pending ? t("{n} waiting to be indexed", { n: status.pending }) : "",
                  user.is_admin && status.size ? t("index {size}", { size: bytes(status.size) }) : "",
                ]
                  .filter(Boolean)
                  .join(" · ")
              : ""}
          </div>
        </div>
        {user.is_admin && !!status?.pending && (
          <button className="btn" onClick={indexNow} title={t("Read the books that are not in the index yet, now")}>
            <RefreshCw size={16} /> {t("Index now")}
          </button>
        )}
      </div>
      <div className="toolbar">
        <SearchBox
          value={q}
          onSearch={(text) => setParams(text ? { q: text } : {}, { replace: true })}
          placeholder={t("Words from the text of a book…")}
          label={t("Search inside books")}
          delay={400}
          trim
          grow
          autoFocus
        />
      </div>
      <p className="muted small">
        {t("EPUB and PDF books. Diacritics do not matter (“zolw” finds “żółw”), a word also finds its longer forms (“kot” finds “kota”); put words in quotes for an exact phrase.")}
      </p>
      {!q ? null : error && !found ? (
        <LoadError error={error} onRetry={searchAgain} busy={isFetching} />
      ) : !found ? (
        <div className="page-loading" />
      ) : found.books.length === 0 ? (
        <Empty>{isFetching ? t("Searching…") : t("Nothing found.")}</Empty>
      ) : (
        <>
          <div className="muted small mb">
            {t("{n} books", { n: found.total_books })}
            {found.capped && " · " + t("only the best matches are shown: add a word to narrow it down")}
          </div>
          <ul className="search-results">
            {found.books.map((b) => (
              <li key={b.comic_id} className="search-book">
                <Link to={`/comic/${b.book.id}`} className="search-cover">
                  <Cover src={b.book.cover_url} alt={comicTitle(b.book)} />
                </Link>
                <div className="grow search-hits">
                  <Link to={`/comic/${b.book.id}`} className="strong">
                    {comicTitle(b.book)}
                  </Link>
                  <span className="muted small"> · {b.file_ext.replace(/^\./, "").toUpperCase()}</span>
                  <ul>
                    {b.hits.map((h, i) => (
                      <li key={i}>
                        <Link to={hitLink(b.comic_id, b.kind, h)} className="search-hit">
                          <span className="search-where small muted">
                            {b.kind === "pdf"
                              ? t("Page {n}", { n: h.unit + 1 })
                              : h.label || t("Chapter {n}", { n: h.unit + 1 })}
                          </span>
                          <span className="search-snippet">
                            {h.snippet.map(([part, hit], j) => (hit ? <mark key={j}>{part}</mark> : <span key={j}>{part}</span>))}
                          </span>
                        </Link>
                      </li>
                    ))}
                  </ul>
                  {b.more > 0 && <div className="muted small">{t("and {n} more places", { n: b.more })}</div>}
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
