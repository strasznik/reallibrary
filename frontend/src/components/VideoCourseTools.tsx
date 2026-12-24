// video course tools shared by the course page and the Videos library card: the Edit dialog (title,
// author, description, category, "AI description"), "Mark the course as watched / not watched", the categories list.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, CircleCheck, Circle, GripVertical, LoaderCircle, Pencil, RefreshCw, Sparkles } from "lucide-react";
import { useState } from "react";
import { useUser } from "../App";
import { api, ApiError, type VideoAiProposal, type VideoCategoriesInfo, type VideoDetail, type VideoLesson, type VideoSummary } from "../api";
import { addedName, canAdd } from "../bookTypeAdd";
import { changedTexts } from "../changedTexts";
import { getLang, t, tn } from "../i18n";
import { cx, LANGUAGES, languageLabel } from "../util";
import { dropLesson, lessonTitle, stepLesson } from "../videoCourse";
import { isNewCategoryChoice, NEW_CATEGORY, needsCreate, onList } from "../videoSubtitles";
import { coverHint, coverModeChanged, effectiveCoverMode, type CoverChoice } from "../videoThumbs";
import { useAiProvider } from "./AiProviderChooser";
import Modal from "./Modal";
import { useRun } from "./Toast";

export function useVideoCategories() {
  return useQuery({ queryKey: ["video-categories"], queryFn: () => api.get<VideoCategoriesInfo>("/video-categories"), staleTime: 60_000 });
}

/** The category picker: the user's list ("" = no category). A course whose category left the list keeps showing it
 *  until the user picks another one. "+ New category…" (admins) adds a name to the list and
 *  picks it; ``proposedNew`` = the AI's new name, shown as "New category: X" (added to the list only on Save). */
export function CategorySelect({ value, onChange, testid, ariaLabel, proposedNew }: {
  value: string;
  onChange: (value: string) => void;
  testid?: string;
  ariaLabel?: string;
  proposedNew?: string | null;
}) {
  const user = useUser();
  const admin = !!user?.is_admin;
  const { data } = useVideoCategories();
  const names = (data?.categories ?? []).map((c) => c.name);
  const [adding, setAdding] = useState(false);
  const proposal = needsCreate(names, value, proposedNew ?? null);
  return (
    <>
      <select value={value} data-testid={testid} aria-label={ariaLabel ?? t("Category")} onChange={(e) => {
        if (isNewCategoryChoice(e.target.value)) setAdding(true);
        else onChange(e.target.value);
      }}>
        <option value="">{t("No category")}</option>
        {value && !names.includes(value) && (
          <option value={value}>{proposal ? t("New category: {name}", { name: value }) : value}</option>
        )}
        {names.map((n) => <option key={n} value={n}>{n}</option>)}
        {admin && <option value={NEW_CATEGORY}>{t("+ New category…")}</option>}
      </select>
      {adding && (
        <NewCategoryForm names={names} onCancel={() => setAdding(false)} onAdded={(name) => {
          setAdding(false);
          onChange(name);
        }} />
      )}
    </>
  );
}

