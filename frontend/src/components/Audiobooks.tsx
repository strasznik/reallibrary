import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpen, Check, CircleCheck, Headphones, Link2, Search, Sparkles, Trash2, X } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router";
import {
  api,
  type AudiobookSummary,
  type BookAudiobooks,
  type DumpAudiobook,
  type Library,
  type LinkedBook,
} from "../api";
import * as audio from "../audioOffline";
import { canMerge, stillListed, toggleId } from "../audiobookMerge";
import { parseVolume, seriesChanges, volumeText } from "../audiobookSeries";
import { t, tn } from "../i18n";
import { useCapability } from "./useCapability";
import { bytes, cx, hms } from "../util";
import { useAiProvider } from "./AiProviderChooser";
import { MergeAudiobooksDialog, MergeRowNote } from "./AudiobookMerge";
import { Cover, Empty, Grid } from "./Cards";
import Modal from "./Modal";
import { useRun, useToast } from "./Toast";
import WrapInput from "./WrapInput";

/** One audiobook in a grid or on a shelf: cover, title, author, length, how far the user listened. */
/** "Series, vol. 2" (or the series alone), "" when the audiobook is in no series. */
export function seriesLabel(book: { series: string | null; series_index: number | null }): string {
  if (!book.series) return "";
  const n = volumeText(book.series_index);
  return n ? t("{series}, vol. {n}", { series: book.series, n }) : book.series;
}

export function AudiobookCard({ book, to }: { book: AudiobookSummary; to?: string }) {
  const share = book.progress?.share ?? 0;
  const done = !!book.progress?.completed;
  const sub = [seriesLabel(book), book.author, hms(book.duration_s)].filter(Boolean).join(" · ");
  return (
    <Link to={to ?? `/audiobook/${book.id}`} className={cx("card", done && "is-read")} data-testid="audiobook-card">
      <div className="card-cover">
        <Cover src={book.cover_url} alt={book.title} className="cover-whole" />
        <div className="card-badges">
          <span className="fmt fmt-audiobook" title={t("Audiobook")}>
            <Headphones size={11} />
          </span>
        </div>
        {done && (
          <span className="read-check" title={t("Listened")}>
            <CircleCheck size={20} />
          </span>
        )}
        {share > 0 && share < 1 && !done && (
          <div className="progress-line">
            <div style={{ width: `${share * 100}%` }} />
          </div>
        )}
      </div>
      <div className="card-text">
        <div className="card-title" title={book.title}>
          {book.title}
        </div>
        <div className="card-sub" title={sub}>
          {sub || " "}
        </div>
      </div>
    </Link>
  );
}

const SORTS = [
  ["title", "Title"],
  ["author", "Author"],
  ["added_desc", "Recently added"],
  ["recent", "Recently listened"],
] as const;

/** An audiobook library's page: search, sort, the grid, and (admins) links to books waiting for a decision. */
export function AudiobookLibrary({ library, isAdmin }: { library: Library; isAdmin: boolean }) {
  const [q, setQ] = useState("");
  const [draft, setDraft] = useState("");
  const [sort, setSort] = useState<string>("title");
  useEffect(() => {
    const id = window.setTimeout(() => setQ(draft.trim()), 300);
    return () => window.clearTimeout(id);
  }, [draft]);
  // a failed request says so (with a retry), never "no audiobooks yet"; the list comes in
  // pages ("Show more"), so a library of more than 500 audiobooks shows them all
  const query = useInfiniteQuery({
    queryKey: ["audiobooks", library.id, q, sort],
    queryFn: ({ pageParam }) => api.get<{ total: number; items: AudiobookSummary[] }>(
      `/audiobooks?library_id=${library.id}&q=${encodeURIComponent(q)}&sort=${sort}&offset=${pageParam}&limit=${PAGE}`),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0);
      return loaded < last.total && last.items.length ? loaded : undefined;
    },
  });
  const { isLoading, error, refetch, isFetchingNextPage, hasNextPage, fetchNextPage } = query;
  const data = query.data
    ? { total: query.data.pages[0]?.total ?? 0, items: query.data.pages.flatMap((p) => p.items) }
    : undefined;
  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>{library.name}</h1>
          <div className="muted">{tn(data?.total ?? library.audiobook_count ?? 0, "{n} audiobook", "{n} audiobooks")}</div>
        </div>
      </div>
      {isAdmin && <LinkSuggestions />}
      <div className="toolbar wrap">
        <label className="search grow">
          <Search size={16} />
          <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder={t("Search title, author, narrator or series")}
                 aria-label={t("Search title, author, narrator or series")} />
        </label>
        <select value={sort} onChange={(e) => setSort(e.target.value)} aria-label={t("Sort")}>
          {SORTS.map(([k, label]) => (
            <option key={k} value={k}>
              {t(label)}
            </option>
          ))}
        </select>
      </div>
      {isLoading ? (
        <div className="page-loading" />
      ) : error && !data ? (
        <Empty>
          <p>{t("The audiobooks could not be loaded.")}</p>
          <button className="btn" onClick={() => void refetch()} data-testid="audiobooks-retry">
            {t("Try again")}
          </button>
        </Empty>
      ) : !data?.items.length ? (
        <Empty>
          {q
            ? t("Nothing found in your library.")
            : t("No audiobooks yet. Put a folder of tracks (or an M4B file) into Dump/Audiobooks, or into this library's folder as Author/Title.")}
        </Empty>
      ) : (
        <>
          <Grid>
            {data.items.map((b) => (
              <AudiobookCard key={b.id} book={b} />
            ))}
          </Grid>
          {hasNextPage && (
            <div className="row center gap-s audio-more">
              <button className="btn" disabled={isFetchingNextPage} data-testid="audiobooks-more"
                      onClick={() => void fetchNextPage()}>
                {t("Show more ({n} of {total})", { n: data.items.length, total: data.total })}
              </button>
            </div>
          )}
          {error && <div className="alert alert-error small">{t("The audiobooks could not be loaded.")}</div>}
        </>
      )}
    </div>
  );
}

