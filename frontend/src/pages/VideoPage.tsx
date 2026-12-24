import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AudioLines, Captions, Check, ChevronDown, ChevronRight, Circle, CircleCheck, CircleAlert, Clapperboard, Download, ExternalLink, EyeOff, File, FileArchive,
  FileCode, FileImage, FileText, Globe, Link2, ListVideo, LoaderCircle, NotebookPen, Paperclip, Pencil, Sparkles,
  Trash2, Upload, X,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router";
import {
  api, tooBigToUpload, uploadFile, type AuthStatus, type LinkedBook, type VideoAttachment, type VideoChapter,
  type VideoDetail, type VideoLesson, type ZipListing,
} from "../api";
import { useUser } from "../App";
import { useAiProvider } from "../components/AiProviderChooser";
import { LinkedBooks, PickDialog, sourceLabel } from "../components/Audiobooks";
import { Cover, LoadFailed } from "../components/Cards";
import { Confirm, TrashNote } from "../components/Modal";
import { HIDE_NOTE, isInPlace, removeLabel } from "../libraryMode";
import { OwnBody, OwnPanel } from "../components/OwnNotes";
import { useRun, useToast } from "../components/Toast";
import VideoPlayer, { m3uUrl } from "../components/VideoPlayer";
import { courseLine } from "../components/Videos";
import { t, tn } from "../i18n";
import { useCapability } from "../components/useCapability";
import { bytes, clock, cx } from "../util";
import {
  byChapter, dropChapter, followLesson, lessonTitle, patchProgress, playable, refetchAfterSave, resumeLesson, shownTitle, startAt,
  type ProgressAnswer, type SaveReason, type SentProgress,
} from "../videoCourse";
import { CourseTrashPreview, LessonRenameButton, VideoEditDialog, WatchedButton } from "../components/VideoCourseTools";
import { ListButtons } from "../components/Lists";
import { CourseCategoryProposal } from "../components/VideoCategoryAi";
import { effectiveCoverMode } from "../videoThumbs";
import { CourseSubtitles, LessonSubtitlesButton, SubtitleJobLine } from "../components/VideoSubtitles";


type Current = { lesson: number; autoplay: boolean; position: number | null };

