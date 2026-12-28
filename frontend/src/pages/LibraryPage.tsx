import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useBookTypes } from "../bookTypes";
import { Circle, CircleCheck, Combine, Globe, Pencil, RefreshCw, Sparkles, SquareCheck, TextSearch, X } from "lucide-react";
import { Fragment, useEffect, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import { api, ApiError, type BookUniverse, type Library, type PublisherSummary, type SeriesSummary, type TitleSummary } from "../api";
import { universePath } from "../bookUniverses";
import { useUser } from "../App";
import { useAiProvider } from "../components/AiProviderChooser";
import { BulkBar, useBulkSelection } from "../components/BulkSelect";
import { BulkListButtons } from "../components/Lists";
import MergePublishersDialog from "../components/MergePublishersDialog";
import MergeSeriesDialog, { useAfterMerge, type MergeTarget } from "../components/MergeSeriesDialog";
import { selectionPreset } from "../mergeSummary";
import { AudiobookLibrary } from "../components/Audiobooks";
import { BookExportButton } from "../components/BookExport";
import { VideoLibrary } from "../components/Videos";
import { PodcastLibrary } from "../components/Podcasts";
import { ArticleLibrary } from "../components/Articles";
import { WatchLaterLibrary } from "../components/WatchLater";
import { Empty, Grid, PublisherCard, SimilarNote } from "../components/Cards";
import { LoadError } from "../components/LoadError";
import MagazinesToJoin from "../components/MagazinesToJoin";
import SearchBox from "../components/SearchBox";
import { useShelves } from "../components/Shelves";
import { ComicTile, SeriesTile, TitleTile } from "../components/Tiles";
import { useRun, useToast } from "../components/Toast";
import { useCoverPages } from "../components/useCoverPages";
import { useEndMark, usePortion } from "../components/usePortion";
import { SHELF_STATUSES, STATUS_LABELS } from "../reading";
import { createLatest } from "../latest";
import { firstOf } from "../portions";
import { cx, KIND_LABELS, LANGUAGES } from "../util";
import { getLang, t, tn } from "../i18n";
import { useCapability } from "../components/useCapability";
import { canGoBackToDump } from "../backToDump";
import { MANAGED } from "../libraryMode";
import { SavedViewsBar } from "../components/SavedViews";
import ReadingOrderLink from "../components/ReadingOrderLink";
import { formatChips, layoutKey, otherFilters, parseFormats, readLayout, startLayout, titleSections, toggleFormat, viewParams, writeLayout, type Layout } from "../libraryViews";

type View = Layout | "publishers";

// "relevance" is offered while there is a search text (services/browse_sort.py)
const SERIES_SORTS = [
  ["relevance", "Best match"],
  ["name", "Name"],
  ["year_desc", "Series start (newest)"],
  ["year_asc", "Series start (oldest)"],
  ["added_desc", "Recently added"],
  ["read_desc", "Recently read"],
] as const;

const COMIC_SORTS = [
  ["relevance", "Best match"],
  ["series", "Series and number"],
  ["year_desc", "Series start (newest)"],
  ["year_asc", "Series start (oldest)"],
  ["release_desc", "Release year (newest)"],
  ["release_asc", "Release year (oldest)"],
  ["added_desc", "Newest files"],
  ["added_asc", "Oldest files"],
  ["read_desc", "Recently read"],
  ["title", "Title"],
  ["pages_desc", "Page count"],
] as const;

const PORTION = 200; // cards of series and titles drawn at a time

// 0.37: filters the AI search fills (POST /search/ai), each shown as a chip the user can change or remove
const AI_FILTERS = [
  ["series", "Series name"],
  ["writer", "Writer"],
  ["artist", "Artist"],
  ["year_from", "From year"],
  ["year_to", "To year"],
] as const;
type AiFilterKey = (typeof AI_FILTERS)[number][0];

interface AiSearchAnswer {
  filters: (Partial<Record<AiFilterKey | "text" | "status" | "format" | "language" | "tag" | "publisher", string | number>> & { publisher_id?: number }) | null;
  notice: string | null;
  provider: string | null;
}

/** A filter chip: click the value to change it, the cross removes it. */
function FilterChip({ label, value, numeric, onChange }: { label: string; value: string; numeric?: boolean; onChange: (v: string | null) => void }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  const commit = () => {
    setEditing(false);
    const v = draft.trim();
    if (v === value) return;
    if (numeric && v && !/^\d{4}$/.test(v)) return setDraft(value);
    onChange(v || null);
  };
  return (
    <span className="chip active filter-chip">
      {editing ? (
        <label>
          {label}:{" "}
          <input
            autoFocus
            className="chip-input"
            inputMode={numeric ? "numeric" : undefined}
            size={Math.max(4, draft.length + 1)}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={commit}
            onKeyDown={(e) => {
              if (e.key === "Enter") commit();
              if (e.key === "Escape") {
                setDraft(value);
                setEditing(false);
              }
            }}
          />
        </label>
      ) : (
        <button type="button" className="chip-edit" title={t("Change")} onClick={() => setEditing(true)}>
          {label}: {value} <Pencil size={11} />
        </button>
      )}
      <button type="button" className="chip-remove" aria-label={t("Remove")} title={t("Remove")} onClick={() => onChange(null)}>
        <X size={12} />
      </button>
    </span>
  );
}

/** an audiobook library has its own page (AudiobookLibrary); every other kind lists series and files. */
export default function LibraryPage() {
  const { id } = useParams();
  const user = useUser();
  const { data: libraries, error, refetch, isFetching } = useQuery({ queryKey: ["libraries"], queryFn: () => api.get<Library[]>("/libraries") });
  const library = libraries?.find((l) => l.id === Number(id));
  if (error && !libraries) return <div className="page"><LoadError error={error} onRetry={refetch} busy={isFetching} /></div>;
  if (!libraries) return <div className="page-loading" />;
  if (library?.kind === "audiobook") return <AudiobookLibrary key={library.id} library={library} isAdmin={user.is_admin} />;
  if (library?.kind === "video") return <VideoLibrary key={library.id} library={library} isAdmin={user.is_admin} />;
  if (library?.kind === "podcast") return <PodcastLibrary key={library.id} library={library} />;
  if (library?.kind === "article") return <ArticleLibrary key={library.id} library={library} />;
  if (library?.kind === "watch_later") return <WatchLaterLibrary key={library.id} library={library} />;
  return <ComicLibraryPage key={id} />;
}

function ComicLibraryPage() {
  const { id } = useParams();
  const libraryId = Number(id);
  const user = useUser();
  const toast = useToast();
  const qc = useQueryClient();
  const run = useRun();
  const [params, setParams] = useSearchParams();
  // the layout the user picked last in this library (this browser) unless the address names one
  const storage = typeof localStorage === "undefined" ? undefined : localStorage;
  const remembered = readLayout(storage, layoutKey(user.id, libraryId));
  const { data: libraries } = useQuery({ queryKey: ["libraries"], queryFn: () => api.get<Library[]>("/libraries") });
  const library = libraries?.find((l) => l.id === libraryId);
  const title = params.get("title") || ""; // one character or title (backend services/title_groups.py)
  const view = (params.get("view") as View) || startLayout(library?.kind, remembered, title);
  // newest releases first unless another order is chosen; the titles by name
  const sort = params.get("sort") || (view === "titles" ? "name" : "year_desc");
  const status = params.get("status") || "";
  const format = params.get("format") || "";
  const q = params.get("q") || "";
  const tag = params.get("tag") || "";
  const language = params.get("language") || "";
  const bookType = params.get("book_type") || "";
  const authorId = params.get("author_id") || ""; // 0.56: books of one author (services/book_authors.py)
  const shelf = params.get("shelf") || ""; // 0.56: a reading status or an own shelf (Books libraries)
  const universe = params.get("universe") || ""; // 0.79: books of one universe, every cycle and author
  const publisherId = params.get("publisher");
  const aiFilters = Object.fromEntries(AI_FILTERS.map(([k]) => [k, params.get(k) || ""])) as Record<AiFilterKey, string>;
  const aiCap = useCapability("ai");
  const aiOn = user.is_admin && aiCap.show;
  const pickAi = useAiProvider();
  const [asking, setAsking] = useState(false);
  const [aiNotice, setAiNotice] = useState<string | null>(null);
  const typed = useRef(q); // what stands in the search field now
  const [path] = useState(() => window.location.pathname);
  const [questions] = useState(createLatest);
  useEffect(() => questions.forget, [questions]); // the page is left: no answer may bring it back
  const select = useBulkSelection();
  const [merging, setMerging] = useState(false);
  /** 0.49: "Merge (N)" on the series grid: the dialog limited to the selected series */
  const [mergingSeries, setMergingSeries] = useState(false);
  const afterMerge = useAfterMerge();

  const set = (patch: Record<string, string | null>) => {
    const next = new URLSearchParams(window.location.search); // now, not when the page was drawn last
    for (const [k, v] of Object.entries(patch)) {
      if (v === null || v === "") next.delete(k);
      else next.set(k, v);
    }
    setParams(next, { replace: true });
  };

  // leaving the files view or changing the filters drops the selection
  const { stop: stopSelecting } = select;
  const aiKey = AI_FILTERS.map(([k]) => aiFilters[k]).join("|");
  useEffect(() => stopSelecting(), [view, libraryId, q, status, format, tag, language, bookType, authorId, shelf, universe, title, publisherId, sort, aiKey, stopSelecting]);

  const { data: bookTypes } = useBookTypes(library?.kind === "book");
  const isBooks = library?.kind === "book";
  const chips = formatChips(library?.kind);
  const pickedFormats = parseFormats(format);
  const { data: shelfCounts } = useShelves(isBooks);
  const { data: bookAuthors } = useQuery({
    queryKey: ["book-authors"],
    queryFn: () => api.get<{ id: number; name: string; books: number }[]>("/books/authors"),
    enabled: library?.kind === "book",
    staleTime: 60_000,
  });

  const { data: universes } = useQuery({
    queryKey: ["book-universes"],
    queryFn: () => api.get<BookUniverse[]>("/books/universes"),
    enabled: isBooks,
    staleTime: 60_000,
  });

  const filterQs = new URLSearchParams({ library_id: String(libraryId), sort });
  if (q) {
    filterQs.set("q", q);
    filterQs.set("similar", "true"); // nothing matches: what resembles it, under a note
  }
  if (status) filterQs.set("status", status);
  if (publisherId) filterQs.set("publisher_id", publisherId);
  if (bookType) filterQs.set("book_type", bookType);
  if (authorId) filterQs.set("author_id", authorId);
  if (shelf && isBooks) filterQs.set("shelf", shelf);
  if (universe && isBooks) filterQs.set("universe", universe);
  if (format) filterQs.set("format", format); // 0.58: the series view filters by format too
  if (tag) filterQs.set("tag", tag); // the cards of series and titles then count the comics of that tag and language
  if (language) filterQs.set("language", language);

  const titlesQuery = useQuery({
    queryKey: ["series", "titles", filterQs.toString()],
    queryFn: () => api.get<TitleSummary[]>(`/titles?${filterQs}`),
    enabled: view === "titles",
  });
  const seriesQs = new URLSearchParams(filterQs);
  if (title) seriesQs.set("title", title);
  const seriesQuery = useQuery({
    queryKey: ["series", seriesQs.toString()],
    queryFn: () => api.get<SeriesSummary[]>(`/series?${seriesQs}`),
    enabled: view === "series",
  });
  const titleLink = (key: string) => {
    const next = new URLSearchParams(params);
    next.delete("sort");
    next.set("view", "series");
    next.set("title", key);
    return `/library/${libraryId}?${next}`;
  };
  useEffect(() => {
    if (title) window.scrollTo(0, 0); // from a card far down the titles to the top of its series
  }, [title]);
  const titleName = title.startsWith("u:") ? title.slice(2) : seriesQuery.data?.[0]?.title_name ?? "…";
  const publishersQuery = useQuery({
    queryKey: ["publishers", libraryId],
    queryFn: () => api.get<PublisherSummary[]>(`/libraries/${libraryId}/publishers`),
    enabled: view === "publishers" || !!publisherId,
  });

  const comicQs = new URLSearchParams(filterQs);
  for (const [k] of AI_FILTERS) if (aiFilters[k]) comicQs.set(k, aiFilters[k]);
  const covers = useCoverPages(comicQs.toString(), view === "comics");
  const coversEnd = useEndMark(covers.hasMore, covers.grow, covers.shown);
  // the series and titles come all at once (their number, "Select all"); their cards are drawn in portions
  const cards = usePortion(view, PORTION);
  const listLength = (view === "series" ? seriesQuery.data : view === "titles" ? titlesQuery.data : undefined)?.length ?? 0;
  const listEnd = useEndMark(listLength > cards.shown, cards.grow, cards.shown);

  const rescan = async () => {
    if (await run(() => api.post("/jobs", { type: "scan", params: { library_id: libraryId } }))) toast(t("Scanning the library for changes…"));
  };

  // "Ask AI": the sentence in the search field becomes filters; a slow or busy AI leaves the plain search on screen
  const askAi = async (text: string) => {
    if (!text || asking) return;
    const provider = await pickAi();
    if (!provider) return;
    const asked = questions.ask();
    // the answer counts only for the page and the text it was asked for: the user may have moved on
    const wanted = () => asked() && window.location.pathname === path && typed.current.trim() === text;
    setAsking(true);
    setAiNotice(null);
    set({ q: text }); // the plain search shows meanwhile (and stays when the AI cannot help)
    try {
      const res = await api.post<AiSearchAnswer>("/search/ai", { text, provider, lang: getLang() });
      const f = res.filters;
      if (!wanted()) {
        // the user searches for something else by now: nothing changes
      } else if (!f) {
        setAiNotice(res.notice ?? t("The AI found no filters in this search: showing the plain search"));
      } else {
        const str = (v: string | number | undefined) => (v === undefined || v === null ? null : String(v));
        set({
          view: "comics",
          q: str(f.text),
          series: str(f.series),
          writer: str(f.writer),
          artist: str(f.artist),
          year_from: str(f.year_from),
          year_to: str(f.year_to),
          status: str(f.status),
          format: str(f.format),
          language: str(f.language),
          tag: str(f.tag),
          publisher: str(f.publisher_id),
        });
      }
    } catch (err) {
      if (wanted()) setAiNotice(err instanceof ApiError ? err.message : t("The AI did not answer in time or is unavailable: showing the plain search"));
    }
    setAsking(false);
  };
  const anyAiFilter = AI_FILTERS.some(([k]) => aiFilters[k]);

  const publisherName = publisherId
    ? publishersQuery.data?.find((p) => String(p.id) === publisherId)?.name ?? "…"
    : null;
  const sections = titleSections(title ? seriesQuery.data ?? [] : []);
  const seriesParts: [string, SeriesSummary[]][] = title
    ? ([["Runs", sections.runs], ["Collection lines", sections.lines], ["Single books", sections.books]] as [string, SeriesSummary[]][]).filter(([, part]) => part.length)
    : [["", seriesQuery.data ?? []]];
  const { items: comics, total } = covers;
  // 0.49: the selected series in the grid's order, as the Merge dialog names them
  const pickedSeries = view === "series" ? (seriesQuery.data ?? []).filter((s) => select.ids.has(s.id)) : [];
  // 0.61: the ticked series marked as read / unread; with the format filter on, only that format
  const [markingSeries, setMarkingSeries] = useState(false);
  const markSeries = async (completed: boolean) => {
    setMarkingSeries(true);
    let count = 0;
    const ok = await run(async () => {
      const res = await api.post<{ count: number }>("/comics/series-read", {
        series_ids: pickedSeries.map((s) => s.id),
        completed,
        ...(format ? { format } : {}),
        ...(tag ? { tag } : {}),
        ...(language ? { language } : {}),
      });
      count = res.count;
    });
    setMarkingSeries(false);
    if (!ok) return;
    toast(completed ? t("Marked {n} comics as read", { n: count }) : t("Marked {n} comics as unread", { n: count }), "success");
    qc.invalidateQueries();
    select.stop();
  };
  const markHint = tag || language ? t("Only the comics that the filters show") : format ? t("Only their comics of the chosen format") : undefined;
  const seriesPreset = selectionPreset(pickedSeries.map((s) => ({ id: s.id, comics: s.count_all ?? s.count, library_id: s.library_id })));
  const mergeRows: MergeTarget[] = pickedSeries.map((s) => ({
    id: s.id,
    name: s.name,
    year: s.year,
    comics: s.count_all ?? s.count, // merging takes whole series, whatever the filters show of them
    authors: s.writers?.slice(0, 2),
    authors_all: s.writers,
    key: "",
    same_name: false,
  }));
  const mergeTarget = seriesPreset ? pickedSeries.find((s) => s.id === seriesPreset.targetId) : undefined;

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>{library?.name ?? t("Library")}</h1>
          <div className="muted">
            {library
              ? `${t(KIND_LABELS[library.kind])} · ${t("{series} series · {comics} files", { series: library.series_count, comics: library.comic_count })}`
              : ""}
          </div>
        </div>
        <div className="row gap-s wrap">
          {isBooks && <BookExportButton />}
          {user.is_admin && (
            <button className="btn" onClick={rescan} title={t("Look through the library folder for new or changed files")}>
              <RefreshCw size={16} /> {t("Scan for changes")}
            </button>
          )}
        </div>
      </div>

      <div className="toolbar">
        <div className="segmented">
          {(
            [
              ...(library?.kind === "comic" ? [["titles", "Titles"] as const] : []),
              ["series", "Series"],
              ["publishers", "Publishers"],
              // every item as a cover, no series grouping (a Books library lists its files)
              ["comics", isBooks ? "All files" : "Covers"],
            ] as const
          ).map(([v, label]) => (
            <button
              key={v}
              className={cx(view === v && "active")}
              aria-pressed={view === v}
              onClick={() => {
                if (v !== "publishers") writeLayout(storage, layoutKey(user.id, libraryId), v);
                set({ view: v, sort: null, title: null, publisher: v === "publishers" ? null : publisherId });
              }}
            >
              {t(label)}
            </button>
          ))}
        </div>
        <SearchBox value={q} onSearch={(text) => set({ q: text })} placeholder={t("Search…")} textRef={typed}>
          {(text) =>
            aiOn && (
              <button
                className="btn"
                disabled={aiCap.disabled || !text.trim() || asking}
                onClick={() => askAi(text.trim())}
                title={aiCap.hint || t("Turn what you typed into filters, e.g. “unread Batman by Snyder after 2011”. The plain search stays as it is.")}
              >
                <Sparkles size={16} /> {asking ? t("Asking the AI…") : t("Ask AI")}
              </button>
            )
          }
        </SearchBox>
        {view !== "publishers" && (
          <>
            <select value={sort} onChange={(e) => set({ sort: e.target.value })} aria-label={t("Sort")}>
              {(view === "comics" ? COMIC_SORTS : SERIES_SORTS).filter(([v]) => v !== "relevance" || q || sort === v).map(([v, label]) => (
                <option key={v} value={v}>
                  {t(label)}
                </option>
              ))}
            </select>
            <select value={status} onChange={(e) => set({ status: e.target.value })} aria-label={t("Reading status")}>
              <option value="">{t("All")}</option>
              <option value="unread">{t("Unread")}</option>
              <option value="reading">{t("In progress")}</option>
              <option value="read">{t("Read")}</option>
            </select>
          </>
        )}
        {/* 0.77: a magazine library has no comic formats to filter by (TPB, omnibus, manga volumes); comics and
            manga tick formats as chips below, several at once */}
        {!chips.length && (view === "comics" || view === "titles" || (view === "series" && !isBooks)) && library?.kind !== "magazine" && (
          <select value={format} onChange={(e) => set({ format: e.target.value })} aria-label={t("Format")}>
            <option value="">{t("Any format")}</option>
            <option value="issue">{t("Issues")}</option>
            <option value="one_shot">{t("One-shots")}</option>
            {library?.kind !== "manga" && <option value="annual">{t("Annuals")}</option>}
            <option value="manga">{t("Manga volumes")}</option>
            <option value="tpb">{t("TPBs")}</option>
            <option value="omnibus">{t("Omnibuses")}</option>
            <option value="story_arc">{t("Story arcs")}</option>
            {view === "comics" && <option value="book">{t("Books")}</option>}
          </select>
        )}
        {library?.kind === "book" && view !== "publishers" && !!bookTypes?.types.length && (
          <select value={bookType} onChange={(e) => set({ book_type: e.target.value })} aria-label={t("Book type")}>
            <option value="">{t("Any type")}</option>
            {bookTypes.types.map((x) => (
              <option key={x.name} value={x.name}>
                {x.name} ({x.books})
              </option>
            ))}
            <option value="none">{t("Without a type")}</option>
          </select>
        )}
        {library?.kind === "book" && view !== "publishers" && !!bookAuthors?.length && (
          <select value={authorId} onChange={(e) => set({ author_id: e.target.value })} aria-label={t("Author")}>
            <option value="">{t("Any author")}</option>
            {bookAuthors.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name} ({a.books})
              </option>
            ))}
          </select>
        )}
        {isBooks && view !== "publishers" && (!!universes?.length || !!universe) && (
          <select value={universe} onChange={(e) => set({ universe: e.target.value })} aria-label={t("Universe")}>
            <option value="">{t("Any universe")}</option>
            {universe && !universes?.some((u) => u.name === universe) && <option value={universe}>{universe}</option>}
            {(universes ?? []).map((u) => (
              <option key={u.name} value={u.name}>
                {u.name} ({u.books})
              </option>
            ))}
          </select>
        )}
        {isBooks && universe && (
          <Link className="btn" to={universePath(universe)} title={t("The books of this universe grouped by cycle")}>
            <Globe size={16} /> {t("Show by cycle")}
          </Link>
        )}
        {isBooks && view !== "publishers" && (
          <select value={shelf} onChange={(e) => set({ shelf: e.target.value })} aria-label={t("Shelf")}>
            <option value="">{t("Any shelf")}</option>
            {SHELF_STATUSES.map((s) => (
              <option key={s} value={s}>
                {t(STATUS_LABELS[s])} ({shelfCounts?.statuses.find((x) => x.key === s)?.count ?? 0})
              </option>
            ))}
            {(shelfCounts?.shelves ?? []).map((sh) => (
              <option key={sh.id} value={String(sh.id)}>
                {sh.name} ({sh.count})
              </option>
            ))}
          </select>
        )}
        {isBooks && (
          <Link className="btn" to="/search-books" title={t("Search the text of EPUB and PDF books")}>
            <TextSearch size={16} /> {t("Search inside books")}
          </Link>
        )}
        {view !== "publishers" && (
          <select value={language} onChange={(e) => set({ language: e.target.value })} aria-label={t("Language")}>
            <option value="">{t("Any language")}</option>
            {LANGUAGES.map(([code, label]) => (
              <option key={code} value={code}>
                {t(label)}
              </option>
            ))}
            <option value="unknown">{t("Unknown")}</option>
          </select>
        )}
        {view === "comics" && (user.is_admin || isBooks) && (
          <>
            <button
              className={cx("btn", select.active && "active")}
              onClick={() => (select.active ? select.stop() : select.start())}
              title={t("Tick several comics to edit them or mark them as read at once")}
            >
              <SquareCheck size={16} /> {select.active ? t("Done selecting") : t("Select")}
            </button>
            {select.active && (
              <button className="btn btn-ghost" onClick={async () => select.selectAll((await covers.upToDate()).map((c) => c.id))}>
                {t("Select all (loaded)")}
              </button>
            )}
          </>
        )}
        {/* 0.49: merging is for admins; 0.61: everyone may tick series to mark them as read */}
        {view === "series" && !!seriesQuery.data?.length && (
          <>
            <button
              className={cx("btn", select.active && "active")}
              onClick={() => (select.active ? select.stop() : select.start())}
              title={user.is_admin ? t("Tick several series to merge them or mark them as read") : t("Tick several series to mark them as read")}
            >
              <SquareCheck size={16} /> {select.active ? t("Done selecting") : t("Select")}
            </button>
            {select.active && (
              <button className="btn btn-ghost" onClick={() => select.selectAll((seriesQuery.data ?? []).map((s) => s.id))}>
                {t("Select all on this page")}
              </button>
            )}
          </>
        )}
      </div>

      {view !== "publishers" && chips.length > 0 && (
        <div className="chips format-chips" role="group" aria-label={t("Formats")}>
          <button type="button" className={cx("chip", !pickedFormats.length && "active")} aria-pressed={!pickedFormats.length} onClick={() => set({ format: null })}>
            {t("Any format")}
          </button>
          {chips.map(([f, label]) => {
            const on = pickedFormats.includes(f);
            return (
              <button
                key={f}
                type="button"
                className={cx("chip", on && "active")}
                aria-pressed={on}
                data-format={f}
                onClick={() => set({ format: toggleFormat(format, f, chips.map(([x]) => x)) })}
              >
                {t(label)}
              </button>
            );
          })}
        </div>
      )}
      {view !== "publishers" && library && <SavedViewsBar libraryId={libraryId} current={viewParams(params, view)} blocked={otherFilters(params).length > 0} />}

      {aiNotice && (
        <p className="muted small ai-notice">
          <Sparkles size={13} /> {aiNotice}{" "}
          <button className="icon-btn small" aria-label={t("Close")} onClick={() => setAiNotice(null)}>
            <X size={12} />
          </button>
        </p>
      )}
      {(title || publisherName || (tag && view !== "publishers") || (view === "comics" && anyAiFilter)) && (
        <div className="chips">
          {view === "comics" &&
            AI_FILTERS.filter(([k]) => aiFilters[k]).map(([k, label]) => (
              <FilterChip key={k} label={t(label)} value={aiFilters[k]} numeric={k.startsWith("year")} onChange={(v) => set({ [k]: v })} />
            ))}
          {title && view === "series" && (
            <button className="chip active" onClick={() => set({ title: null, view: "titles", sort: null })} title={t("Back to all titles")}>
              {t("Title")}: {titleName} <X size={12} />
            </button>
          )}
          {publisherName && (
            <button className="chip active" onClick={() => set({ publisher: null })}>
              {t("Publisher")}: {publisherName} <X size={12} />
            </button>
          )}
          {tag && view !== "publishers" && (
            <button className="chip active" onClick={() => set({ tag: null })}>
              {t("Tag")}: {tag} <X size={12} />
            </button>
          )}
        </div>
      )}

      {(library?.kind === "comic" || library?.kind === "manga") && (q || (title && view === "series" && titleName !== "…")) && (
        <div className="row gap-s wrap reading-order-offer">
          <ReadingOrderLink name={q || titleName} />
        </div>
      )}

      {view === "publishers" && user.is_admin && (
        <div className="row gap-s mb">
          <button className="btn" onClick={() => setMerging(true)}>
            <Combine size={16} /> {t("Merge publishers")}
          </button>
        </div>
      )}
      {merging && <MergePublishersDialog onClose={() => setMerging(false)} />}
      {view === "publishers" && publishersQuery.error && !publishersQuery.data && (
        <LoadError error={publishersQuery.error} onRetry={publishersQuery.refetch} busy={publishersQuery.isFetching} />
      )}
      {view === "publishers" && (
        <Grid>
          {publishersQuery.data?.map((p) => (
            <PublisherCard key={p.id} publisher={p} onClick={() => set({ view: "series", publisher: String(p.id) })} />
          ))}
        </Grid>
      )}

      <SimilarNote on={view === "titles" ? titlesQuery.data?.[0]?.similar
        : view === "series" ? seriesQuery.data?.[0]?.similar
        : view === "comics" ? covers.similar : false} />
      {view === "titles" &&
        (titlesQuery.isLoading ? (
          <div className="page-loading" />
        ) : titlesQuery.error && !titlesQuery.data ? (
          <LoadError error={titlesQuery.error} onRetry={titlesQuery.refetch} busy={titlesQuery.isFetching} />
        ) : !titlesQuery.data?.length ? (
          <Empty>{q ? t("No series match your search.") : t("No series yet.")}</Empty>
        ) : (
          <Grid>
            {titlesQuery.data.slice(0, cards.shown).map((x) => (
              <TitleTile key={x.key} title={x} to={titleLink(x.key)} lang={getLang()} />
            ))}
          </Grid>
        ))}

      {view === "series" && user.is_admin && library?.kind === "magazine" && <MagazinesToJoin libraryId={library.id} />}
      {view === "series" &&
        (seriesQuery.isLoading ? (
          <div className="page-loading" />
        ) : seriesQuery.error && !seriesQuery.data ? (
          <LoadError error={seriesQuery.error} onRetry={seriesQuery.refetch} busy={seriesQuery.isFetching} />
        ) : !seriesQuery.data?.length ? (
          <Empty>{q ? t("No series match your search.") : t("No series yet.")}</Empty>
        ) : (
          firstOf(seriesParts, cards.shown).map(([label, part], i) => (
            <Fragment key={label || "all"}>
              {label && <h2 className="title-section">{t(label)} <span className="muted">({seriesParts[i][1].length})</span></h2>}
              <Grid>
                {part.map((s) => (
                  <SeriesTile
                    key={s.id}
                    series={s}
                    noWriters={library?.kind === "magazine"}
                    selecting={select.active}
                    picked={select.ids.has(s.id)}
                    onToggle={select.toggle}
                    onHold={select.startWith}
                    lang={getLang()}
                  />
                ))}
              </Grid>
            </Fragment>
          ))
        ))}
      {listLength > 0 && <div ref={listEnd} style={{ height: 1 }} />}
      {view === "series" && select.active && (
        <div className="bulk-bar" role="toolbar" aria-label={t("Selected series")}>
          <span className="strong">{t("{n} selected", { n: pickedSeries.length })}</span>
          <button className="btn btn-small" disabled={!pickedSeries.length || markingSeries} onClick={() => markSeries(true)}
            title={markHint}>
            <CircleCheck size={14} /> {format ? t("Mark this format as read") : t("Mark as read")}
          </button>
          <button className="btn btn-small" disabled={!pickedSeries.length || markingSeries} onClick={() => markSeries(false)}
            title={markHint}>
            <Circle size={14} /> {format ? t("Mark this format as unread") : t("Mark as unread")}
          </button>
          <BulkListButtons kind="series" ids={pickedSeries.map((s) => s.id)} disabled={markingSeries} onDone={select.stop} />
          {user.is_admin && (
          <button
            className="btn btn-small btn-primary"
            disabled={!seriesPreset}
            onClick={() => setMergingSeries(true)}
            title={
              pickedSeries.length < 2
                ? t("Tick at least two series to merge them")
                : !seriesPreset
                  ? t("Series of different libraries cannot be merged")
                  : undefined
            }
          >
            <Combine size={14} /> {t("Merge ({n})", { n: pickedSeries.length })}
          </button>
          )}
          <button className="btn btn-small btn-ghost" onClick={select.stop}>
            {t("Cancel")}
          </button>
        </div>
      )}
      {mergingSeries && seriesPreset && mergeTarget && (
        <MergeSeriesDialog
          series={{ id: mergeTarget.id, name: mergeTarget.name, year: mergeTarget.year }}
          only={mergeRows}
          onClose={() => setMergingSeries(false)}
          onMerged={(r, target) => {
            setMergingSeries(false);
            select.stop();
            afterMerge(r, target);
          }}
        />
      )}

      {view === "comics" && (
        <>
          {total !== undefined && <div className="muted small mb">{tn(total, "{n} file", "{n} files")}</div>}
          {covers.isLoading ? (
            <div className="page-loading" />
          ) : comics.length > 0 ? (
            <div ref={covers.box}>
              <Grid>
                {comics.map((c) => (
                  <ComicTile
                    key={c.id}
                    comic={c}
                    selecting={select.active}
                    picked={select.ids.has(c.id)}
                    onToggle={select.toggle}
                    onHold={user.is_admin || isBooks ? select.startWith : undefined}
                    lang={getLang()}
                  />
                ))}
              </Grid>
            </div>
          ) : (
            !covers.failed && <Empty>{t("Nothing found.")}</Empty>
          )}
          {covers.failed && <LoadError error={covers.failed.error} onRetry={covers.failed.refetch} busy={covers.failed.isFetching} />}
          <div ref={coversEnd} style={{ height: 1 }} />
          {select.active && <BulkBar ids={select.ids} onDone={select.stop} shelves={isBooks} books={isBooks} hides={library?.capabilities?.mode === "in_place"}
                                      toDump={!!library && canGoBackToDump({ is_dump: library.is_dump, library_kind: library.kind }, (library.capabilities ?? MANAGED).can_move_files)} />}
        </>
      )}
    </div>
  );
}
