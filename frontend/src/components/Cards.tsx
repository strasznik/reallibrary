import { ChevronLeft, ChevronRight, CircleCheck, NotebookPen, Paperclip, Repeat2, Search, Square, SquareCheck, TriangleAlert } from "lucide-react";
import { Children, useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode, type SyntheticEvent } from "react";
import { Link } from "react-router";
import { ApiError, type ComicSummary, type MissingVolume, type PublisherSummary, type SearchLink, type SeriesSummary, type TitleSummary } from "../api";
import { coverDate, coverMonth, issueNumber } from "../magazine";
import { cx, formatLabel, numberLabel, progressFraction, readState, seriesLabel, yearSpan } from "../util";
import { locale, t, tn } from "../i18n";
import { AuthorLinks } from "./AuthorLinks";
import BestVersion, { type VersionMarks } from "./BestVersion";
import { useLongPress } from "./useLongPress";

export function FormatBadge({ format, kind }: { format: ComicSummary["format"]; kind?: string | null }) {
  if (format === "issue" || format === "unknown") return null;
  return <span className={`fmt fmt-${format}`}>{formatLabel(format, kind)}</span>;
}

/** 0.90: the user's own notes or files exist for this series / item / course (``has_notes``, database only). */
export function NotesMark({ on }: { on?: boolean }) {
  if (!on) return null;
  return (
    <span className="fmt fmt-notes" title={t("Has my notes or files")} aria-label={t("Has my notes or files")} data-testid="notes-mark">
      <NotebookPen size={11} />
    </span>
  );
}

/** onError for a raw cover <img> whose markup cannot use <Cover>: a cover that cannot be served (thumbnails
 *  disk missing) leaves an empty space of the same size instead of a broken-image icon. */
export function hideBrokenImage(e: SyntheticEvent<HTMLImageElement>) {
  e.currentTarget.style.visibility = "hidden";
}

export function Cover({ src, alt, className }: { src: string | null; alt: string; className?: string }) {
  // a cover that cannot be served (unreadable file, or the thumbnails disk is missing) shows the placeholder
  const [failed, setFailed] = useState<string | null>(null);
  const ok = src && failed !== src;
  return (
    <div className={cx("cover", className)}>
      {ok ? (
        <img src={src} alt={alt} loading="lazy" decoding="async" draggable={false} onError={() => setFailed(src)} />
      ) : (
        <div className="cover-empty" />
      )}
    </div>
  );
}

/** Bulk-selection state for a card: when given, the card toggles instead of navigating. */
export interface CardSelect {
  selected: boolean;
  onToggle: () => void;
}