export default function VideoPage() {
  const id = Number(useParams().id);
  const user = useUser();
  const qc = useQueryClient();
  const fetchedAt = useRef(0); // when the course was last fetched (a patched cache does not count)
  const { data: course, isLoading, error } = useQuery({
    queryKey: ["video", id],
    queryFn: () => {
      fetchedAt.current = Date.now();
      return api.get<VideoDetail>(`/videos/${id}`);
    },
  });
  const [current, setCurrent] = useState<Current | null>(null);
  useEffect(() => setCurrent(null), [id]);
  useEffect(() => {
    if (course && current === null && course.lessons.length) {
      const s = startAt(course);
      setCurrent({ lesson: s.lesson, autoplay: false, position: s.position });
    }
  }, [course, current]);
  // the course changed under the player (a lesson trashed, the order changed): keep showing the same lesson
  // by its file, or the one now at its place when it went to the trash (paused)
  const seen = useRef<VideoLesson[] | null>(null);
  useEffect(() => {
    if (!course) return;
    const before = seen.current;
    seen.current = course.lessons;
    if (!before || !current) return;
    const was = before.find((x) => x.idx === current.lesson);
    const hit = followLesson(before, course.lessons, current.lesson);
    if (hit && (hit.idx !== current.lesson || hit.key !== was?.key)) {
      setCurrent({ lesson: hit.idx, autoplay: false, position: hit.key === was?.key ? null : 0 });
    }
  }, [course]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    seen.current = null;
  }, [id]);
  const saved = useCallback(() => {
    qc.invalidateQueries({ queryKey: ["video", id] });
    qc.invalidateQueries({ queryKey: ["videos"] });
  }, [qc, id]);
  // 0.90: the player's saves (every 10 s while playing) write their answer into the cached course; the whole course is
  // fetched again only for "watched", a lesson change, a pause after a long play or a lesson not found in the cache.
  // The course lists (library, home, book pages) are only marked stale: they fetch when they are shown again.
  const progressSaved = useCallback((sent: SentProgress, answer: ProgressAnswer, reason: SaveReason) => {
    const cached = qc.getQueryData<VideoDetail>(["video", id]);
    const next = cached ? patchProgress(cached, sent, answer) : null;
    if (next) qc.setQueryData(["video", id], next);
    if (!next || refetchAfterSave(reason, Date.now() - fetchedAt.current)) qc.invalidateQueries({ queryKey: ["video", id] });
    qc.invalidateQueries({ queryKey: ["videos"], refetchType: "none" });
    qc.invalidateQueries({ queryKey: ["book-videos"], refetchType: "none" });
  }, [qc, id]);
  // a lesson left (another lesson picked, the page left): its position went out with keepalive and no answer
  const progressLeft = useCallback((sent: SentProgress) => {
    const cached = qc.getQueryData<VideoDetail>(["video", id]);
    const was = cached?.lessons.find((x) => x.idx === sent.lesson && x.key === sent.key);
    const next = cached && was ? patchProgress(cached, sent, { position: sent.position, completed: !!was.progress?.completed }) : null;
    if (next) qc.setQueryData(["video", id], next);
    qc.invalidateQueries({ queryKey: ["videos"], refetchType: "none" });
  }, [qc, id]);
  const ownChanged = useCallback(() => {
    qc.invalidateQueries({ queryKey: ["own"] });
  }, [qc]);
  const uploads = useUploads(id, ownChanged);
  const dragging = useDragActive(user.is_admin && !!course?.is_folder);
  const pick = useCallback((idx: number, autoplay: boolean) => setCurrent({ lesson: idx, autoplay, position: null }), []);

  if (isLoading) return <div className="page-loading" />;
  if (!course) return <div className="page"><LoadFailed error={error} /></div>;
  const lesson = course.lessons.find((x) => x.idx === current?.lesson) ?? course.lessons[0];
  const chapter = lesson ? course.chapters[lesson.chapter] : undefined;
  const admin = user.is_admin;
  // files dropped from the browser are the user's own: into the course's (or chapter's) own folder
  // folder; the course's original attachments stay read only
  const canDrop = admin && !course.missing;
  const upload = (files: File[], chapter: number | null, label: string) =>
    uploads.add(files, chapter === null ? null : course.chapters[chapter]?.folder ?? null, label);
  return (
    <div className="page video-page" data-testid="video-page">
      <div className="crumbs">
        <Link to={course.is_dump ? "/dump" : `/library/${course.library_id}`}>{course.library_name}</Link>
        <span className="muted"> / {course.title}</span>
      </div>
      <div className="video-layout">
        <div className="video-main">
          {lesson ? (
            <VideoPlayer course={course} lesson={lesson} autoplay={!!current?.autoplay}
                         startPosition={current?.lesson === lesson.idx ? current.position : null}
                         onLesson={pick} onSaved={progressSaved} onLeft={progressLeft} />
          ) : (
            <div className="alert alert-error">{t("No video found")}</div>
          )}
          {lesson && (
            <div className="video-now">
              <h1 className="video-lesson-title" data-testid="lesson-title">
                {lessonTitle(lesson)}
                {admin && <LessonRenameButton course={course} lesson={lesson} />}
              </h1>
              <div className="muted small">
                {chapter?.title ? `${shownTitle(chapter.title)} · ` : ""}
                {t("Lesson {n} of {total}", { n: course.lessons.indexOf(lesson) + 1, total: course.lessons.length })}
              </div>
              <div className="muted small video-lesson-file" title={lesson.rel_path} data-testid="lesson-file">
                {t("File: {name}", { name: lesson.name })}
              </div>
            </div>
          )}
          {lesson && admin && (
            <OwnPanel key={lesson.rel_path} target={{ kind: "video", id: course.id, lesson: lesson.rel_path }}
                      title={t("My notes: this lesson")} remember="lesson" testid="own-lesson" hasNotes={course.has_notes} />
          )}
        </div>
        <aside className="video-side">
          <ChapterList course={course} current={lesson?.idx ?? -1} onPick={(i) => pick(i, true)} admin={admin}
                       canDrop={canDrop} dragging={dragging} onFiles={upload} onChanged={saved} />
        </aside>
        <div className="video-info">
          <CourseHead course={course} />
          {course.description && <p className="audio-description">{course.description}</p>}
          <BookLinks course={course} />
          {admin && (
            <section className="video-materials video-own">
              <DropZone enabled={canDrop} dragging={dragging} label={t("the course")} onFiles={(f) => upload(f, null, t("the course"))}
                        testid="drop-course">
                <h2 className="row gap-s center-v"><NotebookPen size={18} /> {t("Mine")}</h2>
                <OwnPanel target={{ kind: "video", id: course.id }} title={t("My notes and files: the whole course")} remember="course"
                          testid="own-course" hasNotes={course.has_notes} />
              </DropZone>
            </section>
          )}
          <section className="video-materials" data-testid="course-originals">
            <h2 className="row gap-s center-v">
              <Paperclip size={18} /> {t("From the course")}
              <span className="muted">{course.attachments.filter((a) => a.chapter === null).length}</span>
            </h2>
            <AttachmentList course={course} items={course.attachments.filter((a) => a.chapter === null)}
                            empty={t("No materials.")} />
            {course.attachments_truncated && <div className="small muted">{t("The list shows the first 2,000 files of this course.")}</div>}
          </section>
        </div>
      </div>
      <UploadDock uploads={uploads} />
    </div>
  );
}

