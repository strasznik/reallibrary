// EXPERIMENTAL Watch later: the library's page (the address field with the quality, the list in the chosen style).
// The video itself is pages/WatchLaterPage.tsx. Styles: watchStyles.ts (a registry: a new style = an entry there and
// a renderer in STYLE_VIEWS below). Downloads in progress show their percent; the list asks again while one runs.
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Clapperboard, LayoutGrid, List, Loader2, RotateCcw, Search, Trash2 } from "lucide-react";
import { useEffect, useState, type ComponentType, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { ApiError, serverText, watchApi, type Library, type WatchFilter, type WatchItem } from "../api";
import { useUser } from "../App";
import { t, tn } from "../i18n";
import { cx, fileDate } from "../util";
import { qualityLabel } from "../watchLater";
import { chosenStyle, duration, readStyle, shortAddress, styleKey, WATCH_STYLES, watchedShare, writeStyle, type WatchStyle } from "../watchStyles";
import { Empty } from "./Cards";
import { useRun, useToast } from "./Toast";

const PAGE = 48;
const FILTERS: [WatchFilter, string][] = [["all", "All"], ["unwatched", "Not watched"], ["watched", "Watched"]];
const BUSY_MS = 2000;
const ICONS = { list: List, grid: LayoutGrid } as const;
/** the jobs' own reason of a user's Stop (jobs.STOPPED_BY_OWNER): "Stopped" says it already */
const STOPPED_BY_YOU = "Stopped by you";

function storage(): Storage | undefined {
  try {
    return window.localStorage;
  } catch {
    return undefined;
  }
}

/** The thumbnail with the length and the watched mark on it (both styles). */
function Thumb({ item }: { item: WatchItem }) {
  const share = item.watched ? 1 : watchedShare(item.position, item.duration_s);
  return (
    <span className={cx("watch-thumb", item.watched && "is-watched")}>
      {item.thumb_url ? <img src={item.thumb_url} alt="" loading="lazy" decoding="async" /> : <Clapperboard size={28} />}
      {item.duration_s > 0 && <span className="watch-duration">{duration(item.duration_s)}</span>}
      {item.watched && <span className="watch-watched" title={t("Watched")}><CheckCircle2 size={16} /></span>}
      {share > 0.01 && <span className="watch-progress" style={{ width: `${Math.round(share * 100)}%` }} />}
    </span>
  );
}

/** A video not downloaded (yet): its state, the percent of a running download, the reason of a failure. */
function StatusLine({ item }: { item: WatchItem }) {
  if (item.status === "ready") return item.missing ? <span className="warn-text">{t("Missing")}</span> : null;
  if (item.status === "queued") return <span className="muted"><Loader2 size={12} className="spin" /> {t("Waiting to download")}</span>;
  if (item.status === "downloading") {
    const pct = item.progress?.percent ?? 0;
    return (
      <span className="watch-status">
        <Loader2 size={12} className="spin" /> {t("Downloading… {n}%", { n: pct })}
        <span className="watch-bar"><span style={{ width: `${pct}%` }} /></span>
      </span>
    );
  }
  return (
    <span className="warn-text watch-error">
      <AlertTriangle size={12} /> {item.status === "stopped" ? t("Stopped") : t("Download failed")}
      {item.error && item.error !== STOPPED_BY_YOU ? `: ${serverText(item.error)}` : ""}
    </span>
  );
}

/** Retry and remove for a download that did not finish (administrators). */
function StatusActions({ item, onChange }: { item: WatchItem; onChange: () => void }) {
  const run = useRun();
  if (item.status !== "failed" && item.status !== "stopped") return null;
  return (
    <div className="row gap-s wrap watch-status-actions">
      <button className="btn btn-small" onClick={() => void run(async () => { await watchApi.retry(item.id); onChange(); }, t("Downloading again… (progress in the jobs panel)"))}>
        <RotateCcw size={14} /> {t("Retry")}
      </button>
      <button className="btn btn-small" onClick={() => void run(async () => { await watchApi.remove(item.id); onChange(); }, t("Removed"))}>
        <Trash2 size={14} /> {t("Remove")}
      </button>
    </div>
  );
}

interface ViewProps {
  items: WatchItem[];
  admin: boolean;
  onChange: () => void;
}

/** "Study": rows, the thumbnail on the left; the title, the address and the start of the description on the right. */
function StudyView({ items, admin, onChange }: ViewProps) {
  return (
    <div className="watch-study" data-testid="watch-list">
      {items.map((v) => (
        <div key={v.id} className="watch-item">
        <Link to={`/watch-later/${v.id}`} className={cx("watch-row", v.watched && "is-watched")} data-testid="watch-row">
          <Thumb item={v} />
          <span className="watch-row-body">
            <span className="watch-row-title">{v.title}</span>
            <span className="small muted watch-row-address">
              {shortAddress(v.url, v.video_id)}{v.channel ? ` · ${v.channel}` : ""}
            </span>
            {v.short && <span className="small watch-row-short">{v.short}</span>}
            <span className="small muted watch-row-meta">
              {v.saved_at && <span>{t("Saved {date}", { date: fileDate(v.saved_at) })}</span>}
              {v.watched && <span className="ok-text">{t("Watched")}</span>}
              {v.has_summary && <span>{t("Summary")}</span>}
              <StatusLine item={v} />
            </span>
          </span>
        </Link>
        {admin && <StatusActions item={v} onChange={onChange} />}
        </div>
      ))}
    </div>
  );
}

/** "Video": a grid of thumbnails with small titles under them (two columns on a phone). */
function VideoGridView({ items, admin, onChange }: ViewProps) {
  return (
    <div className="watch-grid" data-testid="watch-list">
      {items.map((v) => (
        <div key={v.id} className="watch-item">
          <Link to={`/watch-later/${v.id}`} className={cx("watch-card", v.watched && "is-watched")} data-testid="watch-row">
            <Thumb item={v} />
            <span className="watch-card-title">{v.title}</span>
            {v.channel && <span className="small muted watch-card-channel">{v.channel}</span>}
            {v.status !== "ready" && <span className="small"><StatusLine item={v} /></span>}
          </Link>
          {admin && <StatusActions item={v} onChange={onChange} />}
        </div>
      ))}
    </div>
  );
}

/** The renderer of each style of watchStyles.WATCH_STYLES. */
export const STYLE_VIEWS: Record<string, ComponentType<ViewProps>> = { study: StudyView, video: VideoGridView };

/** The switch between the styles (remembered for this user in this browser). */
function StyleSwitch({ style, onPick }: { style: WatchStyle; onPick: (id: string) => void }) {
  return (
    <div className="segmented small" role="group" aria-label={t("List style")} data-testid="watch-style">
      {WATCH_STYLES.filter((s) => STYLE_VIEWS[s.id]).map((s) => {
        const Icon = ICONS[s.icon];
        return (
          <button key={s.id} type="button" className={cx(style.id === s.id && "active")} onClick={() => onPick(s.id)}
                  title={t(s.hint)} aria-pressed={style.id === s.id} data-style={s.id}>
            <Icon size={14} /> {t(s.label)}
          </button>
        );
      })}
    </div>
  );
}

/** The address field with the quality: an administrator saves one YouTube video (the download is a job). */
export function SaveVideo({ quality, qualities, onSaved }: { quality: number; qualities: number[]; onSaved: () => void }) {
  const toast = useToast();
  const navigate = useNavigate();
  const [url, setUrl] = useState("");
  const [height, setHeight] = useState(quality);
  const [busy, setBusy] = useState(false);
  const [duplicate, setDuplicate] = useState<{ id: number | null; message: string } | null>(null);
  useEffect(() => setHeight(quality), [quality]);
  const save = async (again = false) => {
    const address = url.trim();
    if (!address) return;
    setBusy(true);
    try {
      const res = await watchApi.save({ url: address, quality: height, again });
      setDuplicate(null);
      setUrl("");
      toast(res.note ? `${serverText(res.note)}. ${t("Downloading… (progress in the jobs panel)")}` : t("Downloading… (progress in the jobs panel)"), "success");
      onSaved();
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
    <form className="article-save watch-save" onSubmit={submit}>
      <div className="row gap-s wrap">
        <input type="url" className="grow article-save-input" value={url} data-testid="watch-url"
               onChange={(e) => { setUrl(e.target.value); setDuplicate(null); }}
               placeholder={t("Address of a YouTube video (https://www.youtube.com/watch?v=…)")}
               aria-label={t("Address of a YouTube video to download")} />
        <select value={height} onChange={(e) => setHeight(Number(e.target.value))} aria-label={t("Quality")} data-testid="watch-quality">
          {qualities.map((q) => <option key={q} value={q}>{qualityLabel(q)}</option>)}
        </select>
        <button className="btn btn-primary" disabled={busy || !url.trim()} data-testid="watch-save">
          {busy ? <Loader2 size={16} className="spin" /> : <Clapperboard size={16} />} {t("Download")}
        </button>
      </div>
      {duplicate && (
        <div className="alert small row gap-s wrap center-v">
          <span className="grow">{duplicate.message}</span>
          {duplicate.id && <button type="button" className="btn btn-small" onClick={() => navigate(`/watch-later/${duplicate.id}`)}>{t("Open it")}</button>}
          <button type="button" className="btn btn-small" disabled={busy} onClick={() => void save(true)}>{t("Download again")}</button>
        </div>
      )}
    </form>
  );
}

/** A Watch later library's page: save by address (administrators), search, filter, the style, the list. */
export function WatchLaterLibrary({ library }: { library: Library }) {
  const qc = useQueryClient();
  const user = useUser();
  const [draft, setDraft] = useState("");
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<WatchFilter>("all");
  const key = styleKey(user.id);
  const [picked, setPicked] = useState<string | null>(() => readStyle(storage(), key));
  useEffect(() => {
    const id = window.setTimeout(() => setQ(draft.trim()), 300);
    return () => window.clearTimeout(id);
  }, [draft]);
  const query = useInfiniteQuery({
    queryKey: ["watch-later", q, filter],
    queryFn: ({ pageParam }) => watchApi.list({ q, filter, offset: pageParam, limit: PAGE }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0);
      return loaded < last.total && last.items.length ? loaded : undefined;
    },
    // a download waiting or running: the list follows it
    refetchInterval: (qr) => (qr.state.data?.pages.some((p) => p.items.some((i) => i.status === "queued" || i.status === "downloading")) ? BUSY_MS : false),
  });
  const { isLoading, error, refetch, isFetchingNextPage, hasNextPage, fetchNextPage } = query;
  const first = query.data?.pages[0];
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];
  const total = first?.total ?? library.comic_count ?? 0;
  const style = chosenStyle(picked, first?.style);
  const View = STYLE_VIEWS[style.id] ?? StudyView;
  const changed = () => {
    void qc.invalidateQueries({ queryKey: ["watch-later"] });
    void qc.invalidateQueries({ queryKey: ["libraries"] });
  };
  const pick = (id: string) => {
    writeStyle(storage(), key, id, first?.style);
    setPicked(readStyle(storage(), key) ?? (id === first?.style ? null : id));
  };
  return (
    <div className="page watch-library">
      <div className="page-head">
        <div>
          <h1>{library.name} <span className="watch-experimental">{t("Experimental")}</span></h1>
          <div className="muted">{tn(total, "{n} video", "{n} videos")}</div>
        </div>
      </div>
      {first?.can_save ? (
        <SaveVideo quality={first.quality} qualities={first.qualities} onSaved={changed} />
      ) : first && user.is_admin && !first.download ? (
        <p className="small muted">{t("Downloading videos is switched off (Admin → Libraries → Articles and YouTube)")}</p>
      ) : null}
      <div className="toolbar wrap">
        <label className="search grow">
          <Search size={16} />
          <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder={t("Search title, channel or description")}
                 aria-label={t("Search title, channel or description")} data-testid="watch-search" />
        </label>
        <div className="segmented small" role="group" aria-label={t("Show")}>
          {FILTERS.map(([k, label]) => (
            <button key={k} type="button" className={cx(filter === k && "active")} onClick={() => setFilter(k)}>
              {t(label)}
            </button>
          ))}
        </div>
        <StyleSwitch style={style} onPick={pick} />
      </div>
      {isLoading ? (
        <div className="page-loading" />
      ) : error && !query.data ? (
        <Empty>
          <p>{t("The videos could not be loaded.")}</p>
          <button className="btn" onClick={() => void refetch()}>{t("Try again")}</button>
        </Empty>
      ) : !items.length ? (
        <Empty>
          {q || filter !== "all" ? (
            t("Nothing found in your library.")
          ) : (
            <div className="prose article-empty">
              <p><b>{t("No videos yet.")}</b> {t("Two ways to save one (administrators):")}</p>
              <ul>
                <li>{t("paste the address of a YouTube video into the field above;")}</li>
                <li>
                  {t("add the “Save to RealLibrary” button to your browser's bookmarks bar")} (<Link to="/account#save-button">{t("My account")}</Link>)
                  {" "}{t("and press it on the YouTube video you are watching.")}
                </li>
              </ul>
            </div>
          )}
        </Empty>
      ) : (
        <>
          <View items={items} admin={user.is_admin} onChange={changed} />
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