export function ComicCard({
  comic,
  showSeries = true,
  highlight,
  to,
  note,
  select,
  authors,
  fileTypes,
  attachments,
  versions,
  seriesCover,
  onLongPress,
}: {
  comic: ComicSummary;
  showSeries?: boolean;
  highlight?: string;
  to?: string;
  note?: string;
  select?: CardSelect;
  /** the main writer/author, shown under the title (series page) */
  authors?: string[];
  /** 0.29: a book's file types (EPUB, PDF, ...) shown as badges instead of "Book", and its attachments */
  fileTypes?: string[];
  attachments?: number;
  /** 0.43: "Best" / "Lower quality" when the series holds several files of this number */
  versions?: VersionMarks;
  /** 0.77: this tile is the series cover (series page, covers view) */
  seriesCover?: boolean;
  /** a long press (touch, or a held mouse button) starts the selection with this card ticked */
  onLongPress?: () => void;
}) {
  const press = useLongPress(select ? undefined : onLongPress);
  const state = readState(comic);
  const frac = progressFraction(comic);
  const magazine = comic.library_kind === "magazine";
  const special = magazine && !!comic.special;
  const num = special ? "" : numberLabel(magazine ? { ...comic, number: issueNumber(comic.number), number_kind: "issue", format: "issue" } : comic);
  // inside a series the card names the item itself: which volume, its title and who wrote it
  const inSeries = !showSeries;
  const heading = showSeries
    ? seriesLabel(comic)
    : special ? comic.title || t("Special") : [num, comic.title].filter(Boolean).join(": ") || seriesLabel(comic);
  // 0.77: a magazine issue shows its cover date where a comic shows its year: in words on its series page
  const when = magazine ? (inSeries ? coverMonth(comic, locale()) : coverDate(comic.year, comic.month)) || null : comic.year;
  // an edition filed in its run under the run's name keeps its line ("Example Hero by Ann Writer")
  const sub = inSeries ? [comic.edition_line, authors?.join(", "), when] : [special ? comic.title || t("Special") : num, when];
  const body = (
    <>
      <div className="card-cover">
        <Cover src={comic.cover_url} alt={comic.series_name} />
        <div className="card-badges">
          {fileTypes?.length ? (
            fileTypes.map((type) => (
              <span key={type} className="fmt fmt-filetype" title={t("{type} file", { type })}>
                {type}
              </span>
            ))
          ) : comic.library_kind === "magazine" && comic.format === "book" ? (
            // 0.77: a magazine issue in an e-book format is no "Book": its file type
            <span className="fmt fmt-filetype">{(comic.file_name.match(/\.([^.]+)$/)?.[1] ?? "").toUpperCase()}</span>
          ) : (
            <FormatBadge format={comic.format} kind={comic.library_kind} />
          )}
          {comic.fan_made && (
            <span className="fmt" title={t("Single issues somebody bound into one file, not a published book")}>
              {t("Fan-made")}
            </span>
          )}
          {comic.reprints && (
            // 1.3: a collected edition: which issues it reprints
            <span className="fmt fmt-reprint" title={t("Reprints {list}", { list: comic.reprints })}>
              <Repeat2 size={11} aria-hidden /> {comic.reprints}
            </span>
          )}
          {!!attachments && (
            <span className="fmt" title={t("{n} attachments", { n: attachments })}>
              <Paperclip size={11} /> {attachments}
            </span>
          )}
          {comic.language && <span className="fmt fmt-lang">{comic.language.toUpperCase()}</span>}
          <NotesMark on={comic.has_notes} />
          {versions && <BestVersion marks={versions} />}
          {seriesCover && (
            <span className="fmt fmt-series-cover" title={t("This is the series cover")}>
              {t("Series cover")}
            </span>
          )}
          {comic.error && (
            <span className="fmt fmt-error" title={comic.error}>
              <TriangleAlert size={12} />
            </span>
          )}
        </div>
        {select && (
          <span className="select-check" aria-hidden>
            {select.selected ? <SquareCheck size={18} /> : <Square size={18} />}
          </span>
        )}
        {state === "read" && (
          <span className="read-check" title={t("Read")}>
            <CircleCheck size={20} />
          </span>
        )}
        {highlight && <span className="ribbon">{highlight}</span>}
        {frac > 0 && frac < 1 && (
          <div className="progress-line">
            <div style={{ width: `${frac * 100}%` }} />
          </div>
        )}
      </div>
      <div className="card-text">
        <div className="card-title" title={heading}>
          {heading}
        </div>
        <div className="card-sub" title={sub.filter(Boolean).join(" · ")}>
          {inSeries && authors?.length && !select ? (
            <>
              <AuthorLinks names={authors} inCard />
              {when ? ` · ${when}` : ""}
            </>
          ) : (
            sub.filter(Boolean).join(" · ") || " "
          )}
        </div>
        {note && (
          <div className="card-note" title={note}>
            {note}
          </div>
        )}
      </div>
    </>
  );
  const className = cx("card", state === "read" && "is-read", select?.selected && "is-selected", onLongPress && !select && "can-press");
  if (select) {
    return (
      <button type="button" className={className} onClick={select.onToggle} aria-pressed={select.selected}>
        {body}
      </button>
    );
  }
  return (
    <Link to={to ?? `/comic/${comic.id}`} className={className} {...press}>
      {body}
    </Link>
  );
}