function NewCategoryForm({ names, onAdded, onCancel }: { names: string[]; onAdded: (name: string) => void; onCancel: () => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const same = onList(names, name);
  const add = async () => {
    if (busy || !canAdd(name)) return;
    if (same) { // a name already on the list (any case) is that category: picked, nothing added
      onAdded(same);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const res = await api.post<VideoCategoriesInfo>("/admin/video-categories", { name });
      qc.setQueryData(["video-categories"], res);
      const after = res.categories.map((c) => c.name);
      onAdded(addedName(names, after) ?? after[after.length - 1]);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t("Save failed"));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="video-new-category" data-testid="new-category-form">
      <div className="row gap-s center-v wrap">
        <input value={name} autoFocus maxLength={64} placeholder={t("New category, e.g. Programming")} aria-label={t("New category")}
               data-testid="new-category-name" onChange={(e) => setName(e.target.value)}
               onKeyDown={(e) => {
                 if (e.key === "Enter") {
                   e.preventDefault();
                   void add();
                 }
                 if (e.key === "Escape") {
                   e.stopPropagation();
                   onCancel();
                 }
               }} />
        <button type="button" className="btn btn-small btn-primary" onClick={() => void add()} disabled={busy || !canAdd(name)}
                data-testid="new-category-add">{t("Add")}</button>
        <button type="button" className="btn btn-small" onClick={onCancel} disabled={busy}>{t("Cancel")}</button>
      </div>
      {same && <div className="muted small">{t("Already on the list: Add picks “{name}”", { name: same })}</div>}
      {error && <div className="alert alert-error small" role="alert">{t(error)}</div>}
    </div>
  );
}

function invalidate(qc: ReturnType<typeof useQueryClient>, id: number) {
  qc.invalidateQueries({ queryKey: ["video", id] });
  qc.invalidateQueries({ queryKey: ["videos"] });
  qc.invalidateQueries({ queryKey: ["dump-videos"] });
  qc.invalidateQueries({ queryKey: ["video-categories"] });
  qc.invalidateQueries({ queryKey: ["lists"] }); // a watched course leaves the read-later queue
  qc.invalidateQueries({ queryKey: ["list-marks"] });
}

/** Edit a course (admins): opens from the course page and from the library card (it loads the course itself). */
export function VideoEditDialog({ courseId, onClose }: { courseId: number; onClose: () => void }) {
  // 0.90: a copy older than 30 s (the library card opens it from whatever the cache holds) is fetched again first
  const { data, isStale, isFetching } = useQuery({
    queryKey: ["video", courseId], queryFn: () => api.get<VideoDetail>(`/videos/${courseId}`), staleTime: 30_000,
  });
  // from then on the form keeps that copy: a course read again behind it must not take away what the user typed
  const [course, setCourse] = useState<VideoDetail | null>(null);
  if (!course && data && !(isStale && isFetching)) setCourse(data);
  if (!course) {
    return (
      <Modal title={t("Edit video course")} onClose={onClose}>
        <div className="small muted"><LoaderCircle size={14} className="spin" /> {t("Loading…")}</div>
      </Modal>
    );
  }
  return <EditForm course={course} onClose={onClose} />;
}

function EditForm({ course, onClose }: { course: VideoDetail; onClose: () => void }) {
  const qc = useQueryClient();
  const run = useRun();
  const pickAi = useAiProvider();
  const [form, setForm] = useState({ title: course.title, author: course.author ?? "", description: course.description ?? "",
                                     category: course.category ?? "", subtitle_language: course.subtitle_language ?? "",
                                     cover_mode: (course.cover_mode ?? "") as CoverChoice });
  const { data: cats } = useVideoCategories();
  const [proposedNew, setProposedNew] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [mode, setMode] = useState<OrderMode>(course.lesson_order ?? "auto");
  const [order, setOrder] = useState(() => course.lessons.map((x) => ({ rel_path: x.rel_path, chapter: x.chapter, title: x.title })));
  const reordered = order.some((x, i) => x.rel_path !== course.lessons[i]?.rel_path);
  const save = async () => {
    // 0.90: only what changed (a text sent is locked; an unchanged one was locked by every Save)
    const body: Record<string, unknown> = {
      ...changedTexts({ title: form.title, author: form.author, description: form.description }, course),
    };
    // the category goes only when it changed: sending it locks it against the AI
    if (form.category !== (course.category ?? "")) body.category = form.category;
    // the AI's new category lands on the list only now, when the user saves it
    if (needsCreate((cats?.categories ?? []).map((c) => c.name), form.category, proposedNew)) body.create_category = true;
    if (form.subtitle_language !== (course.subtitle_language ?? "")) body.subtitle_language = form.subtitle_language;
    // the course's cover choice (sent only when changed: it locks it; "" = as in the settings)
    if (coverModeChanged(form.cover_mode, course.cover_mode)) body.cover_mode = form.cover_mode;
    // a lesson moved by hand: the order becomes "manual" (kept by its file paths)
    const want: OrderMode = reordered ? "manual" : mode;
    if (want !== (course.lesson_order ?? "auto") || (want === "manual" && reordered)) {
      body.lesson_order = want;
      if (want === "manual") body.lesson_order_paths = order.map((x) => x.rel_path);
    }
    if (!Object.keys(body).length) {
      onClose(); // nothing changed
      return;
    }
    if (await run(() => api.patch(`/videos/${course.id}`, body), t("Saved"))) {
      invalidate(qc, course.id);
      onClose();
    }
  };
  const askAi = async () => {
    const provider = await pickAi();
    if (!provider) return;
    setAsking(true);
    setNote(null);
    try {
      await run(async () => {
        const res = await api.post<VideoAiProposal>(`/videos/${course.id}/describe-ai?lang=${getLang()}&provider=${encodeURIComponent(provider)}`);
        setForm((f) => ({
          ...f,
          description: res.description ?? f.description,
          category: res.category && !res.category_kept ? res.category : f.category,
        }));
        setProposedNew(res.category && res.category_new && !res.category_kept ? res.category : null);
        const parts = [res.description ? t("The AI wrote a description.") : t("The AI wrote no description.")];
        if (res.category_kept) parts.push(t("The category you chose stays."));
        else if (res.category && res.category_new) parts.push(t("No category of your list fits: it proposes a new category “{name}” (added to your list when you save).", { name: res.category }));
        else if (res.category) parts.push(t("It proposes the category “{name}”.", { name: res.category }));
        else parts.push(t("The AI proposes no category."));
        parts.push(t("Check it and press Save to keep it."));
        setNote(parts.join(" "));
      });
    } finally {
      setAsking(false);
    }
  };
  return (
    <Modal title={t("Edit video course")} onClose={onClose} footer={
      <>
        <button className="btn" onClick={onClose}>{t("Cancel")}</button>
        <button className="btn btn-primary" onClick={save} disabled={!form.title.trim() || asking} data-testid="video-edit-save">{t("Save")}</button>
      </>
    }>
      {/* 0.90: the spacing of the other edit dialogs (form-grid); title and author side by side on a wide screen */}
      <div className="form-grid video-edit-grid">
      <label className="field span-2"><span>{t("Title")}</span>
        <input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} data-testid="video-edit-title" /></label>
      <label className="field span-2"><span>{t("Author or platform")}</span>
        <input value={form.author} onChange={(e) => setForm({ ...form, author: e.target.value })} /></label>
      <label className="field"><span>{t("Category")}</span>
        <CategorySelect value={form.category} onChange={(category) => setForm({ ...form, category })} testid="video-edit-category"
                        proposedNew={proposedNew} /></label>
      <label className="field"><span>{t("Description")}</span>
        <textarea rows={6} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} data-testid="video-edit-description" /></label>
      <div className="row gap-s wrap center-v">
        <button className="btn btn-small" onClick={askAi} disabled={asking} data-testid="video-ai-description"
                title={t("The AI writes a description from the course's title, author, chapter and lesson names (it never sees the videos) and picks a category of your list, or proposes a new one when none fits.")}>
          {asking ? <LoaderCircle size={14} className="spin" /> : <Sparkles size={14} />} {asking ? t("Asking the AI…") : t("AI description")}
        </button>
      </div>
      {note && <div className="small alert alert-info" data-testid="video-ai-note">{note}</div>}
      {course.whisper && (
        <label className="field"><span>{t("Subtitle language")}</span>
          <select value={form.subtitle_language} onChange={(e) => setForm({ ...form, subtitle_language: e.target.value })}
                  data-testid="video-edit-subtitle-language">
            <option value="">{course.whisper.default_language
              ? t("Default ({name})", { name: languageLabel(course.whisper.default_language) })
              : t("Detect automatically")}</option>
            {form.subtitle_language && !LANGUAGES.some(([c]) => c === form.subtitle_language) && (
              <option value={form.subtitle_language}>{languageLabel(form.subtitle_language)}</option>
            )}
            {LANGUAGES.map(([code, name]) => <option key={code} value={code}>{t(name)}</option>)}
          </select>
          <span className="small muted">{t("The language Whisper makes this course's subtitles in.")}</span>
        </label>
      )}
      <CoverField course={course} value={form.cover_mode} onChange={(cover_mode) => setForm({ ...form, cover_mode })} />
      <label className="field"><span>{t("Lesson order")}</span>
        <select value={reordered ? "manual" : mode} onChange={(e) => {
          const next = e.target.value as OrderMode;
          setMode(next);
          if (next !== "manual") setOrder(course.lessons.map((x) => ({ rel_path: x.rel_path, chapter: x.chapter, title: x.title })));
        }} data-testid="video-edit-order">
          <option value="auto">{course.lesson_order_auto === "date" ? t("Automatic (now: by file date)") : t("Automatic (now: by name)")}</option>
          <option value="name">{t("By name")}</option>
          <option value="date">{t("By file date")}</option>
          <option value="manual">{t("By hand")}</option>
        </select>
      </label>
      {(mode === "manual" || reordered) && (
        <OrderEditor course={course} order={order} onChange={setOrder} />
      )}
      <div className="small muted">{t("What you type here stays: a rescan of the files never overwrites it.")}</div>
      </div>
    </Modal>
  );
}

