import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Circle, CircleCheck, Clapperboard, EllipsisVertical, Link2, Pencil, Search, Sparkles, Trash2, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { api, type BookVideos, type DumpVideo, type Library, type LinkedBook, type VideoSummary } from "../api";
import { changedTexts } from "../changedTexts";
import { t, tn } from "../i18n";
import { useCapability } from "./useCapability";
import { useFieldText } from "./useFieldText";
import { bytes, cx, hms } from "../util";
import { useAiProvider } from "./AiProviderChooser";
import { PickDialog, sourceLabel } from "./Audiobooks";
import { Cover, Empty, Grid, NotesMark } from "./Cards";
import { useRun, useToast } from "./Toast";
import { Confirm, TrashNote } from "./Modal";
import { CategorySelect, CourseTrashPreview, useCourseWatched, useVideoCategories, VideoEditDialog } from "./VideoCourseTools";
import WrapInput from "./WrapInput";

export function courseLine(c: VideoSummary): string {
  return [c.author, tn(c.lesson_count, "{n} lesson", "{n} lessons"), c.duration_s ? hms(c.duration_s) : null]
    .filter(Boolean).join(" · ");
}

/** One course in a grid or on a shelf: cover, title, author, lessons, length, how much was watched.
 * : ``menu`` (the Videos library page) adds a small menu on the cover: mark the course watched / not watched,
 *  and (admins) Edit, the course page's dialog. */
export function VideoCard({ course, to, menu, isAdmin }: { course: VideoSummary; to?: string; menu?: boolean; isAdmin?: boolean }) {
  if (menu) {
    return (
      <div className="video-card-wrap">
        <VideoCardBody course={course} to={to} />
        <CardMenu course={course} isAdmin={!!isAdmin} />
      </div>
    );
  }
  return <VideoCardBody course={course} to={to} />;
}

function CardMenu({ course, isAdmin }: { course: VideoSummary; isAdmin: boolean }) {
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const toggleWatched = useCourseWatched();
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: Event) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("pointerdown", away);
    document.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("pointerdown", away);
      document.removeEventListener("keydown", esc);
    };
  }, [open]);
  const done = !!course.progress?.completed;
  return (
    <div className="video-card-menu" ref={box}>
      <button className="video-card-menu-btn" onClick={() => setOpen(!open)} aria-expanded={open} aria-haspopup="menu"
              aria-label={t("Course menu")} title={t("Course menu")} data-testid="video-card-menu">
        <EllipsisVertical size={18} />
      </button>
      {open && (
        <div className="video-card-menu-list" role="menu">
          <button role="menuitem" onClick={() => { setOpen(false); void toggleWatched(course); }} data-testid="card-watched">
            {done ? <Circle size={15} /> : <CircleCheck size={15} />} {done ? t("Mark as not watched") : t("Mark the course as watched")}
          </button>
          {isAdmin && (
            <button role="menuitem" onClick={() => { setOpen(false); setEditing(true); }} data-testid="card-edit">
              <Pencil size={15} /> {t("Edit")}
            </button>
          )}
        </div>
      )}
      {editing && <VideoEditDialog courseId={course.id} onClose={() => setEditing(false)} />}
    </div>
  );
}

function VideoCardBody({ course, to }: { course: VideoSummary; to?: string }) {
  const p = course.progress;
  const done = !!p?.completed;
  const sub = courseLine(course);
  return (
    <Link to={to ?? `/video/${course.id}`} className={cx("card", done && "is-read")} data-testid="video-card">
      <div className="card-cover">
        <Cover src={course.cover_url} alt={course.title} />
        <div className="card-badges">
          <span className="fmt fmt-video" title={t("Video course")}>
            <Clapperboard size={11} />
          </span>
          <NotesMark on={course.has_notes} />
        </div>
        {done && (
          <span className="read-check" title={t("Watched")}>
            <CircleCheck size={20} />
          </span>
        )}
        {p && p.share > 0 && !done && (
          <div className="progress-line">
            <div style={{ width: `${p.share * 100}%` }} />
          </div>
        )}
      </div>
      <div className="card-text">
        <div className="card-title" title={course.title}>{course.title}</div>
        <div className="card-sub" title={sub}>{sub || " "}</div>
      </div>
    </Link>
  );
}

const SORTS = [
  ["title", "Title"],
  ["author", "Author"],
  ["added_desc", "Recently added"],
  ["recent", "Recently watched"],
] as const;
const PAGE = 120;