/** A magazine's contents: "12 numbered issues · 3 specials". */
export function issueCounts(issues: number, specials: number): string {
  return [
    issues || !specials ? tn(issues, "{n} numbered issue", "{n} numbered issues") : null,
    specials ? tn(specials, "{n} special", "{n} specials") : null,
  ].filter(Boolean).join(" · ");
}

/** ``select`` (0.49, a library's series grid): the card toggles instead of opening the series. */
/** ``noWriters`` (0.77): a magazine: no author line (its "author" is the publisher, shown on the series page). */
export function SeriesCard({ series, badge, select, noWriters, onLongPress }: { series: SeriesSummary; badge?: string; select?: CardSelect; noWriters?: boolean; /** a long press starts the selection with this series ticked */ onLongPress?: () => void }) {
  const press = useLongPress(select ? undefined : onLongPress);
  const done = series.read_count === series.count;
  const fresh = series.new_count ?? 0;
  const className = cx("card", done && "is-read", select && "selecting", select?.selected && "is-selected", onLongPress && !select && "can-press");
  const body = (
    <>
      <div className="card-cover stack">
        <Cover src={series.cover_url} alt={series.name} />
        <span className="count-pill">{series.count}</span>
        {(badge || fresh > 0 || series.has_notes) && (
          <div className="card-badges">
            <NotesMark on={series.has_notes} />
            {fresh > 0 && (
              <span className="fmt fmt-new" title={t("{n} new since you finished the series", { n: fresh })}>
                {t("New")}
              </span>
            )}
            {badge && <span className="fmt">{badge}</span>}
          </div>
        )}
        {done && (
          <span className="read-check" title={t("Whole series read")}>
            <CircleCheck size={20} />
          </span>
        )}
        {series.read_count > 0 && !done && (
          <div className="progress-line">
            <div style={{ width: `${(series.read_count / series.count) * 100}%` }} />
          </div>
        )}
        {select && (
          <span className="select-check" aria-hidden>
            {select.selected ? <SquareCheck size={18} /> : <Square size={18} />}
          </span>
        )}
      </div>
      <div className="card-text">
        <div className="card-title" title={(series.year ? `${series.name} (${series.year})` : series.name) + (series.same_label ? ` · #${series.id}` : "")}>
          {series.name}
          {series.year && <span className="muted"> ({yearSpan(series)})</span>}
          {series.same_label && <span className="muted"> · #{series.id}</span>}
        </div>
        {!noWriters && series.writers?.length > 0 && (
          <div className="card-sub card-writer" title={series.writers.join(", ")}>
            {/* no links inside the toggle button while selecting */}
            {select ? series.writers.join(", ") : <AuthorLinks names={series.writers} inCard />}
          </div>
        )}
        {noWriters && <div className="card-sub">{issueCounts(series.count - (series.special_count ?? 0), series.special_count ?? 0)}</div>}
        <div className="card-sub">
          {[
            series.read_count ? t("{n}/{total} read", { n: series.read_count, total: series.count }) : null,
            fresh > 0 ? t("{n} new", { n: fresh }) : null,
          ]
            .filter(Boolean)
            .join(" · ") || " "}
        </div>
      </div>
    </>
  );
  if (select) {
    return (
      <button type="button" className={className} onClick={select.onToggle} aria-pressed={select.selected}>
        {body}
      </button>
    );
  }
  return (
    <Link to={`/series/${series.id}`} className={className} {...press}>
      {body}
    </Link>
  );
}

/** A character or title: opens its series, or the series itself when it is the only one. */
export function TitleCard({ title, to }: { title: TitleSummary; to: string }) {
  const done = title.read_count === title.count;
  return (
    <Link to={title.series_id ? `/series/${title.series_id}` : to} className={cx("card", done && "is-read")}>
      <div className="card-cover stack">
        <Cover src={title.cover_url} alt={title.name} />
        <span className="count-pill">{title.count}</span>
        {title.new_count > 0 && (
          <div className="card-badges">
            <span className="fmt fmt-new">{t("New")}</span>
          </div>
        )}
        {done && (
          <span className="read-check" title={t("Everything read")}>
            <CircleCheck size={20} />
          </span>
        )}
        {title.read_count > 0 && !done && (
          <div className="progress-line">
            <div style={{ width: `${(title.read_count / title.count) * 100}%` }} />
          </div>
        )}
      </div>
      <div className="card-text">
        <div className="card-title" title={title.name}>
          {title.name}
        </div>
        <div className="card-sub">{tn(title.series, "{n} series", "{n} series")}</div>
      </div>
    </Link>
  );
}

export function PublisherCard({ publisher, onClick }: { publisher: PublisherSummary; onClick: () => void }) {
  return (
    <button className="card publisher-card" onClick={onClick}>
      <div className="card-cover">
        <Cover src={publisher.cover_url} alt={publisher.name} />
        <div className="publisher-overlay">{publisher.name}</div>
      </div>
      <div className="card-text">
        <div className="card-sub">
          {t("{series} series · {comics} comics", { series: publisher.series_count, comics: publisher.comic_count })}
        </div>
      </div>
    </button>
  );
}

export function Grid({ children }: { children: ReactNode }) {
  return <div className="grid">{children}</div>;
}

/** Smallest shelf card: the grid's base width (Admin "Cover size" scales it), fixed on phones; mirrors styles.css. */
function shelfCardWidth(row: HTMLElement): number {
  if (window.matchMedia("(max-width: 520px)").matches) return 118;
  return 150 * (parseFloat(getComputedStyle(row).getPropertyValue("--cover-scale")) || 1.25);
}

/** One page of a shelf: the content width plus one gap (the step from a page's first card to the next page's). */
function pageWidth(row: HTMLElement): number {
  const style = getComputedStyle(row);
  const gap = parseFloat(style.columnGap) || 0;
  return row.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) + gap;
}

