// Saved articles: the Articles library's page (the address field, the list: title, date, site). The article itself is
// pages/ArticlePage.tsx; the bookmarklet's window pages/SaveArticle.tsx. Logic: articleBookmarklet.ts.
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { BookmarkPlus, Search } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { ApiError, articleApi, type ArticleFilter, type ArticleItem, type ArticleSort, type Library } from "../api";
import { rowDate, siteOf } from "../articleBookmarklet";
import { t, tn } from "../i18n";
import { cx, fileDate } from "../util";
import { Empty, SimilarNote } from "./Cards";
import { InactiveReason } from "./SettingControls";
import { useToast } from "./Toast";

const PAGE = 50;
const FILTERS: [ArticleFilter, string][] = [["all", "All"], ["unread", "Unread"], ["read", "Read"]];
const SORTS: [ArticleSort, string][] = [["saved", "Saved date"], ["published", "Published date"]];
/** after a save, the list is asked again this often for a while (the page is fetched and filed by a job) */
const AFTER_SAVE_MS = 3000;
const AFTER_SAVE_FOR_MS = 90_000;

/** One article in the list: the title and the date first, the site under them; read ones dimmed. */
export function ArticleRow({ item, sort }: { item: ArticleItem; sort: ArticleSort }) {
  const date = rowDate(item, sort);
  const site = item.site || siteOf(item.url);
  return (
    <Link to={`/article/${item.id}`} className={cx("article-row", item.read && "is-read")} data-testid="article-row">
      <div className="article-row-main">
        <span className="article-row-title">{item.title || t("Untitled")}</span>
        <span className="article-row-date" title={sort === "published" && item.published_at ? t("Published") : t("Saved")}>
          {date ? fileDate(date) : ""}
        </span>
      </div>
      <div className="article-row-sub small muted">
        {site && <span className="article-row-site">{site}</span>}
        {item.words > 0 && <span>{tn(item.words, "{n} word", "{n} words")}</span>}
        {!item.read && item.percentage != null && item.percentage > 0.02 && (
          <span>{t("{n}% read", { n: Math.round(item.percentage * 100) })}</span>
        )}
        {item.read && <span>{t("Read")}</span>}
        {item.missing && <span className="warn-text">{t("Missing")}</span>}
      </div>
    </Link>
  );
}

/** The address field: saves the page behind an address (the server fetches it, a job). */
export function SaveAddress({ fetch, onSaved }: { fetch: boolean; onSaved: (articleId?: number | null) => void }) {
  const toast = useToast();
  const navigate = useNavigate();
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [duplicate, setDuplicate] = useState<{ id: number | null; message: string } | null>(null);
  const save = async (again = false) => {
    const address = url.trim();
    if (!address) return;
    setBusy(true);
    try {
      const res = await articleApi.save(address, again);
      setDuplicate(null);
      setUrl("");
      toast(t("Saving the page… it shows up in the list in a moment."), "success");
      onSaved(res.article_id);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        const existing = err.data?.existing;
        setDuplicate({ id: typeof existing === "number" ? existing : null, message: err.message });
      } else toast(err instanceof ApiError ? err.message : t("Error"), "error");
    } finally {
      setBusy(false);
    }
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void save(false);
  };
  return (
    <form className="article-save" onSubmit={submit}>
      <div className="row gap-s wrap">
        <input
          type="url"
          className="grow article-save-input"
          value={url}
          onChange={(e) => {
            setUrl(e.target.value);
            setDuplicate(null);
          }}
          placeholder={t("Address of a web page (https://…)")}
          aria-label={t("Address of a web page to save")}
          disabled={!fetch}
          data-testid="article-url"
        />
        <button className="btn btn-primary" disabled={!fetch || busy || !url.trim()} data-testid="article-save">
          <BookmarkPlus size={16} /> {t("Save")}
        </button>
      </div>
      {!fetch && <InactiveReason why={t("Fetching pages is switched off (Admin → Libraries → Articles and YouTube)")} />}
      {duplicate && (
        <div className="alert small row gap-s wrap center-v">
          <span className="grow">{duplicate.message}</span>
          {duplicate.id && (
            <button type="button" className="btn btn-small" onClick={() => navigate(`/article/${duplicate.id}`)}>
              {t("Open it")}
            </button>
          )}
          <button type="button" className="btn btn-small" disabled={busy} onClick={() => void save(true)}>
            {t("Save again")}
          </button>
        </div>
      )}
    </form>
  );
}