type OrderMode = "auto" | "name" | "date" | "manual";
type OrderItem = { rel_path: string; chapter: number; title: string };

/** The manual lesson order: drag a lesson onto another one of its chapter, or use the arrows (phones). */
function OrderEditor({ course, order, onChange }: { course: VideoDetail; order: OrderItem[]; onChange: (items: OrderItem[]) => void }) {
  const [dragged, setDragged] = useState<string | null>(null);
  return (
    <div className="video-order" data-testid="video-order">
      <div className="small muted">{t("Drag a lesson onto another one of its chapter, or use the arrows. New files go to the end of their chapter.")}</div>
      {course.chapters.map((ch) => {
        const items = order.filter((x) => x.chapter === ch.idx);
        if (!items.length) return null;
        return (
          <div key={ch.idx} className="video-order-chapter">
            {course.chapters.length > 1 && <div className="small strong">{ch.title || t("Course start")}</div>}
            <ol>
              {items.map((x, i) => (
                <li key={x.rel_path} className={cx("video-order-row", dragged === x.rel_path && "is-dragged")} draggable
                    data-testid="video-order-row" data-path={x.rel_path}
                    onDragStart={(e) => {
                      setDragged(x.rel_path);
                      e.dataTransfer.setData("text/plain", x.rel_path);
                      e.dataTransfer.effectAllowed = "move";
                    }}
                    onDragEnd={() => setDragged(null)}
                    onDragOver={(e) => {
                      if (dragged) e.preventDefault();
                    }}
                    onDrop={(e) => {
                      e.preventDefault();
                      const from = dragged ?? e.dataTransfer.getData("text/plain");
                      if (from) onChange(dropLesson(order, from, x.rel_path));
                      setDragged(null);
                    }}>
                  <GripVertical size={14} className="muted" />
                  <span className="grow ellipsis" title={x.rel_path}>{x.title}</span>
                  <button className="icon-btn" disabled={i === 0} onClick={() => onChange(stepLesson(order, x.rel_path, -1))}
                          aria-label={t("Move up")} title={t("Move up")} data-testid="order-up"><ArrowUp size={15} /></button>
                  <button className="icon-btn" disabled={i === items.length - 1} onClick={() => onChange(stepLesson(order, x.rel_path, 1))}
                          aria-label={t("Move down")} title={t("Move down")} data-testid="order-down"><ArrowDown size={15} /></button>
                </li>
              ))}
            </ol>
          </div>
        );
      })}
    </div>
  );
}