/**
 * A horizontal row paged like a carousel: as many whole cards as fit the width, previous/next arrows that move
 * by one page, a "2 / 4" indicator, and swipe on touch (snapping to the first card of each page).
 */
export function Shelf({ title, children, action, tour }: { title: string; children: ReactNode; action?: ReactNode; tour?: string }) {
  const rowRef = useRef<HTMLDivElement>(null);
  const count = Children.count(children);
  const [perPage, setPerPage] = useState(0); // 0 = not measured yet: CSS keeps the plain strip
  const [page, setPage] = useState(0);
  const frame = useRef(0);

  const pages = perPage ? Math.ceil(count / perPage) : 1;

  const updatePage = useCallback(() => {
    const row = rowRef.current;
    if (!row || !perPage) return;
    const atEnd = row.scrollLeft >= row.scrollWidth - row.clientWidth - 2;
    setPage(atEnd ? Math.ceil(count / perPage) - 1 : Math.round(row.scrollLeft / pageWidth(row)));
  }, [count, perPage]);

  // how many whole cards fit; re-measured when the row is resized (window, rotation, side panels)
  useLayoutEffect(() => {
    const row = rowRef.current;
    if (!row) return;
    const measure = () => {
      const gap = parseFloat(getComputedStyle(row).columnGap) || 0;
      setPerPage(Math.max(1, Math.floor(pageWidth(row) / (shelfCardWidth(row) + gap))));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(row);
    return () => observer.disconnect();
  }, []);

  // swipes snap to the first card of each page only
  useLayoutEffect(() => {
    const row = rowRef.current;
    if (!row || !perPage) return;
    Array.from(row.children).forEach((el, i) => {
      (el as HTMLElement).style.scrollSnapAlign = i % perPage === 0 ? "start" : "none";
    });
    updatePage();
  }, [perPage, count, updatePage]);

  useEffect(() => () => cancelAnimationFrame(frame.current), []);

  const onScroll = () => {
    cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(updatePage);
  };
  const go = (dir: 1 | -1) => {
    const row = rowRef.current;
    if (row) row.scrollBy({ left: dir * pageWidth(row), behavior: "smooth" });
  };

  return (
    <section className="shelf" data-tour={tour}>
      <div className="shelf-head">
        <h2>{title}</h2>
        <div className="shelf-tools">
          {action}
          {pages > 1 && (
            <div className="shelf-pager">
              <button type="button" className="icon-btn" onClick={() => go(-1)} disabled={page <= 0} aria-label={t("Previous page")}>
                <ChevronLeft size={20} />
              </button>
              <span className="muted small" aria-live="polite">
                {page + 1} / {pages}
              </span>
              <button type="button" className="icon-btn" onClick={() => go(1)} disabled={page >= pages - 1} aria-label={t("Next page")}>
                <ChevronRight size={20} />
              </button>
            </div>
          )}
        </div>
      </div>
      <div
        className={cx("shelf-row", perPage > 0 && "paged")}
        ref={rowRef}
        onScroll={onScroll}
        style={perPage ? ({ "--per-page": perPage } as CSSProperties) : undefined}
      >
        {children}
      </div>
    </section>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

/** Above search results that only resemble what was typed (the answer's ``similar``). */
export function SimilarNote({ on }: { on: boolean | undefined }) {
  return on ? <p className="muted" data-testid="similar-note">{t("Nothing matches exactly. Similar items:")}</p> : null;
}

/** A page whose item could not be loaded (trashed on another device, an old link, the server failing). */
export function LoadFailed({ error }: { error: unknown }) {
  return (
    <Empty>
      <p>{error instanceof ApiError ? error.message : t("Error")}</p>
      <Link className="btn" to="/">
        {t("Home")}
      </Link>
    </Empty>
  );
}

/** A volume the series lacks: a grey cover with its number; a click searches for it on the main search engine. */
/** 1.3: "you have it in omnibus v02": the owned collected edition that reprints issues a run lacks. */
export function inEditionLabel(format: string | undefined, number: string | null | undefined): string {
  const v = number ? `v${number.padStart(2, "0")}` : "";
  if (format === "omnibus") return v ? t("You have it in omnibus {v}", { v }) : t("You have it in an omnibus");
  if (format === "tpb") return v ? t("You have it in TPB {v}", { v }) : t("You have it in a TPB");
  return t("You have it in a collected edition");
}

export function MissingCard({ missing, link, url }: { missing: MissingVolume; link: SearchLink | null; url: string | null }) {
  if (missing.source === "collected") {
    return (
      <div className="card is-missing is-covered" title={inEditionLabel(missing.in_format, missing.in_number)}>
        <div className="card-cover missing-cover">
          <div className="missing-number">{missing.label}</div>
        </div>
        <div className="card-text">
          <div className="card-title">{missing.label}</div>
          <div className="card-sub">{inEditionLabel(missing.in_format, missing.in_number)}</div>
        </div>
      </div>
    );
  }
  const source =
    missing.source === "comicvine"
      ? t("ComicVine lists it")
      : missing.source === "range"
        ? t("{n} missing", { n: missing.count ?? 0 })
        : t("Missing");
  const body = (
    <>
      <div className="card-cover missing-cover">
        <div className="missing-number">{missing.label}</div>
        {missing.run_year && <div className="missing-run">({missing.run_year})</div>}
      </div>
      <div className="card-text">
        <div className="card-title">{missing.label}</div>
        <div className="card-sub">
          {source}
          {link && (
            <>
              {" · "}
              <Search size={11} /> {link.name}
            </>
          )}
        </div>
      </div>
    </>
  );
  const title = link ? t("Search for “{q}” on {site}", { q: missing.query, site: link.name }) : t("Add a search link in Admin → Look and reading");
  return url ? (
    <a className="card is-missing" href={url} target="_blank" rel="noreferrer noopener" title={title}>
      {body}
    </a>
  ) : (
    <div className="card is-missing" title={title}>
      {body}
    </div>
  );
}