function CourseHead({ course }: { course: VideoDetail }) {
  const user = useUser();
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const navigate = useNavigate();
  const [editing, setEditing] = useState(false);
  const [trashing, setTrashing] = useState(false);
  const [m3uHelp, setM3uHelp] = useState(false);
  const p = course.progress;
  const admin = user.is_admin;
  return (
    <div className="video-course-head">
      <div className="video-course-cover"><Cover src={course.cover_url} alt={course.title} /></div>
      <div className="video-course-text">
        <div className="row gap-s wrap">
          <span className="fmt fmt-video"><Clapperboard size={12} /> {t("Video course")}</span>
          {p?.completed && <span className="fmt fmt-read">{t("Watched")}</span>}
          {course.category && <span className="fmt" data-testid="course-category">{course.category}</span>}
        </div>
        <h2 className="video-course-title">{course.title}</h2>
        <div className="muted">{courseLine(course)}{course.chapters.length > 1 ? ` · ${tn(course.chapters.length, "{n} chapter", "{n} chapters")}` : ""}
          {` · ${bytes(course.total_size)}`}</div>
        {p && (
          <div className="video-progress" title={t("{n} of {total} lessons watched", { n: p.done, total: p.total })}>
            <div className="progress-line"><div style={{ width: `${p.share * 100}%` }} /></div>
            <span className="small muted">{t("{n} of {total} lessons watched", { n: p.done, total: p.total })}</span>
          </div>
        )}
        {course.error && <div className="alert alert-error small">{t(course.error)}</div>}
        {course.missing && <div className="alert alert-error small">{t("The files are missing from disk")}</div>}
        <div className="row gap-s wrap">
          <a className="btn btn-small" href={m3uUrl(course.id)} download onClick={() => setM3uHelp(true)} data-testid="open-course-in-player">
            <ExternalLink size={14} /> {t("Open in player")}
          </a>
          {course.lessons.length > 0 && <WatchedButton course={course} />}
          {!course.is_dump && <ListButtons kind="video" id={course.id} small />}
          <SubtitlesMenu course={course} />
          {admin && (
            <button className="btn btn-small" onClick={() => setEditing(true)} data-testid="video-edit"><Pencil size={14} /> {t("Edit")}</button>
          )}
          {admin && course.is_dump && (
            <button className="btn btn-small btn-primary" onClick={async () => {
              if (await run(() => api.post(`/dump/videos/${course.id}/accept`), t("Moved into the library: {name}", { name: course.title }))) {
                qc.invalidateQueries({ queryKey: ["video", course.id] });
                qc.invalidateQueries({ queryKey: ["dump-videos"] });
              }
            }}>
              <Check size={14} /> {t("Accept")}
            </button>
          )}
          {admin && (
            <button className="btn btn-small btn-danger" onClick={() => setTrashing(true)}>
              {isInPlace(course.capabilities) ? <EyeOff size={14} /> : <Trash2 size={14} />} {t(removeLabel(course.capabilities))}
            </button>
          )}
        </div>
        {admin && <SubtitleJobLine course={course} />}
        {admin && <CourseCategoryProposal course={course} />}
        {course.is_dump && course.destination && <div className="small muted ellipsis" title={course.destination}>→ {course.destination}</div>}
        {m3uHelp && (
          <div className="small muted">
            {t("The playlist opens in VLC or another player on this network; its links work for {n} days without signing in.", { n: 30 })}
          </div>
        )}
      </div>
      {editing && <VideoEditDialog courseId={course.id} onClose={() => setEditing(false)} />}
      {trashing && (
        <Confirm
          title={t(removeLabel(course.capabilities))}
          confirmLabel={removeLabel(course.capabilities)}
          danger={!isInPlace(course.capabilities)}
          onClose={() => setTrashing(false)}
          text={isInPlace(course.capabilities) ? <p>{t(HIDE_NOTE)}</p> : <>
            <p>{t("“{title}” with all its lessons and attachments goes to the trash.", { title: course.title })}</p>
            <CourseTrashPreview id={course.id} />
            <TrashNote />
          </>}
          onConfirm={async () => {
            await api.post(`/videos/${course.id}/trash`);
            qc.invalidateQueries({ queryKey: ["videos"] });
            qc.invalidateQueries({ queryKey: ["libraries"] });
            qc.invalidateQueries({ queryKey: ["dump-videos"] });
            toast(isInPlace(course.capabilities) ? t("Hidden") : t("Moved to the trash"), "success");
            navigate(course.is_dump ? "/dump" : `/library/${course.library_id}`);
          }}
        />
      )}
    </div>
  );
}

// --- chapters and lessons ------------------------------------------------------------------------------------------

/** 0.90: on a phone the course's subtitle actions (extract, generate, YouTube, the ZIP) fold into one
 *  "Subtitles" menu; on a wider screen they stay buttons in the row (the menu is display: contents there). The menu only
 *  hides them: CourseSubtitles stays mounted, so a dialog it opened stays open when the menu closes. */
function SubtitlesMenu({ course }: { course: VideoDetail }) {
  const [open, setOpen] = useState(false);
  const [empty, setEmpty] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLDivElement>(null);
  // nothing to offer (a reader of a course without subtitles): no menu button either
  useEffect(() => {
    const none = !list.current?.querySelector("button, a");
    if (none !== empty) setEmpty(none);
  });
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
  return (
    <div className={cx("video-subs-menu", open && "is-open", empty && "is-empty")} ref={box}>
      <button className="btn btn-small video-subs-menu-btn" onClick={() => setOpen(!open)} aria-expanded={open}
              data-testid="course-subtitles-menu">
        <Captions size={14} /> {t("Subtitles")} <ChevronDown size={14} />
      </button>
      <div className="video-subs-menu-list" ref={list}
           onClick={(e) => {
             // an action picked: the menu closes (its dialog, portalled to <body>, stays)
             if (e.currentTarget.contains(e.target as Node) && (e.target as HTMLElement).closest("button, a")) setOpen(false);
           }}>
        <CourseSubtitles course={course} />
      </div>
    </div>
  );
}