const PAGE = 120;

interface Suggestion {
  book_id: number;
  audiobook_id: number;
  source: "name" | "ai";
  confidence: number | null;
  note: string | null;
  book: LinkedBook;
  audiobook: AudiobookSummary;
}

export function sourceLabel(source: string): string {
  return source === "ai" ? t("suggested by the AI") : source === "name" ? t("same title and author") : t("linked by hand");
}

/** Book <-> audiobook pairs waiting for the user, all at once (audiobook library page). */
function LinkSuggestions() {
  const qc = useQueryClient();
  const run = useRun();
  const [open, setOpen] = useState(false);
  const { data } = useQuery({ queryKey: ["audiobook-suggestions"], queryFn: () => api.get<Suggestion[]>("/audiobook-links/suggestions") });
  if (!data?.length) return null;
  const decide = async (s: Suggestion, yes: boolean) => {
    const ok = await run(() => api.post(yes ? "/audiobook-links" : "/audiobook-links/reject",
                                        { book_id: s.book_id, audiobook_id: s.audiobook_id, ...(yes ? { source: s.source } : {}) }),
                         yes ? t("Linked") : undefined);
    if (ok) {
      qc.invalidateQueries({ queryKey: ["audiobook-suggestions"] });
      qc.invalidateQueries({ queryKey: ["audiobook"] });
    }
  };
  return (
    <div className="alert alert-info audio-suggest-box">
      <div className="row gap-s wrap center-v">
        <Link2 size={16} />
        <span className="grow">{tn(data.length, "{n} book may have its audiobook here", "{n} books may have their audiobook here")}</span>
        <button className="btn btn-small" onClick={() => setOpen(!open)}>
          {open ? t("Hide") : t("Review")}
        </button>
      </div>
      {open && (
        <ul className="audio-suggest-list">
          {data.map((s) => (
            <li key={`${s.book_id}-${s.audiobook_id}`} className="row gap-s wrap center-v">
              <span className="grow">
                <Link to={`/comic/${s.book.id}`}>{s.book.title}</Link>
                {s.book.author ? ` (${s.book.author})` : ""} ↔ <Link to={`/audiobook/${s.audiobook.id}`}>{s.audiobook.title}</Link>
                <span className="muted small"> · {sourceLabel(s.source)}</span>
              </span>
              <button className="btn btn-small btn-primary" onClick={() => decide(s, true)}>
                <Check size={14} /> {t("Link")}
              </button>
              <button className="btn btn-small" onClick={() => decide(s, false)}>
                <X size={14} /> {t("Not these")}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** "Listen to the audiobook" on a book's page (Books library): linked audiobooks, suggestions, the hand picker. */
export function BookAudiobookLinks({ comicId, isAdmin }: { comicId: number; isAdmin: boolean }) {
  const aiCap = useCapability("ai");
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const pickAi = useAiProvider();
  const [picking, setPicking] = useState(false);
  const { data } = useQuery({ queryKey: ["book-audiobooks", comicId], queryFn: () => api.get<BookAudiobooks>(`/comics/${comicId}/audiobooks`) });
  if (!data || (!data.linked.length && !isAdmin)) return null;
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["book-audiobooks", comicId] });
    qc.invalidateQueries({ queryKey: ["audiobook"] });
    qc.invalidateQueries({ queryKey: ["audiobook-suggestions"] });
  };
  const set = async (audiobookId: number, yes: boolean, source?: string) => {
    if (await run(() => api.post(yes ? "/audiobook-links" : "/audiobook-links/reject",
                                 { book_id: comicId, audiobook_id: audiobookId, ...(source ? { source } : {}) }))) refresh();
  };
  const askAi = async () => {
    const provider = await pickAi();
    if (!provider) return;
    if (await run(() => api.post(`/comics/${comicId}/audiobook-link-ai?provider=${encodeURIComponent(provider)}`))) {
      toast(t("Asked the AI; its suggestion appears here when it answers"), "success");
    }
  };
  return (
    <section className="audio-links" data-testid="book-audiobooks">
      {data.linked.map((a) => (
        <div key={a.id} className="row gap-s wrap center-v">
          <Link to={`/audiobook/${a.id}`} className="btn btn-primary">
            <Headphones size={16} /> {t("Listen to the audiobook")}
          </Link>
          <span className="muted small">
            {a.title} · {hms(a.duration_s)}
            {a.narrator ? ` · ${t("read by {name}", { name: a.narrator })}` : ""}
          </span>
          {isAdmin && (
            <button className="btn btn-ghost btn-small" onClick={() => set(a.id, false)} title={t("Unlink")}>
              <X size={14} /> {t("Unlink")}
            </button>
          )}
        </div>
      ))}
      {isAdmin && data.suggested.map((s) => (
        <div key={s.audiobook_id} className="row gap-s wrap center-v audio-suggestion">
          <Headphones size={14} />
          <span className="grow small">
            {t("Audiobook?")} <Link to={`/audiobook/${s.audiobook_id}`}>{s.audiobook.title}</Link>
            {s.audiobook.author ? ` (${s.audiobook.author})` : ""} <span className="muted">· {sourceLabel(s.source)}{s.note ? ` — ${s.note}` : ""}</span>
          </span>
          <button className="btn btn-small btn-primary" onClick={() => set(s.audiobook_id, true, s.source)}>
            <Check size={14} /> {t("Link")}
          </button>
          <button className="btn btn-small" onClick={() => set(s.audiobook_id, false)}>
            <X size={14} /> {t("Not this one")}
          </button>
        </div>
      ))}
      {isAdmin && (
        <div className="row gap-s wrap">
          <button className="btn btn-small" onClick={() => setPicking(true)}>
            <Link2 size={14} /> {t("Link an audiobook")}
          </button>
          {aiCap.show && (<button className="btn btn-small" onClick={askAi} disabled={aiCap.disabled} title={aiCap.hint || undefined}>
            <Sparkles size={14} /> {t("Find the audiobook with AI")}
          </button>)}
        </div>
      )}
      {picking && (
        <PickDialog<AudiobookSummary>
          title={t("Link an audiobook")}
          url={(q) => `/comics/${comicId}/audiobook-candidates?q=${encodeURIComponent(q)}`}
          queryKey={["audiobook-candidates", comicId]}
          label={(a) => `${a.title}${a.author ? ` — ${a.author}` : ""} · ${hms(a.duration_s)}`}
          onPick={async (a) => {
            await set(a.id, true);
            setPicking(false);
          }}
          onClose={() => setPicking(false)}
        />
      )}
    </section>
  );
}

/** A search-as-you-type picker of books or audiobooks (the hand link on both pages). */
export function PickDialog<T extends { id: number }>({ title, url, queryKey, label, onPick, onClose }: {
  title: string;
  url: (q: string) => string;
  queryKey: unknown[];
  label: (item: T) => string;
  onPick: (item: T) => void;
  onClose: () => void;
}) {
  const [draft, setDraft] = useState("");
  const [q, setQ] = useState("");
  useEffect(() => {
    const id = window.setTimeout(() => setQ(draft.trim()), 300);
    return () => window.clearTimeout(id);
  }, [draft]);
  const { data, isLoading, error } = useQuery({ queryKey: [...queryKey, q], queryFn: () => api.get<T[]>(url(q)) });
  return (
    <Modal title={title} onClose={onClose}>
      <label className="search">
        <Search size={16} />
        <input autoFocus value={draft} onChange={(e) => setDraft(e.target.value)} placeholder={t("Search")} aria-label={t("Search")} />
      </label>
      {isLoading ? (
        <div className="page-loading" />
      ) : error ? (
        <div className="alert alert-error small">{t("The list could not be loaded.")}</div>
      ) : !data?.length ? (
        <div className="muted small">{t("Nothing found")}</div>
      ) : (
        <ul className="pick-list">
          {data.map((item) => (
            <li key={item.id}>
              <button className="btn btn-ghost btn-block pick-item" onClick={() => onPick(item)}>
                {label(item)}
              </button>
            </li>
          ))}
        </ul>
      )}
    </Modal>
  );
}

/** Dump/Audiobooks: what waits, where "Accept" puts it (Author/Title), author and title editable. */
export function DumpAudiobooks() {
  const qc = useQueryClient();
  const run = useRun();
  const { data } = useQuery({
    queryKey: ["dump-audiobooks"],
    queryFn: () => api.get<{ items: DumpAudiobook[]; library: { id: number; name: string } | null; folder: string }>("/dump/audiobooks"),
    refetchInterval: 30_000,
  });
  // tick several and merge them into one audiobook (components/AudiobookMerge.tsx)
  const [ticked, setTicked] = useState<number[]>([]);
  const [merging, setMerging] = useState<number[] | null>(null);
  const items = data?.items;
  useEffect(() => {
    if (items) setTicked((x) => stillListed(x, items));
  }, [items]);
  if (!data?.items.length) return null;
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["dump-audiobooks"] });
    qc.invalidateQueries({ queryKey: ["libraries"] });
    qc.invalidateQueries({ queryKey: ["audiobooks"] });
  };
  return (
    <section className="dump-audiobooks" data-testid="dump-audiobooks">
      <h2 className="row gap-s center-v">
        <Headphones size={20} /> {t("Audiobooks")} <span className="muted">{data.items.length}</span>
      </h2>
      {!data.library && <div className="alert alert-error small">{t("There is no audiobook library switched on: accepting is not possible.")}</div>}
      {ticked.length > 0 && (
        <div className="dump-audiobook-bar row gap-s wrap center-v" data-testid="audiobook-merge-bar">
          <span className="small">{tn(ticked.length, "{n} audiobook ticked", "{n} audiobooks ticked")}</span>
          <button className="btn btn-small btn-primary" disabled={!canMerge(ticked)} onClick={() => setMerging(ticked)}>
            {t("Merge into one audiobook")}
          </button>
          <button className="btn btn-small btn-ghost" onClick={() => setTicked([])}>
            {t("Clear")}
          </button>
        </div>
      )}
      {data.items.map((a) => (
        <DumpAudiobookRow key={a.id} item={a} canAccept={!!data.library} onDone={refresh} run={run}
                          ticked={ticked.includes(a.id)} onTick={() => setTicked((x) => toggleId(x, a.id))}
                          onMerge={setMerging} />
      ))}
      {merging && (
        <MergeAudiobooksDialog ids={merging} onClose={() => setMerging(null)} onDone={() => {
          setMerging(null);
          setTicked([]);
          refresh();
        }} />
      )}
    </section>
  );
}

function DumpAudiobookRow({ item, canAccept, onDone, run, ticked, onTick, onMerge }: {
  item: DumpAudiobook;
  canAccept: boolean;
  onDone: () => void;
  run: ReturnType<typeof useRun>;
  ticked: boolean;
  onTick: () => void;
  onMerge: (ids: number[]) => void;
}) {
  const [author, setAuthor] = useState(item.author ?? "");
  const [title, setTitle] = useState(item.title);
  const [series, setSeries] = useState(item.series ?? "");
  const [volume, setVolume] = useState(volumeText(item.series_index) ?? "");
  useEffect(() => {
    setAuthor(item.author ?? "");
    setTitle(item.title);
    setSeries(item.series ?? "");
    setVolume(volumeText(item.series_index) ?? "");
  }, [item.author, item.title, item.series, item.series_index]);
  const seriesEdit = seriesChanges(item, series, volume);
  const badVolume = parseVolume(volume) === undefined;
  const dirty = author !== (item.author ?? "") || title !== item.title || !!seriesEdit;
  // the series and volume go with the names (an edit locks them against the folder proposal)
  const saveEdits = () => run(() => api.patch(`/audiobooks/${item.id}`, { author, title, ...(seriesEdit ?? {}) }));
  const accept = async () => {
    if (dirty && !(await saveEdits())) return;
    if (await run(() => api.post(`/dump/audiobooks/${item.id}/accept`), t("Moved into the library: {name}", { name: title }))) onDone();
  };
  const trash = async () => {
    if (await run(() => api.post(`/audiobooks/${item.id}/trash`), t("Moved to the trash"))) onDone();
  };
  return (
    <div className={cx("dump-audiobook card-row", ticked && "is-ticked")}>
      <input type="checkbox" className="dump-audiobook-tick" checked={ticked} onChange={onTick}
             aria-label={t("Tick to merge: {name}", { name: item.title })} title={t("Tick to merge")} data-testid="audiobook-tick" />
      <Link to={`/audiobook/${item.id}`} className="dump-audiobook-cover" title={t("Open and listen")}>
        <Cover src={item.cover_url} alt={item.title} className="cover-whole" />
      </Link>
      <div className="grow dump-audiobook-body">
        <div className="small muted break" title={item.rel_path}>{item.rel_path}</div>
        <div className="dump-audiobook-fields">
          <label>
            <span className="small">{t("Author")}</span>
            <WrapInput value={author} onChange={(e) => setAuthor(e.target.value)} onBlur={() => dirty && void saveEdits().then(onDone)} />
          </label>
          <label>
            <span className="small">{t("Title")}</span>
            <WrapInput value={title} onChange={(e) => setTitle(e.target.value)} onBlur={() => dirty && title.trim() && void saveEdits().then(onDone)} />
          </label>
          <label>
            <span className="small">{t("Series name")}</span>
            <WrapInput value={series} onChange={(e) => setSeries(e.target.value)} data-testid="audiobook-series"
                       onBlur={() => dirty && title.trim() && void saveEdits().then(onDone)} />
          </label>
          <label>
            <span className="small">{t("Volume")}</span>
            <input value={volume} onChange={(e) => setVolume(e.target.value)} inputMode="decimal" data-testid="audiobook-volume"
                   aria-invalid={badVolume || undefined} title={badVolume ? t("A number, e.g. 2 or 2.5") : undefined}
                   onBlur={() => dirty && title.trim() && !badVolume && void saveEdits().then(onDone)} />
          </label>
        </div>
        <div className="small muted">
          {hms(item.duration_s)} · {tn(item.track_count, "{n} track", "{n} tracks")} · {bytes(item.total_size)}
          {item.narrator ? ` · ${t("read by {name}", { name: item.narrator })}` : ""}
        </div>
        {item.destination && <div className="small muted break" title={item.destination}>→ {item.destination}</div>}
        {item.error && <div className="small warn-text">{t(item.error)}</div>}
        <MergeRowNote item={item} onMerge={onMerge} onDone={onDone} />
        <div className="row gap-s wrap">
          <button className="btn btn-small btn-primary" disabled={!canAccept || !title.trim() || badVolume} onClick={accept}>
            <Check size={14} /> {t("Accept")}
          </button>
          <button className="btn btn-small" onClick={trash}>
            <Trash2 size={14} /> {t("Move to trash")}
          </button>
        </div>
      </div>
    </div>
  );
}

/** Audiobooks stored on this device (Offline page, also without the server). */
export function OfflineAudiobooks() {
  const [items, setItems] = useState<audio.StoredAudiobook[] | null>(null);
  const [covers, setCovers] = useState<Record<number, string>>({});
  const load = () => {
    audio.list().then(setItems, () => setItems([]));
  };
  useEffect(load, []);
  useEffect(() => {
    (items ?? []).forEach((b) => {
      void audio.coverUrl(b.id).then((url) => url && setCovers((c) => ({ ...c, [b.id]: url })));
    });
  }, [items]);
  if (!items?.length) return null;
  return (
    <section>
      <h2 className="row gap-s center-v">
        <Headphones size={20} /> {t("Audiobooks on this device")}
      </h2>
      <Grid>
        {items.map((b) => (
          <div key={b.id} className="offline-audiobook">
            <AudiobookCard book={{ ...b.detail, cover_url: covers[b.id] ?? b.detail.cover_url }} />
            <div className="row gap-s center-v small muted">
              {bytes(b.size)}
              <button className="btn btn-ghost btn-small" onClick={async () => {
                await audio.remove(b.id);
                load();
              }} title={t("Remove from this device")} aria-label={t("Remove from this device")}>
                <Trash2 size={14} />
              </button>
            </div>
          </div>
        ))}
      </Grid>
    </section>
  );
}

/** "Read the book": the books linked to an audiobook (audiobook page). */
export function LinkedBooks({ books }: { books: LinkedBook[] }) {
  return (
    <>
      {books.map((b) => (
        <div key={b.id} className="row gap-s wrap center-v">
          <Link to={`/comic/${b.id}`} className="btn">
            <BookOpen size={16} /> {t("Read the book")}
          </Link>
          <span className="muted small">
            {b.title}
            {b.author ? ` · ${b.author}` : ""} · {b.file_ext.replace(/^\./, "").toUpperCase()}
          </span>
        </div>
      ))}
    </>
  );
}
