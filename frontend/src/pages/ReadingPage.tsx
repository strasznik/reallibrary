// 0.56: "My reading": the yearly goal, reading stats from data the app really has, and the user's shelves.
import { useQuery } from "@tanstack/react-query";
import { Flame, Pencil, Search, Target, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { api, type Library } from "../api";
import { Cover } from "../components/Cards";
import { LoadError } from "../components/LoadError";
import { Confirm } from "../components/Modal";
import { SavedViewsList } from "../components/SavedViews";
import { useShelfRefresh, useShelves } from "../components/Shelves";
import { useRun } from "../components/Toast";
import { getLang, t } from "../i18n";
import { barHeights, goalProgress, SHELF_STATUSES, STATUS_LABELS, shelfPlaces, type OwnShelf, type ReadingStats } from "../reading";
import { comicTitle, cx } from "../util";

const KINDS: [string, string][] = [
  ["book", "Books"],
  ["comic", "Comics"],
  ["manga", "Manga"],
  ["all", "Everything"],
];

function monthNames(): string[] {
  const fmt = new Intl.DateTimeFormat(getLang() === "pl" ? "pl-PL" : "en-GB", { month: "short" });
  return Array.from({ length: 12 }, (_, m) => fmt.format(new Date(Date.UTC(2027, m, 15))));
}

function localDate(iso: string): string {
  return new Date(`${iso}T12:00:00`).toLocaleDateString(getLang() === "pl" ? "pl-PL" : "en-GB");
}

/** One series of bars (months or hours): a single hue, no legend (the title names it), the value on hover/focus
 *  and in a table under "Show as a table". */
function Bars({ title, labels, values, unit, every = 1 }: { title: string; labels: string[]; values: number[]; unit: (n: number) => string; every?: number }) {
  const [hover, setHover] = useState<number | null>(null);
  const heights = barHeights(values);
  const shown = hover ?? (values.some((v) => v > 0) ? values.indexOf(Math.max(...values)) : null);
  return (
    <figure className="bars-figure">
      <figcaption className="row gap-s">
        <span className="strong">{title}</span>
        <span className="muted small grow bars-readout" aria-live="polite">
          {shown !== null ? `${labels[shown]}: ${unit(values[shown])}` : ""}
        </span>
      </figcaption>
      <div className="bars" role="img" aria-label={title}>
        {values.map((v, i) => (
          <button
            type="button"
            key={i}
            className={cx("bar-slot", hover === i && "hover")}
            onMouseEnter={() => setHover(i)}
            onMouseLeave={() => setHover(null)}
            onFocus={() => setHover(i)}
            onBlur={() => setHover(null)}
            aria-label={`${labels[i]}: ${unit(v)}`}
          >
            <span className="bar" style={{ height: `${heights[i]}%` }} />
            {i % every === 0 && <span className="bar-label">{labels[i]}</span>}
          </button>
        ))}
      </div>
      <details className="small">
        <summary className="muted">{t("Show as a table")}</summary>
        <table className="table compact">
          <tbody>
            {values.map((v, i) => (
              <tr key={i}>
                <td>{labels[i]}</td>
                <td className="num">{unit(v)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}

function Tile({ value, label, hint }: { value: string | number; label: string; hint?: string }) {
  return (
    <div className="stat-tile" title={hint}>
      <div className="stat-value">{value}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
}

function GoalCard({ stats }: { stats: ReadingStats }) {
  const run = useRun();
  const refresh = useShelfRefresh();
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(String(stats.goal ?? 24));
  const g = goalProgress(stats.finished, stats.goal, stats.year, stats.today);
  const save = async (books: number) => {
    if (await run(() => api.put("/reading/goal", { year: stats.year, books }))) {
      setEditing(false);
      await refresh();
    }
  };
  return (
    <section className="panel goal-card">
      <div className="row gap-s">
        <Target size={18} />
        <h2 className="grow panel-h">{t("Goal for {year}", { year: stats.year })}</h2>
        {!editing && (
          <button className="btn btn-small" onClick={() => setEditing(true)}>
            <Pencil size={14} /> {stats.goal ? t("Change") : t("Set a goal")}
          </button>
        )}
      </div>
      {editing ? (
        <form
          className="row gap-s wrap"
          onSubmit={(e) => {
            e.preventDefault();
            void save(Math.max(0, Math.min(10000, Number(value) || 0)));
          }}
        >
          <input type="number" min={0} max={10000} value={value} onChange={(e) => setValue(e.target.value)} aria-label={t("Books in the year")} className="goal-input" />
          <span>{t("books in {year}", { year: stats.year })}</span>
          <button className="btn btn-small btn-primary" type="submit">
            {t("Save")}
          </button>
          {stats.goal && (
            <button className="btn btn-small btn-ghost" type="button" onClick={() => save(0)}>
              {t("No goal")}
            </button>
          )}
          <button className="btn btn-small btn-ghost" type="button" onClick={() => setEditing(false)}>
            {t("Cancel")}
          </button>
        </form>
      ) : g ? (
        <>
          <div className="goal-numbers">
            <span className="goal-big">{stats.finished}</span> / {stats.goal} {t("books")}
          </div>
          <div className="goal-bar" role="progressbar" aria-valuemin={0} aria-valuemax={stats.goal ?? 0} aria-valuenow={stats.finished}>
            <span style={{ width: `${Math.round(g.fraction * 100)}%` }} />
          </div>
          <div className="muted small">
            {g.done
              ? t("Goal reached!")
              : g.ahead >= 0
                ? t("On track: {n} ahead of the pace, {left} to go", { n: g.ahead, left: g.left })
                : t("{n} behind the pace, {left} to go", { n: -g.ahead, left: g.left })}
          </div>
        </>
      ) : (
        <p className="muted small">{t("No goal for this year. Books finished: {n}.", { n: stats.finished })}</p>
      )}
    </section>
  );
}

/** A shelf's name leads to its books; books of several libraries are lists of their own. */
function ShelfName({ shelf, name, inLibraries, libraries }: { shelf: string; name: string; inLibraries?: Record<string, number>; libraries: Library[] }) {
  const places = shelfPlaces(inLibraries, libraries);
  const home = places[0] ?? libraries[0];
  const link = (id: number) => `/library/${id}?view=comics&shelf=${shelf}`;
  return (
    <span className="grow">
      <Link to={home ? link(home.id) : "#"}>{name}</Link>
      {places.length > 1 && (
        <span className="small shelf-places">
          {places.map((p) => (
            <Link key={p.id} to={link(p.id)}>
              {p.name} ({p.count})
            </Link>
          ))}
        </span>
      )}
    </span>
  );
}

function ShelvesCard({ libraries }: { libraries: Library[] }) {
  const run = useRun();
  const refresh = useShelfRefresh();
  const { data } = useShelves();
  const [renaming, setRenaming] = useState<OwnShelf | null>(null);
  const [name, setName] = useState("");
  const [deleting, setDeleting] = useState<OwnShelf | null>(null);
  return (
    <section className="panel">
      <h2 className="panel-h">{t("Shelves")}</h2>
      <ul className="shelf-list">
        {SHELF_STATUSES.map((s) => {
          const books = data?.statuses.find((x) => x.key === s);
          return (
            <li key={s}>
              <ShelfName shelf={s} name={t(STATUS_LABELS[s])} inLibraries={books?.libraries} libraries={libraries} />
              <span className="muted small">{books?.count ?? 0}</span>
            </li>
          );
        })}
        {(data?.shelves ?? []).map((sh) => (
          <li key={sh.id}>
            {renaming?.id === sh.id ? (
              <form
                className="row gap-s grow"
                onSubmit={async (e) => {
                  e.preventDefault();
                  if (await run(() => api.patch(`/shelves/${sh.id}`, { name }))) {
                    setRenaming(null);
                    await refresh();
                  }
                }}
              >
                <input value={name} maxLength={100} onChange={(e) => setName(e.target.value)} aria-label={t("Shelf name")} autoFocus />
                <button className="btn btn-small" type="submit">
                  {t("Save")}
                </button>
                <button className="btn btn-small btn-ghost" type="button" onClick={() => setRenaming(null)}>
                  {t("Cancel")}
                </button>
              </form>
            ) : (
              <>
                <ShelfName shelf={String(sh.id)} name={sh.name} inLibraries={sh.libraries} libraries={libraries} />
                <span className="muted small">{sh.count}</span>
                <button className="icon-btn small" aria-label={t("Rename")} title={t("Rename")} onClick={() => { setRenaming(sh); setName(sh.name); }}>
                  <Pencil size={14} />
                </button>
                <button className="icon-btn small" aria-label={t("Delete")} title={t("Delete")} onClick={() => setDeleting(sh)}>
                  <Trash2 size={14} />
                </button>
              </>
            )}
          </li>
        ))}
      </ul>
      <p className="muted small">{t("Put books on shelves on a book's page, or select several in the list (All files → Select).")}</p>
      {deleting && (
        <Confirm
          title={t("Delete the shelf “{name}”?", { name: deleting.name })}
          text={t("Only the shelf goes; the books stay in the library.")}
          confirmLabel="Delete"
          danger
          onConfirm={async () => {
            await api.del(`/shelves/${deleting.id}`);
            await refresh();
          }}
          onClose={() => setDeleting(null)}
        />
      )}
    </section>
  );
}

export default function ReadingPage() {
  const [params, setParams] = useSearchParams();
  const thisYear = new Date().getFullYear();
  const year = Number(params.get("year")) || thisYear;
  const kind = params.get("kind") || "book";
  const { data: stats, error, refetch, isFetching } = useQuery({
    queryKey: ["reading-stats", year, kind],
    queryFn: () => api.get<ReadingStats>(`/reading/stats?year=${year}&kind=${kind}`),
  });
  const { data: libraries } = useQuery({ queryKey: ["libraries"], queryFn: () => api.get<Library[]>("/libraries") });
  const bookLibraries = libraries?.filter((l) => l.kind === "book" && !l.is_dump) ?? [];
  const set = (k: string, v: string) => {
    const next = new URLSearchParams(params);
    next.set(k, v);
    setParams(next, { replace: true });
  };
  const months = monthNames();
  const hours = Array.from({ length: 24 }, (_, h) => String(h));
  const pagesTotal = stats ? stats.pages + stats.estimated_pages : 0;

  return (
    <div className="page reading-page">
      <div className="page-head">
        <div>
          <h1>{t("My reading")}</h1>
          <div className="muted">{t("Your goal, what you read and your shelves. Only you see them.")}</div>
        </div>
        <Link className="btn" to="/search-books">
          <Search size={16} /> {t("Search inside books")}
        </Link>
      </div>
      <div className="toolbar">
        <select value={year} onChange={(e) => set("year", e.target.value)} aria-label={t("Year")}>
          {Array.from({ length: 6 }, (_, i) => thisYear + 1 - i).map((y) => (
            <option key={y} value={y}>
              {y}
            </option>
          ))}
        </select>
        <div className="segmented">
          {KINDS.map(([k, label]) => (
            <button key={k} className={cx(kind === k && "active")} onClick={() => set("kind", k)}>
              {t(label)}
            </button>
          ))}
        </div>
      </div>
      {error && !stats ? (
        <LoadError error={error} onRetry={refetch} busy={isFetching} />
      ) : !stats ? (
        <div className="page-loading" />
      ) : (
        <div className="reading-grid">
          {kind === "book" && <GoalCard key={`${stats.year}-${stats.goal}`} stats={stats} />}
          <section className="panel">
            <div className="stat-tiles">
              <Tile value={stats.finished} label={kind === "book" ? t("books finished") : t("finished")} />
              <Tile
                value={pagesTotal}
                label={t("pages read")}
                hint={stats.estimated_pages ? t("{n} of them estimated from the length of e-books (1800 characters a page)", { n: stats.estimated_pages }) : undefined}
              />
              <Tile value={stats.days_read} label={t("days with reading")} />
              <Tile value={stats.streak} label={t("days in a row now")} />
              <Tile value={stats.longest_streak} label={t("longest run of days")} />
            </div>
            {stats.streak > 1 && (
              <p className="small streak-line">
                <Flame size={14} /> {t("{n} days in a row: keep it going today", { n: stats.streak })}
              </p>
            )}
            <p className="muted small">
              {stats.log_since
                ? t("Pages, days and hours are counted from {date}, when the app started keeping them. Finished books count from your whole reading history.", { date: localDate(stats.log_since) })
                : t("Pages, days and hours are counted from the first reading after this update. Finished books count from your whole reading history.")}
              {stats.estimated_pages > 0 && " " + t("E-book pages are estimates (1800 characters a page).")}
              {stats.ebook_share > 0 && " " + t("Plus about {n} e-books' worth whose length is not known yet.", { n: stats.ebook_share })}
            </p>
          </section>
          <section className="panel">
            <Bars title={t("Finished per month")} labels={months} values={stats.per_month} unit={(n) => t("{n} finished", { n })} />
          </section>
          <section className="panel">
            <Bars title={t("Pages per month")} labels={months} values={stats.pages_per_month} unit={(n) => t("{n} pages", { n })} />
          </section>
          {stats.hours.length > 0 && (
            <section className="panel">
              <Bars title={t("When you read (hour of the day)")} labels={hours} values={stats.hours} unit={(n) => t("{n} days", { n })} every={3} />
              <p className="muted small">{t("Days on which reading progress was saved in that hour.")}</p>
            </section>
          )}
          <ShelvesCard libraries={bookLibraries} />
          <section className="panel" data-testid="saved-views-panel">
            <h2 className="panel-h">{t("Saved views")}</h2>
            <SavedViewsList />
            <p className="muted small">{t("A saved view keeps a library page's layout and filters, e.g. one series in TPBs only. Save one with “Save this view” on a library page.")}</p>
          </section>
          {stats.finished > 0 && (
            <section className="panel reading-finished">
              <h2 className="panel-h">{t("Finished in {year}", { year: stats.year })}</h2>
              <div className="finished-covers">
                {stats.finished_books.map((b) => (
                  <Link key={b.id} to={`/comic/${b.id}`} title={`${comicTitle(b)} · ${localDate(b.finished_on)}`}>
                    <Cover src={b.cover_url} alt={comicTitle(b)} className="finished-cover" />
                  </Link>
                ))}
              </div>
              {stats.finished > stats.finished_books.length && (
                <p className="muted small">{t("No longer in the library: {n}", { n: stats.finished - stats.finished_books.length })}</p>
              )}
            </section>
          )}
        </div>
      )}
    </div>
  );
}