/** An Articles library's page: save by address, filter, sort, search, the list (newest first). */
export function ArticleLibrary({ library }: { library: Library }) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState("");
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<ArticleFilter>("all");
  const [sort, setSort] = useState<ArticleSort>("saved");
  const [watchUntil, setWatchUntil] = useState(0);
  useEffect(() => {
    const id = window.setTimeout(() => setQ(draft.trim()), 300);
    return () => window.clearTimeout(id);
  }, [draft]);
  const query = useInfiniteQuery({
    queryKey: ["articles", q, filter, sort],
    queryFn: ({ pageParam }) => articleApi.list({ q, similar: true, filter, sort, offset: pageParam, limit: PAGE }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0);
      return loaded < last.total && last.items.length ? loaded : undefined;
    },
    refetchInterval: () => (Date.now() < watchUntil ? AFTER_SAVE_MS : false),
  });
  const { isLoading, error, refetch, isFetchingNextPage, hasNextPage, fetchNextPage } = query;
  const first = query.data?.pages[0];
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];
  const total = first?.total ?? library.comic_count ?? 0;
  const fetchOn = first?.fetch ?? true;
  const afterSave = () => {
    setWatchUntil(Date.now() + AFTER_SAVE_FOR_MS);
    void qc.invalidateQueries({ queryKey: ["articles"] });
  };
  return (
    <div className="page article-library">
      <div className="page-head">
        <div>
          <h1>{library.name}</h1>
          <div className="muted">{tn(total, "{n} article", "{n} articles")}</div>
        </div>
      </div>
      <SaveAddress fetch={fetchOn} onSaved={afterSave} />
      <div className="toolbar wrap">
        <label className="search grow">
          <Search size={16} />
          <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder={t("Search title or site")}
                 aria-label={t("Search title or site")} data-testid="articles-search" />
        </label>
        <div className="segmented small" role="group" aria-label={t("Show")}>
          {FILTERS.map(([k, label]) => (
            <button key={k} type="button" className={cx(filter === k && "active")} onClick={() => setFilter(k)}>
              {t(label)}
            </button>
          ))}
        </div>
        <select value={sort} onChange={(e) => setSort(e.target.value as ArticleSort)} aria-label={t("Sort")}>
          {SORTS.map(([k, label]) => <option key={k} value={k}>{t(label)}</option>)}
        </select>
      </div>
      {isLoading ? (
        <div className="page-loading" />
      ) : error && !query.data ? (
        <Empty>
          <p>{t("The articles could not be loaded.")}</p>
          <button className="btn" onClick={() => void refetch()}>{t("Try again")}</button>
        </Empty>
      ) : !items.length ? (
        <Empty>
          {q || filter !== "all" ? (
            t("Nothing found in your library.")
          ) : (
            <div className="prose article-empty">
              <p><b>{t("No articles yet.")}</b> {t("Three ways to save one:")}</p>
              <ul>
                <li>{t("paste the address of a page into the field above;")}</li>
                <li>
                  {t("add the “Save to RealLibrary” button to your browser's bookmarks bar")} (<Link to="/account#save-button">{t("My account")}</Link>)
                  {" "}{t("and press it on the page you are reading;")}
                </li>
                <li>{t("drop a Markdown (.md) or MHTML (.mhtml) file into this library's Inbox folder.")}</li>
              </ul>
            </div>
          )}
        </Empty>
      ) : (
        <>
          <SimilarNote on={first?.similar} />
          <div className="article-list" data-testid="article-list">
            {items.map((a) => <ArticleRow key={a.id} item={a} sort={sort} />)}
          </div>
          {hasNextPage && (
            <div className="row center gap-s audio-more">
              <button className="btn" disabled={isFetchingNextPage} onClick={() => void fetchNextPage()}>
                {t("Show more ({n} of {total})", { n: items.length, total })}
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