function ChapterList({ course, current, onPick, admin, canDrop, dragging, onFiles, onChanged }: {
  course: VideoDetail;
  current: number;
  onPick: (idx: number) => void;
  admin: boolean;
  canDrop: boolean;
  dragging: boolean;
  onFiles: (files: File[], chapter: number | null, label: string) => void;
  onChanged: () => void;
}) {
  const groups = byChapter(course.lessons, course.chapters.length);
  const probe = useProbe();
  const resume = resumeLesson(course);
  return (
    <section className="video-chapters" data-testid="video-chapters">
      <h2 className="row gap-s center-v"><ListVideo size={18} /> {t("Lessons")} <span className="muted">{course.lessons.length}</span></h2>
      {course.chapters.map((ch, i) => {
        const lessons = groups[i] ?? [];
        const target = dropChapter(ch);
        const label = target === null ? t("the course") : shownTitle(ch.title);
        const done = lessons.filter((x) => x.progress?.completed).length;
        const atts = course.attachments.filter((a) => a.chapter === i && target !== null);
        return (
          <DropZone key={i} enabled={canDrop} dragging={dragging} label={label} onFiles={(f) => onFiles(f, target, label)}
                    testid={`drop-chapter-${i}`}>
            <Chapter course={course} chapter={ch} lessons={lessons} done={done} current={current} resume={resume} onPick={onPick}
                     probe={probe} onChanged={onChanged} notes={admin && course.chapters.length > 1}>
              {atts.length > 0 && (
                <div className="video-chapter-files">
                  <AttachmentList course={course} items={atts} compact base={ch.folder} />
                </div>
              )}
            </Chapter>
          </DropZone>
        );
      })}
    </section>
  );
}