/** "Rename lesson" (admins): the title shown for one lesson; the file keeps its name, and a rescan keeps the title. */
export function LessonRenameButton({ course, lesson }: { course: VideoDetail; lesson: VideoLesson }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button className="icon-btn video-lesson-rename" onClick={() => setOpen(true)} aria-label={t("Rename lesson")}
              title={t("Rename lesson")} data-testid="lesson-rename"><Pencil size={15} /></button>
      {open && <LessonRenameDialog key={lesson.key} course={course} lesson={lesson} onClose={() => setOpen(false)} />}
    </>
  );
}

function LessonRenameDialog({ course, lesson, onClose }: { course: VideoDetail; lesson: VideoLesson; onClose: () => void }) {
  const qc = useQueryClient();
  const run = useRun();
  const [title, setTitle] = useState(lessonTitle(lesson));
  const save = async (value: string) => {
    if (await run(() => api.patch(`/videos/${course.id}/lessons/${lesson.idx}`, { key: lesson.key, title: value }), t("Saved"))) {
      invalidate(qc, course.id);
      onClose();
    }
  };
  const typed = title.trim();
  return (
    <Modal title={t("Rename lesson")} onClose={onClose} footer={
      <>
        {lesson.title_own && (
          <button className="btn" onClick={() => void save("")} data-testid="lesson-title-auto">{t("Title from the file name")}</button>
        )}
        <button className="btn" onClick={onClose}>{t("Cancel")}</button>
        <button className="btn btn-primary" onClick={() => (typed === lessonTitle(lesson) ? onClose() : void save(typed))}
                disabled={!typed} data-testid="lesson-title-save">{t("Save")}</button>
      </>
    }>
      <div className="form-grid">
        <label className="field span-2"><span>{t("Title")}</span>
          <input value={title} autoFocus maxLength={512} onChange={(e) => setTitle(e.target.value)} data-testid="lesson-title-input" /></label>
        <div className="small muted span-2 video-lesson-file">{t("File: {name}", { name: lesson.name })}</div>
        <div className="small muted span-2">{t("Only the title in the app changes: the file keeps its name, and a rescan keeps your title.")}</div>
      </div>
    </Modal>
  );
}