/** A video library's page: search, sort, the grid of courses, and (admins) links to books waiting for a decision. */
export function VideoLibrary({ library, isAdmin }: { library: Library; isAdmin: boolean }) {
  const [q, setQ] = useState("");
  const [draft, setDraft] = useState("");
  const [sort, setSort] = useState<string>("title");
  const [category, setCategory] = useState("");
  const { data: cats } = useVideoCategories();
  useEffect(() => {
    const id = window.setTimeout(() => setQ(draft.trim()), 300);
    return () => window.clearTimeout(id);
  }, [draft]);
  const query = useInfiniteQuery({
    queryKey: ["videos", library.id, q, sort, category],
    queryFn: ({ pageParam }) => api.get<{ total: number; items: VideoSummary[] }>(
      `/videos?library_id=${library.id}&q=${encodeURIComponent(q)}&sort=${sort}&offset=${pageParam}&limit=${PAGE}`
      + (category ? `&category=${encodeURIComponent(category)}` : "")),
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
          <div className="muted">{tn(data?.total ?? library.video_count ?? 0, "{n} course", "{n} courses")}</div>
        </div>
      </div>
      {isAdmin && <VideoLinkSuggestions />}
      <div className="toolbar wrap">
        <label className="search grow">
          <Search size={16} />
          <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder={t("Search title or author")}
                 aria-label={t("Search title or author")} data-testid="videos-search" />
        </label>
        {!!cats?.categories.length && (
          <select value={category} onChange={(e) => setCategory(e.target.value)} aria-label={t("Category")} data-testid="videos-category">
            <option value="">{t("All categories")}</option>
            {cats.categories.map((c) => <option key={c.name} value={c.name}>{c.name} ({c.courses})</option>)}
            <option value="none">{t("Without a category")}</option>
          </select>
        )}
        <select value={sort} onChange={(e) => setSort(e.target.value)} aria-label={t("Sort")}>
          {SORTS.map(([k, label]) => <option key={k} value={k}>{t(label)}</option>)}
        </select>
      </div>
      {isLoading ? (
        <div className="page-loading" />
      ) : error && !data ? (
        <Empty>
          <p>{t("The courses could not be loaded.")}</p>
          <button className="btn" onClick={() => void refetch()}>{t("Try again")}</button>
        </Empty>
      ) : !data?.items.length ? (
        <Empty>
          {q || category
            ? t("Nothing found in your library.")
            : t("No video courses yet. Put a course folder (chapters as subfolders, lessons as video files) into Dump/Videos, or into this library's folder as Author/Course.")}
        </Empty>
      ) : (
        <>
          <Grid>
            {data.items.map((c) => <VideoCard key={c.id} course={c} menu isAdmin={isAdmin} />)}
          </Grid>
          {hasNextPage && (
            <div className="row center gap-s audio-more">
              <button className="btn" disabled={isFetchingNextPage} onClick={() => void fetchNextPage()}>
                {t("Show more ({n} of {total})", { n: data.items.length, total: data.total })}
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

interface Suggestion {
  book_id: number;
  course_id: number;
  source: "name" | "ai";
  confidence: number | null;
  note: string | null;
  book: LinkedBook;
  course: VideoSummary;
}

function VideoLinkSuggestions() {
  const qc = useQueryClient();
  const run = useRun();
  const [open, setOpen] = useState(false);
  const { data } = useQuery({ queryKey: ["video-suggestions"], queryFn: () => api.get<Suggestion[]>("/video-links/suggestions") });
  if (!data?.length) return null;
  const decide = async (s: Suggestion, yes: boolean) => {
    const ok = await run(() => api.post(yes ? "/video-links" : "/video-links/reject",
                                        { book_id: s.book_id, course_id: s.course_id, ...(yes ? { source: s.source } : {}) }),
                         yes ? t("Linked") : undefined);
    if (ok) {
      qc.invalidateQueries({ queryKey: ["video-suggestions"] });
      qc.invalidateQueries({ queryKey: ["video"] });
    }
  };
  return (
    <div className="alert alert-info audio-suggest-box" data-testid="video-suggestions">
      <div className="row gap-s wrap center-v">
        <Link2 size={16} />
        <span className="grow">{tn(data.length, "{n} book may have a video course here", "{n} books may have a video course here")}</span>
        <button className="btn btn-small" onClick={() => setOpen(!open)}>{open ? t("Hide") : t("Review")}</button>
      </div>
      {open && (
        <ul className="audio-suggest-list">
          {data.map((s) => (
            <li key={`${s.book_id}-${s.course_id}`} className="row gap-s wrap center-v">
              <span className="grow">
                <Link to={`/comic/${s.book.id}`}>{s.book.title}</Link>
                {s.book.author ? ` (${s.book.author})` : ""} ↔ <Link to={`/video/${s.course.id}`}>{s.course.title}</Link>
                <span className="muted small"> · {sourceLabel(s.source)}</span>
              </span>
              <button className="btn btn-small btn-primary" onClick={() => decide(s, true)}><Check size={14} /> {t("Link")}</button>
              <button className="btn btn-small" onClick={() => decide(s, false)}><X size={14} /> {t("Not these")}</button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** "Video course" on a book's page (Books library): linked courses, suggestions, the hand picker, the AI. */
export function BookVideoLinks({ comicId, isAdmin }: { comicId: number; isAdmin: boolean }) {
  const aiCap = useCapability("ai");
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const pickAi = useAiProvider();
  const [picking, setPicking] = useState(false);
  const { data } = useQuery({ queryKey: ["book-videos", comicId], queryFn: () => api.get<BookVideos>(`/comics/${comicId}/videos`) });
  if (!data || (!data.linked.length && !data.suggested.length && !isAdmin)) return null;
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["book-videos", comicId] });
    qc.invalidateQueries({ queryKey: ["video"] });
    qc.invalidateQueries({ queryKey: ["video-suggestions"] });
  };
  const set = async (courseId: number, yes: boolean, source?: string) => {
    if (await run(() => api.post(yes ? "/video-links" : "/video-links/reject",
                                 { book_id: comicId, course_id: courseId, ...(source ? { source } : {}) }))) refresh();
  };
  const askAi = async () => {
    const provider = await pickAi();
    if (!provider) return;
    if (await run(() => api.post(`/comics/${comicId}/video-link-ai?provider=${encodeURIComponent(provider)}`))) {
      toast(t("Asked the AI; its suggestion appears here when it answers"), "success");
    }
  };
  return (
    <section className="audio-links" data-testid="book-videos">
      {data.linked.map((c) => (
        <div key={c.id} className="row gap-s wrap center-v">
          <Link to={`/video/${c.id}`} className="btn btn-primary">
            <Clapperboard size={16} /> {t("Video course")}
          </Link>
          <span className="muted small">{c.title} · {courseLine(c)}</span>
          {isAdmin && (
            <button className="btn btn-ghost btn-small" onClick={() => set(c.id, false)} title={t("Unlink")}>
              <X size={14} /> {t("Unlink")}
            </button>
          )}
        </div>
      ))}
      {isAdmin && data.suggested.map((s) => (
        <div key={s.course_id} className="row gap-s wrap center-v audio-suggestion">
          <Clapperboard size={14} />
          <span className="grow small">
            {t("Video course?")} <Link to={`/video/${s.course_id}`}>{s.course.title}</Link>
            {s.course.author ? ` (${s.course.author})` : ""} <span className="muted">· {sourceLabel(s.source)}{s.note ? ` — ${s.note}` : ""}</span>
          </span>
          <button className="btn btn-small btn-primary" onClick={() => set(s.course_id, true, s.source)}><Check size={14} /> {t("Link")}</button>
          <button className="btn btn-small" onClick={() => set(s.course_id, false)}><X size={14} /> {t("Not this one")}</button>
        </div>
      ))}
      {isAdmin && (
        <div className="row gap-s wrap">
          <button className="btn btn-small" onClick={() => setPicking(true)}><Link2 size={14} /> {t("Link a video course")}</button>
          {aiCap.show && (<button className="btn btn-small" onClick={askAi} disabled={aiCap.disabled} title={aiCap.hint || undefined}><Sparkles size={14} /> {t("Find the video course with AI")}</button>)}
        </div>
      )}
      {picking && (
        <PickDialog<VideoSummary>
          title={t("Link a video course")}
          url={(q) => `/comics/${comicId}/video-candidates?q=${encodeURIComponent(q)}`}
          queryKey={["video-candidates", comicId]}
          label={(c) => `${c.title}${c.author ? ` — ${c.author}` : ""} · ${tn(c.lesson_count, "{n} lesson", "{n} lessons")}`}
          onPick={async (c) => {
            await set(c.id, true);
            setPicking(false);
          }}
          onClose={() => setPicking(false)}
        />
      )}
    </section>
  );
}

/** Dump/Videos: what waits, where "Accept" puts it (Author/Course), author and title editable. */
export function DumpVideos() {
  const qc = useQueryClient();
  const run = useRun();
  const { data } = useQuery({
    queryKey: ["dump-videos"],
    queryFn: () => api.get<{ items: DumpVideo[]; library: { id: number; name: string } | null; folder: string }>("/dump/videos"),
    refetchInterval: 30_000,
  });
  if (!data?.items.length) return null;
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["dump-videos"] });
    qc.invalidateQueries({ queryKey: ["libraries"] });
    qc.invalidateQueries({ queryKey: ["videos"] });
  };
  return (
    <section className="dump-audiobooks" data-testid="dump-videos">
      <h2 className="row gap-s center-v">
        <Clapperboard size={20} /> {t("Video courses")} <span className="muted">{data.items.length}</span>
      </h2>
      {!data.library && <div className="alert alert-error small">{t("There is no video library switched on: accepting is not possible.")}</div>}
      {data.items.map((c) => <DumpVideoRow key={c.id} item={c} canAccept={!!data.library} onDone={refresh} run={run} />)}
    </section>
  );
}

function DumpVideoRow({ item, canAccept, onDone, run }: {
  item: DumpVideo;
  canAccept: boolean;
  onDone: () => void;
  run: ReturnType<typeof useRun>;
}) {
  const [author, setAuthor] = useFieldText(item.author ?? "");
  const [title, setTitle] = useFieldText(item.title);
  const [editing, setEditing] = useState(false);
  const edits = changedTexts({ author, title }, item); // only what was changed goes out (an edit locks it)
  const dirty = Object.keys(edits).length > 0;
  const setCategory = (category: string) => run(() => api.patch(`/videos/${item.id}`, { category })).then((ok) => ok && onDone());
  const saveEdits = () => run(() => api.patch(`/videos/${item.id}`, edits));
  const onBlur = () => dirty && title.trim() && void saveEdits().then(onDone);
  const accept = async () => {
    if (dirty && !(await saveEdits())) return;
    if (await run(() => api.post(`/dump/videos/${item.id}/accept`), t("Moved into the library: {name}", { name: title }))) onDone();
  };
  // 0.90: asks first, like the course page (it trashed the whole course on one tap)
  const [trashing, setTrashing] = useState(false);
  const toast = useToast();
  return (
    <div className="dump-audiobook card-row" data-testid="dump-video">
      <Link to={`/video/${item.id}`} className="dump-audiobook-cover" title={t("Open and watch")}>
        <Cover src={item.cover_url} alt={item.title} />
      </Link>
      <div className="grow dump-audiobook-body">
        <div className="small muted break" title={item.rel_path}>{item.rel_path}</div>
        <div className="dump-audiobook-fields">
          <label>
            <span className="small">{t("Author")}</span>
            <WrapInput value={author} onChange={(e) => setAuthor(e.target.value)} onBlur={onBlur} />
          </label>
          <label>
            <span className="small">{t("Title")}</span>
            <WrapInput value={title} onChange={(e) => setTitle(e.target.value)} onBlur={onBlur} />
          </label>
          <label>
            <span className="small">
              {t("Category")}
              {/* the AI's proposal pre-fills the select; the accept applies it unless you pick another */}
              {!item.category && item.category_ai && (
                <span className="ai-hint" title={item.category_ai.reason || t("Category proposed by the AI; change it if it is wrong")}
                      data-testid="dump-video-category-ai">{t("AI proposal")}</span>
              )}
            </span>
            <CategorySelect value={item.category ?? item.category_ai?.category ?? ""} onChange={setCategory} testid="dump-video-category" />
          </label>
        </div>
        <div className="small muted">
          {courseLine({ ...item, author: null })}
          {item.chapter_count > 1 ? ` · ${tn(item.chapter_count, "{n} chapter", "{n} chapters")}` : ""}
          {item.attachment_count ? ` · ${tn(item.attachment_count, "{n} attachment", "{n} attachments")}` : ""}
          {` · ${bytes(item.total_size)}`}
        </div>
        {item.destination && <div className="small muted break" title={item.destination}>→ {item.destination}</div>}
        {item.error && <div className="small warn-text">{t(item.error)}</div>}
        <div className="row gap-s wrap">
          <button className="btn btn-small btn-primary" disabled={!canAccept || !title.trim()} onClick={accept} data-testid="accept-video">
            <Check size={14} /> {t("Accept")}
          </button>
          <button className="btn btn-small" onClick={() => setEditing(true)} data-testid="dump-video-edit"><Pencil size={14} /> {t("Edit")}</button>
          <button className="btn btn-small" onClick={() => setTrashing(true)} data-testid="dump-video-trash"><Trash2 size={14} /> {t("Move to trash")}</button>
        </div>
        {trashing && (
          <Confirm
            title={t("Move to trash")}
            confirmLabel="Move to trash"
            danger
            onClose={() => setTrashing(false)}
            text={<>
              <p>{t("“{title}” with all its lessons and attachments goes to the trash.", { title: item.title })}</p>
              <CourseTrashPreview id={item.id} />
              <TrashNote />
            </>}
            onConfirm={async () => {
              await api.post(`/videos/${item.id}/trash`);
              toast(t("Moved to the trash"), "success");
              onDone();
            }}
          />
        )}
        {editing && <VideoEditDialog courseId={item.id} onClose={() => { setEditing(false); onDone(); }} />}
      </div>
    </div>
  );
}