function Chapter({ course, chapter, lessons, done, current, resume, onPick, probe, notes, onChanged, children }: {
  course: VideoDetail;
  chapter: VideoChapter;
  lessons: VideoLesson[];
  done: number;
  current: number;
  /** 0.90: the lesson "Continue" starts (videoCourse.resumeLesson), marked "Continue here"; null = none */
  resume: number | null;
  onPick: (idx: number) => void;
  probe: ((m: string) => string) | null;
  /** the user's own notes and files of this chapter (a button opens them under the head) */
  notes?: boolean;
  onChanged: () => void;
  children?: ReactNode;
}) {
  const [open, setOpen] = useState(true);
  const [notesOpen, setNotesOpen] = useState(false);
  const [trashing, setTrashing] = useState<VideoLesson | null>(null);
  const hides = isInPlace(course.capabilities); // an in-place course: a lesson is hidden, its files stay
  const user = useUser();
  const run = useRun();
  const title = shownTitle(chapter.title) || (course.chapters.length > 1 ? t("Course start") : t("Lessons"));
  const tick = (x: VideoLesson) => run(() => api.post(`/videos/${course.id}/progress`, {
    lesson: x.idx, key: x.key, position: x.progress?.position ?? 0, completed: !x.progress?.completed,
  })).then((ok) => ok && onChanged());
  return (
    <div className="video-chapter">
      <div className="video-chapter-head row gap-s center-v">
        <button className="btn btn-ghost btn-small video-chapter-toggle grow" onClick={() => setOpen(!open)} aria-expanded={open}>
          {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
          <span className="grow ellipsis" title={title}>{title}</span>
          <span className="muted small">{done}/{lessons.length}</span>
        </button>
        {course.chapters.length > 1 && (
          <a className="icon-btn" href={m3uUrl(course.id, `chapter=${chapter.idx}`)} download title={t("This chapter in a player (M3U)")}
             aria-label={t("This chapter in a player (M3U)")}>
            <ExternalLink size={15} />
          </a>
        )}
        {notes && (
          <button className={cx("icon-btn", notesOpen && "is-on")} onClick={() => setNotesOpen(!notesOpen)} aria-expanded={notesOpen}
                  title={t("My notes and files: this chapter")} aria-label={t("My notes and files: this chapter")}
                  data-testid={`chapter-notes-${chapter.idx}`}>
            <NotebookPen size={15} />
          </button>
        )}
      </div>
      {notes && notesOpen && (
        <div className="video-chapter-notes" data-testid={`own-chapter-${chapter.idx}`}>
          <OwnBody target={{ kind: "video", id: course.id, chapter: chapter.folder }} />
        </div>
      )}
      {open && (
        <ol className="video-lessons">
          {lessons.map((x) => {
            const thumbs = effectiveCoverMode(course.cover_mode, course.cover_mode_default) === "frame";
            const odd = playable(x, probe) === "no";
            return (
              <li key={x.idx} className={cx("video-lesson", x.idx === current && "is-current")}>
                <button className="icon-btn video-tick" onClick={() => tick(x)} data-testid={`tick-${x.idx}`}
                        title={x.progress?.completed ? t("Watched (click: not watched)") : t("Mark as watched")}
                        aria-label={x.progress?.completed ? t("Watched (click: not watched)") : t("Mark as watched")}>
                  {x.progress?.completed ? <CircleCheck size={18} className="ok-text" /> : <Circle size={18} />}
                </button>
                <button className={cx("video-lesson-pick", thumbs && "has-thumb")} onClick={() => onPick(x.idx)} title={x.name}
                        data-testid={`lesson-${x.idx}`}>
                  {thumbs && <LessonThumb url={x.thumb_url ?? null} audio={!!x.audio_only} />}
                  <span className="video-lesson-title-text">{lessonTitle(x)}</span>
                  <span className="video-lesson-meta muted small">
                    {x.idx === resume && (
                      <span className="fmt fmt-resume" title={t("The player resumes here")} data-testid={`resume-${x.idx}`}>{t("Continue here")}</span>
                    )}
                    {!thumbs && x.audio_only && (
                      <span className="fmt" title={t("Audio only")} data-testid={`audio-only-${x.idx}`}><AudioLines size={11} /></span>
                    )}
                    {odd && <span className="fmt" title={t("This browser does not play {type} files.", { type: x.ext.replace(".", "").toUpperCase() })}>{x.ext.replace(".", "").toUpperCase()}</span>}
                    {x.subtitles.length > 0 && <span className="fmt" title={t("Subtitles")}>CC</span>}
                    {!x.subtitles.length && x.embedded?.text.length ? (
                      <span className="fmt" title={t("The video file holds subtitles: extract them with “Extract subtitles from the files”")}>SUB</span>
                    ) : null}
                    {x.duration_s ? clock(x.duration_s) : ""}
                  </span>
                  {x.progress && !x.progress.completed && x.duration_s > 0 && (
                    <span className="video-lesson-bar"><span style={{ width: `${Math.min(100, (x.progress.position / x.duration_s) * 100)}%` }} /></span>
                  )}
                </button>
                <LessonSubtitlesButton course={course} lesson={x} />
                {user.is_admin && course.is_folder && course.lessons.length > 1 && (
                  <button className="icon-btn video-lesson-trash" onClick={() => setTrashing(x)} data-testid={`trash-lesson-${x.idx}`}
                          title={hides ? t("Hide this lesson (its file stays in place)") : t("Move this lesson to the trash")}
                          aria-label={hides ? t("Hide this lesson (its file stays in place)") : t("Move this lesson to the trash")}>
                    {hides ? <EyeOff size={15} /> : <Trash2 size={15} />}
                  </button>
                )}
              </li>
            );
          })}
        </ol>
      )}
      {open && children}
      {trashing && (
        <Confirm title={hides ? t("Hide") : t("Move to trash")} confirmLabel={hides ? "Hide" : "Move to trash"} danger={!hides}
                 onClose={() => setTrashing(null)}
                 text={hides ? <p>{t(HIDE_NOTE)}</p> : <>
                   <p>{t("Move the lesson “{title}” to the trash?", { title: lessonTitle(trashing) })}</p>
                   <p className="small muted">
                     {trashing.subtitles.length
                       ? tn(trashing.subtitles.length, "Its video file and its subtitle file go; you can restore them into this course from the trash.",
                            "Its video file and its {n} subtitle files go; you can restore them into this course from the trash.")
                       : t("Its video file goes; you can restore it into this course from the trash.")}
                   </p>
                   <TrashNote />
                 </>}
                 onConfirm={async () => {
                   await api.post(`/videos/${course.id}/lessons/${trashing.idx}/trash`, { key: trashing.key });
                   onChanged();
                 }} />
      )}
    </div>
  );
}

function useProbe(): ((m: string) => string) | null {
  const [probe] = useState(() => {
    try {
      const el = document.createElement("video");
      return (m: string) => el.canPlayType(m);
    } catch {
      return null;
    }
  });
  return probe;
}

// --- attachments ---------------------------------------------------------------------------------------------------

function attachmentIcon(a: { kind: string; ext: string }) {
  if (a.kind === "pdf" || a.kind === "text" || [".doc", ".docx", ".odt", ".rtf", ".epub"].includes(a.ext)) return <FileText size={16} />;
  if (a.kind === "image") return <FileImage size={16} />;
  if (a.kind === "html") return <Globe size={16} />;
  if (a.kind === "zip" || [".rar", ".7z", ".tar", ".gz"].includes(a.ext)) return <FileArchive size={16} />;
  if ([".js", ".ts", ".py", ".java", ".cs", ".go", ".json", ".xml", ".yml", ".yaml", ".sql", ".sh", ".ipynb", ".css"].includes(a.ext)) return <FileCode size={16} />;
  return <File size={16} />;
}

function AttachmentList({ course, items, empty, compact, base }: {
  course: VideoDetail;
  items: VideoAttachment[];
  empty?: string;
  compact?: boolean;
  /** a chapter's folder: shown folders are relative to it ("Attachments", not "02 - Basics/Attachments") */
  base?: string;
}) {
  if (!items.length) return empty ? <div className="small muted video-empty">{empty}</div> : null;
  const rel = (folder: string) => (base && (folder === base || folder.startsWith(`${base}/`)) ? folder.slice(base.length + 1) : folder);
  return (
    <ul className={cx("video-files", compact && "is-compact")} data-testid="attachments">
      {items.map((a) => <AttachmentRow key={a.path} course={course} item={{ ...a, folder: rel(a.folder) }} />)}
    </ul>
  );
}

/** One of the course's original attachments: read only; the user's own files are in the own folder. */
function AttachmentRow({ course, item }: { course: VideoDetail; item: VideoAttachment }) {
  const [zipOpen, setZipOpen] = useState(false);
  const opens = item.kind !== "download" && item.kind !== "zip" && item.url;
  const name = (
    <>
      <span className="video-file-icon">{attachmentIcon(item)}</span>
      <span className="video-file-name">
        <span className="video-file-title">{item.name}</span>
        {item.folder && <span className="small muted ellipsis">{item.folder}</span>}
      </span>
    </>
  );
  return (
    <li className="video-file" data-testid="attachment" data-path={item.path}>
      <div className="video-file-row">
        {opens ? (
          <a className="video-file-main" href={item.url!} target="_blank" rel="noopener noreferrer" title={t("Open in a new tab")}>{name}</a>
        ) : item.kind === "zip" ? (
          <button className="video-file-main" onClick={() => setZipOpen(!zipOpen)} aria-expanded={zipOpen} title={t("Show what is inside")}
                  data-testid="zip-toggle">{name}</button>
        ) : (
          <a className="video-file-main" href={item.download_url ?? undefined} download title={t("Download")}>{name}</a>
        )}
        <span className="small muted video-file-size">{bytes(item.size)}</span>
        {item.download_url && (
          <a className="icon-btn" href={item.download_url} download title={t("Download")} aria-label={t("Download")}><Download size={15} /></a>
        )}
      </div>
      {zipOpen && item.url && <ZipMembers course={course} item={item} />}
    </li>
  );
}

function ZipMembers({ course, item }: { course: VideoDetail; item: VideoAttachment }) {
  const { data, isLoading } = useQuery({
    queryKey: ["video-zip", course.id, item.path, item.size],
    queryFn: () => api.get<ZipListing>(`/videos/${course.id}/zip?path=${encodeURIComponent(item.path)}`),
  });
  if (isLoading) return <div className="small muted video-zip"><LoaderCircle size={14} className="spin" /> {t("Loading…")}</div>;
  if (!data) return null;
  if (data.error) return <div className="small warn-text video-zip">{t("This ZIP cannot be read.")}</div>;
  const files = data.members.filter((m) => !m.dir);
  return (
    <div className="video-zip" data-testid="zip-members">
      <div className="small muted">{tn(data.total, "{n} entry in the ZIP", "{n} entries in the ZIP")}{data.truncated ? ` · ${t("the first {n} are listed", { n: data.members.length })}` : ""}</div>
      <ul>
        {files.map((m) => {
          const url = `${item.url}?member=${encodeURIComponent(m.name)}`;
          const blocked = !m.safe || m.encrypted;
          const opens = !blocked && m.kind !== "download" && m.kind !== "zip" && m.kind !== "dir";
          return (
            <li key={m.name} className="video-zip-row" data-testid="zip-member">
              <span className="video-file-icon">{attachmentIcon({ kind: m.kind, ext: m.name.slice(m.name.lastIndexOf(".")).toLowerCase() })}</span>
              {opens ? (
                <a className="grow ellipsis" href={url} target="_blank" rel="noopener noreferrer" title={m.name}>{m.name}</a>
              ) : (
                <span className="grow ellipsis" title={m.name}>{m.name}</span>
              )}
              <span className="small muted">{bytes(m.size)}</span>
              {!blocked && (
                <a className="icon-btn" href={`${url}&download=1`} download title={t("Download")} aria-label={t("Download")}><Download size={14} /></a>
              )}
              {m.encrypted && <span className="small muted">{t("password")}</span>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

// --- drag and drop, uploads -----------------------------------------------------------------------------------------

/** True while files (or an attachment row) are dragged over the page: every drop zone shows itself then. Files dropped
 *  outside a zone are ignored (the browser would open them and leave the page). */
function useDragActive(enabled: boolean): boolean {
  const [active, setActive] = useState(false);
  const depth = useRef(0);
  useEffect(() => {
    if (!enabled) return;
    const ours = (e: DragEvent) => {
      const types = Array.from(e.dataTransfer?.types ?? []);
      return types.includes("Files");
    };
    const enter = (e: DragEvent) => {
      if (!ours(e)) return;
      depth.current += 1;
      setActive(true);
    };
    const leave = (e: DragEvent) => {
      if (!ours(e)) return;
      depth.current = Math.max(0, depth.current - 1);
      if (!depth.current) setActive(false);
    };
    const over = (e: DragEvent) => {
      if (ours(e)) e.preventDefault();
    };
    const end = () => {
      depth.current = 0;
      setActive(false);
    };
    const drop = (e: DragEvent) => {
      if (ours(e)) e.preventDefault();
      end();
    };
    window.addEventListener("dragenter", enter);
    window.addEventListener("dragleave", leave);
    window.addEventListener("dragover", over);
    window.addEventListener("drop", drop);
    window.addEventListener("dragend", end);
    return () => {
      window.removeEventListener("dragenter", enter);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("dragover", over);
      window.removeEventListener("drop", drop);
      window.removeEventListener("dragend", end);
    };
  }, [enabled]);
  return enabled && active;
}

async function filesOf(dt: DataTransfer): Promise<File[]> {
  const entries = Array.from(dt.items ?? [])
    .map((i) => (typeof i.webkitGetAsEntry === "function" ? i.webkitGetAsEntry() : null))
    .filter((e): e is FileSystemEntry => !!e);
  if (!entries.length) return Array.from(dt.files ?? []).filter((f) => !f.name.startsWith("."));
  const out: File[] = [];
  const walk = async (entry: FileSystemEntry): Promise<void> => {
    if (entry.name.startsWith(".")) return;
    if (entry.isFile) out.push(await new Promise<File>((ok, fail) => (entry as FileSystemFileEntry).file(ok, fail)));
    else if (entry.isDirectory) {
      const reader = (entry as FileSystemDirectoryEntry).createReader();
      for (;;) {
        const batch = await new Promise<FileSystemEntry[]>((ok, fail) => reader.readEntries(ok, fail));
        if (!batch.length) break;
        for (const child of batch) await walk(child);
      }
    }
  };
  for (const e of entries) await walk(e);
  return out;
}

function DropZone({ enabled, dragging, label, onFiles, testid, children }: {
  enabled: boolean;
  dragging: boolean;
  label: string;
  onFiles: (files: File[]) => void;
  testid?: string;
  children: ReactNode;
}) {
  const [over, setOver] = useState(false);
  const depth = useRef(0);
  if (!enabled) return <div className="drop-zone">{children}</div>;
  return (
    <div
      className={cx("drop-zone", dragging && "drop-ready", over && "is-over")}
      data-testid={testid}
      onDragEnter={(e) => {
        e.preventDefault();
        depth.current += 1;
        setOver(true);
      }}
      onDragOver={(e) => {
        e.preventDefault();
        e.stopPropagation();
        e.dataTransfer.dropEffect = "copy";
      }}
      onDragLeave={() => {
        depth.current = Math.max(0, depth.current - 1);
        if (!depth.current) setOver(false);
      }}
      onDrop={async (e) => {
        e.preventDefault();
        depth.current = 0;
        setOver(false);
        const files = await filesOf(e.dataTransfer);
        if (files.length) onFiles(files);
      }}
    >
      {children}
      {dragging && (
        <div className="drop-zone-hint" aria-hidden="true">
          <Upload size={18} /> {over ? t("Drop to add to {target}", { target: label }) : t("Drop here: {target}", { target: label })}
        </div>
      )}
    </div>
  );
}

interface UploadJob {
  key: number;
  file: File;
  /** the chapter's folder; null = the course */
  chapter: string | null;
  target: string;
  progress: number;
  done?: string; // the name it got on the server
  error?: string;
}

function useUploads(courseId: number, onDone: () => void) {
  const toast = useToast();
  const { data: auth } = useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status"), staleTime: 60_000 });
  const [jobs, setJobs] = useState<UploadJob[]>([]);
  const queue = useRef<UploadJob[]>([]);
  const running = useRef(false);
  const counter = useRef(0);
  const set = (key: number, patch: Partial<UploadJob>) => setJobs((all) => all.map((j) => (j.key === key ? { ...j, ...patch } : j)));
  const pump = useCallback(async () => {
    if (running.current) return;
    running.current = true;
    try {
      for (let job = queue.current.shift(); job; job = queue.current.shift()) {
        const tooBig = tooBigToUpload(job.file, auth?.max_upload_gb);
        if (tooBig) {
          set(job.key, { error: t("Too big: {size}", { size: tooBig }) });
          continue;
        }
        try {
          const chapter = job.chapter === null ? "" : `&chapter=${encodeURIComponent(job.chapter)}`;
          const res = (await uploadFile(
            `/api/own/video/${courseId}/upload?name=${encodeURIComponent(job.file.name)}${chapter}&mtime=${job.file.lastModified / 1000}`,
            job.file, (p) => set(job.key, { progress: p }))) as { name?: string };
          set(job.key, { progress: 1, done: res.name ?? job.file.name });
          onDone();
        } catch (err) {
          set(job.key, { error: err instanceof Error ? err.message : t("Error") });
        }
      }
    } finally {
      running.current = false;
    }
  }, [auth?.max_upload_gb, courseId, onDone]);
  const add = useCallback((files: File[], chapter: string | null, target: string) => {
    const added = files.map((file) => ({ key: ++counter.current, file, chapter, target, progress: 0 }));
    queue.current.push(...added);
    setJobs((all) => [...all, ...added]);
    toast(tn(files.length, "Uploading {n} file to {target}", "Uploading {n} files to {target}").replace("{target}", target), "info");
    void pump();
  }, [pump, toast]);
  const clear = () => setJobs((all) => all.filter((j) => !j.done && !j.error));
  return { jobs, add, clear };
}

function UploadDock({ uploads }: { uploads: ReturnType<typeof useUploads> }) {
  if (!uploads.jobs.length) return null;
  const busy = uploads.jobs.some((j) => !j.done && !j.error);
  return (
    <div className="upload-dock" data-testid="upload-dock" role="status">
      <div className="row gap-s center-v">
        <strong className="grow">{busy ? t("Uploading attachments…") : t("Attachments uploaded")}</strong>
        {!busy && <button className="icon-btn" onClick={uploads.clear} aria-label={t("Close")} title={t("Close")}><X size={16} /></button>}
      </div>
      <ul>
        {uploads.jobs.map((j) => (
          <li key={j.key} className="upload-row" data-testid="upload-row">
            <span className="upload-row-icon">
              {j.error ? <CircleAlert size={14} className="warn-text" /> : j.done ? <CircleCheck size={14} className="ok-text" /> : <LoaderCircle size={14} className="spin" />}
            </span>
            <span className="grow upload-row-text">
              <span className="ellipsis" title={j.file.name}>{j.done && j.done !== j.file.name ? `${j.file.name} → ${j.done}` : j.file.name}</span>
              <span className="small muted ellipsis">{j.error ?? `${t("to {target}", { target: j.target })} · ${bytes(j.file.size)}`}</span>
              {!j.done && !j.error && <span className="upload-bar"><span style={{ width: `${Math.round(j.progress * 100)}%` }} /></span>}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

// --- links to books ----------------------------------------------------------------------------------------------

function BookLinks({ course }: { course: VideoDetail }) {
  const aiCap = useCapability("ai");
  const user = useUser();
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const pickAi = useAiProvider();
  const [picking, setPicking] = useState(false);
  const linked = course.books ?? [];
  const suggested = course.book_suggestions ?? [];
  if (!linked.length && !user.is_admin) return null;
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["video", course.id] });
    qc.invalidateQueries({ queryKey: ["book-videos"] });
    qc.invalidateQueries({ queryKey: ["video-suggestions"] });
  };
  const set = async (bookId: number, yes: boolean, source?: string) => {
    if (await run(() => api.post(yes ? "/video-links" : "/video-links/reject",
                                 { book_id: bookId, course_id: course.id, ...(source ? { source } : {}) }))) refresh();
  };
  const askAi = async () => {
    const provider = await pickAi();
    if (!provider) return;
    if (await run(() => api.post(`/videos/${course.id}/link-ai?provider=${encodeURIComponent(provider)}`))) {
      toast(t("Asked the AI; its suggestion appears here when it answers"), "success");
    }
  };
  return (
    <section className="audio-links" data-testid="video-books">
      <LinkedBooks books={linked} />
      {user.is_admin && linked.map((b) => (
        <button key={`un-${b.id}`} className="btn btn-ghost btn-small" onClick={() => set(b.id, false)}>
          <X size={14} /> {t("Unlink “{title}”", { title: b.title })}
        </button>
      ))}
      {user.is_admin && suggested.map((s) => (
        <div key={s.book_id} className="row gap-s wrap center-v audio-suggestion" data-testid="book-suggestion">
          <span className="grow small">
            {t("Book?")} <Link to={`/comic/${s.book.id}`}>{s.book.title}</Link>
            {s.book.author ? ` (${s.book.author})` : ""} <span className="muted">· {sourceLabel(s.source)}{s.note ? ` — ${s.note}` : ""}</span>
          </span>
          <button className="btn btn-small btn-primary" onClick={() => set(s.book_id, true, s.source)}><Check size={14} /> {t("Link")}</button>
          <button className="btn btn-small" onClick={() => set(s.book_id, false)}><X size={14} /> {t("Not this one")}</button>
        </div>
      ))}
      {user.is_admin && !course.is_dump && (
        <div className="row gap-s wrap">
          <button className="btn btn-small" onClick={() => setPicking(true)}><Link2 size={14} /> {t("Link a book")}</button>
          {aiCap.show && (<button className="btn btn-small" onClick={askAi} disabled={aiCap.disabled} title={aiCap.hint || undefined}><Sparkles size={14} /> {t("Find the book with AI")}</button>)}
        </div>
      )}
      {picking && (
        <PickDialog<LinkedBook>
          title={t("Link a book")}
          url={(q) => `/videos/${course.id}/book-candidates?q=${encodeURIComponent(q)}`}
          queryKey={["video-book-candidates", course.id]}
          label={(b) => `${b.title}${b.author ? ` — ${b.author}` : ""} · ${b.file_ext.replace(/^\./, "").toUpperCase()}`}
          onPick={async (b) => {
            await set(b.id, true);
            setPicking(false);
          }}
          onClose={() => setPicking(false)}
        />
      )}
    </section>
  );
}

/** a lesson's frame thumbnail in the chapter list; a neutral box while it is not made yet (or the
 *  file could not be read), so the list stays aligned. Only in "Generate 1 frame" mode (the caller decides). */
function LessonThumb({ url, audio }: { url: string | null; audio?: boolean }) {
  const [failed, setFailed] = useState<string | null>(null);
  const ok = url && failed !== url;
  if (audio) {
    // 0.90: no picture to take a frame from: an audio mark instead of the broken-thumbnail placeholder
    return (
      <span className="video-lesson-thumb is-audio" title={t("Audio only")} data-testid="lesson-thumb-audio">
        <AudioLines size={18} />
      </span>
    );
  }
  return (
    <span className="video-lesson-thumb" aria-hidden="true">
      {ok ? <img src={url} alt="" loading="lazy" decoding="async" draggable={false} onError={() => setFailed(url)} data-testid="lesson-thumb" />
          : <Clapperboard size={16} />}
    </span>
  );
}