/** "Mark the course as watched" / "Mark as not watched" for the current user. */
export function useCourseWatched() {
  const qc = useQueryClient();
  const run = useRun();
  return (course: VideoSummary) => {
    const watched = !course.progress?.completed;
    return run(() => api.post(`/videos/${course.id}/watched`, { watched }),
               watched ? t("Marked as watched") : t("Marked as not watched")).then((ok) => {
      if (ok) {
        qc.invalidateQueries({ queryKey: ["video", course.id] });
        qc.invalidateQueries({ queryKey: ["videos"] });
      }
      return ok;
    });
  };
}

export function WatchedButton({ course, small = true }: { course: VideoSummary; small?: boolean }) {
  const toggle = useCourseWatched();
  const done = !!course.progress?.completed;
  return (
    <button className={small ? "btn btn-small" : "btn"} onClick={() => void toggle(course)} data-testid="course-watched">
      {done ? <Circle size={14} /> : <CircleCheck size={14} />} {done ? t("Mark as not watched") : t("Mark the course as watched")}
    </button>
  );
}

/** the course cover in the Edit dialog: "as in the settings" or one of the two modes, and
 *  "Regenerate covers" for this course (in the background). */
function CoverField({ course, value, onChange }: { course: VideoDetail; value: CoverChoice; onChange: (v: CoverChoice) => void }) {
  const run = useRun();
  const qc = useQueryClient();
  const fallback = course.cover_mode_default ?? "frame";
  const mode = effectiveCoverMode(value, fallback);
  const regenerate = () =>
    run(async () => {
      await api.post(`/videos/${course.id}/covers/regenerate`);
      qc.invalidateQueries({ queryKey: ["jobs"] });
    }, t("Covers are being made again in the background"));
  return (
    <div className="video-cover-field">
      <label className="field"><span>{t("Cover")}</span>
        <select value={value} onChange={(e) => onChange(e.target.value as CoverChoice)} data-testid="video-edit-cover">
          <option value="">{fallback === "name"
            ? t("As in the settings ({name})", { name: t("Generate a cover from the name") })
            : t("As in the settings ({name})", { name: t("Generate 1 frame") })}</option>
          <option value="frame">{t("Generate 1 frame")}</option>
          <option value="name">{t("Generate a cover from the name")}</option>
        </select>
      </label>
      <span className="small muted">{t(coverHint(course.cover_source, mode))}</span>
      {course.thumbs && mode === "frame" && (
        <div className="row gap-s wrap center-v">
          <button type="button" className="btn btn-small" onClick={regenerate} disabled={!course.thumbs.ffmpeg}
                  data-testid="video-edit-regenerate-covers">
            <RefreshCw size={14} /> {t("Regenerate covers")}
          </button>
          {!course.thumbs.ffmpeg && <span className="small warn-text">{t("ffmpeg is not installed: frame covers cannot be made")}</span>}
          {course.thumbs.ffmpeg && course.thumbs.pending && <span className="small muted">{t("Frames are being made in the background")}</span>}
        </div>
      )}
    </div>
  );
}

/** What "Move to trash" of a whole course takes: the whole folder or only its own files (the course page and the Dump
 *  row ask with it, 0.90). */
export function CourseTrashPreview({ id }: { id: number }) {
  const { data } = useQuery({
    queryKey: ["video-trash-preview", id],
    queryFn: () => api.get<{ files: string[]; whole_folder: boolean; missing: boolean }>(`/videos/${id}/trash-preview`),
    staleTime: 0,
  });
  if (!data || data.missing) return null;
  const shown = data.files.slice(0, 12);
  return (
    <div className="small" data-testid="trash-preview">
      <p className="muted">
        {data.whole_folder
          ? tn(data.files.length, "The whole folder goes ({n} file):", "The whole folder goes ({n} files):")
          : tn(data.files.length, "Only its own file goes ({n}):", "Only its own files go ({n}):")}
      </p>
      <ul className="trash-preview-files">
        {shown.map((f) => <li key={f} className="ellipsis">{f}</li>)}
        {data.files.length > shown.length && <li className="muted">{t("and {n} more", { n: data.files.length - shown.length })}</li>}
      </ul>
    </div>
  );
}
