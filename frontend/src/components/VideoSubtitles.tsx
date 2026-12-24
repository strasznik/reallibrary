// subtitles of video lessons made by the local Whisper server (backend services/video_subtitles.py).
// On the course page: "Generate subtitles for the whole course" (admins), "Download course subtitles (ZIP)" (everyone,
// when a lesson has subtitles), the running job's progress line (admins), and per lesson a subtitles dialog: its
// subtitle files as SRT downloads and (admins) "Generate subtitles" with "Overwrite existing". Only files the app made
// are ever overwritten; the user's own subtitle files stay (the server decides). Both
// "Generate" dialogs ask for the language every time (a select with "Automatic (detect the language)" and the common
// languages, preselected with the course's language, else the admin default, else automatic) and send it with the
// request (also "Extract subtitles from the files": untagged streams); "Remember for this course" saves it as the
// course's language. Nothing makes subtitles on its own. "Find on YouTube and download subtitles"
// (components/VideoYoutube.tsx) in the lesson dialog and as the course button "Subtitles from YouTube"; YouTube's
// automatic captions are labelled "YT auto". 0.90: "Use the best available source" (per lesson the cheapest
// first: the file's own subtitles, the author's subtitles on YouTube for a confirmed video, Whisper; the sources are
// listed by cost) and "Stop" on the running job (components/StopJobButton.tsx).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Captions, Download, FileInput, LoaderCircle, MonitorPlay } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { api, serverText, type SubtitleJob, type VideoDetail, type VideoLesson } from "../api";
import { useUser } from "../App";
import { t } from "../i18n";
import { useCapability } from "./useCapability";
import { lessonTitle } from "../videoCourse";
import { jobMessage } from "../jobMessages";
import { languageLabel } from "../util";
import {
  AUTO_LANGUAGE, embeddedKind, hasSubtitlesFor, jobShare, languageChoices, lessonsToDo, lessonsWithSubtitles,
  preselectLanguage, subtitleLabel,
} from "../videoSubtitles";
import Modal from "./Modal";
import StopJobButton from "./StopJobButton";
import { useRun } from "./Toast";
import { CourseYoutubeDialog, LessonYoutube } from "./VideoYoutube";
import { trackName, YT_ALL } from "../videoYoutube";

type JobState = { active: SubtitleJob | null; last: SubtitleJob | null };

/** The course's subtitle job (admins): polled every 3 s while one waits or runs; the course is read again when it ends. */
export function useSubtitleJob(course: VideoDetail) {
  const user = useUser();
  const qc = useQueryClient();
  const query = useQuery({
    queryKey: ["video-subtitle-job", course.id],
    queryFn: () => api.get<JobState>(`/videos/${course.id}/subtitles/job`),
    enabled: !!user.is_admin,
    refetchInterval: (q) => (q.state.data?.active ? 3000 : false),
  });
  const wasActive = useRef<number | null>(null);
  const active = query.data?.active ?? null;
  const progress = active?.progress ?? 0;
  useEffect(() => {
    // a lesson finished or the job ended: the course's subtitle lists changed on disk
    if (wasActive.current !== null) qc.invalidateQueries({ queryKey: ["video", course.id] });
    wasActive.current = active ? active.id : null;
  }, [active?.id, progress, qc, course.id]); // eslint-disable-line react-hooks/exhaustive-deps
  return query;
}

/** The language the dialog asks for: preselected with the course's language, else the admin default, else automatic. */
export function useLanguageChoice(course: VideoDetail) {
  const [lang, setLang] = useState(() => preselectLanguage(course.subtitle_language, course.whisper?.default_language));
  const [remember, setRemember] = useState(false);
  return { lang, setLang, remember, setRemember };
}

type LanguageChoiceState = ReturnType<typeof useLanguageChoice>;

/** The required language select of both "Generate subtitles" dialogs, with "Remember for this course". ``allowAll``
 * (YouTube): "All available" = every language the author uploaded (never remembered). */
export function LanguageChoice({ choice, testid, allowAll }: { choice: LanguageChoiceState; testid: string; allowAll?: boolean }) {
  const { lang, setLang, remember, setRemember } = choice;
  return (
    <div className="video-subtitle-language">
      <label className="field"><span>{t("Language of the video")}</span>
        <select value={lang} onChange={(e) => setLang(e.target.value)} required data-testid={`${testid}-language`}>
          <option value={AUTO_LANGUAGE}>{t("Automatic (detect the language)")}</option>
          {allowAll && <option value={YT_ALL}>{t("All available")}</option>}
          {languageChoices(lang === YT_ALL ? AUTO_LANGUAGE : lang).map((code) => <option key={code} value={code}>{languageLabel(code)}</option>)}
        </select>
      </label>
      {(!allowAll || lang !== YT_ALL) && <label className="check small">
        <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} data-testid={`${testid}-remember`} />{" "}
        {t("Remember for this course")}
      </label>}
    </div>
  );
}

/** "Generate subtitles" for some lessons or the whole course; null lessons = the whole course. ``language``: the
 * dialog's choice ("auto" or a code), also for "Extract subtitles from the files" (untagged streams). */
function useGenerate(course: VideoDetail) {
  const run = useRun();
  const qc = useQueryClient();
  return (lessons: VideoLesson[] | null, overwrite: boolean, mode: SubtitleMode = "auto",
          choice?: { lang: string; remember: boolean }) =>
    run(() => api.post(`/videos/${course.id}/subtitles/generate`, {
      lessons: lessons ? lessons.map((x) => ({ idx: x.idx, key: x.key })) : null, overwrite, mode,
      ...(choice ? { language: choice.lang, remember: choice.remember } : {}),
    }), mode === "extract" ? t("Subtitles are being extracted from the files in the background") : t("Subtitles are being made in the background")).then((ok) => {
      qc.invalidateQueries({ queryKey: ["video-subtitle-job", course.id] });
      if (ok && choice?.remember) qc.invalidateQueries({ queryKey: ["video", course.id] });
      return ok;
    });
}

type SubtitleMode = "auto" | "extract" | "best";

/** 0.90: where the subtitles come from. "best" goes through the sources per lesson, the cheapest first (the
 * list below the select, by cost); "auto" skips YouTube. */
function SourceChoice({ course, mode, setMode, testid }: {
  course: VideoDetail; mode: SubtitleMode; setMode: (m: SubtitleMode) => void; testid: string;
}) {
  return (
    <div className="video-subtitle-source">
      <label className="field"><span>{t("Source")}</span>
        <select value={mode} onChange={(e) => setMode(e.target.value as SubtitleMode)} data-testid={`${testid}-source`}>
          <option value="best">{t("Use the best available source")}</option>
          <option value="auto">{t("Subtitles in the file, else Whisper (no YouTube)")}</option>
        </select>
      </label>
      <ol className="small muted" data-testid={`${testid}-costs`}>
        <li>{t("Subtitles inside the video file: instant")}</li>
        {mode === "best" && (
          <li>{course.youtube?.available
            ? t("The author's subtitles on YouTube, for lessons whose YouTube video you confirmed: seconds")
            : t("The author's subtitles on YouTube: not available here (yt-dlp is missing)")}</li>
        )}
        <li>{t("Whisper on your server: about as long as the lesson")}</li>
      </ol>
    </div>
  );
}

/** Start allowed: ffmpeg always; Whisper set up unless the best source is asked for (it may need no Whisper). */
function canStart(course: VideoDetail, mode: SubtitleMode) {
  return mode === "best" ? !!course.whisper?.ffmpeg : ready(course);
}

function SetupHint({ course }: { course: VideoDetail }) {
  if (!course.whisper) return null;
  if (!course.whisper.configured) {
    return (
      <div className="alert alert-warn small">
        {t("Whisper is not set up.")} <Link to="/admin/libraries#whisper">{t("Set it up in Admin → Libraries → Subtitles (Whisper).")}</Link>
      </div>
    );
  }
  if (!course.whisper.ffmpeg) return <div className="alert alert-warn small">{t("ffmpeg is not installed: subtitles cannot be made")}</div>;
  return null;
}

function ready(course: VideoDetail) {
  return !!course.whisper?.configured && !!course.whisper?.ffmpeg;
}

/** The course page's buttons: the whole course (admins) and the ZIP of every lesson's subtitles (everyone). */
export function CourseSubtitles({ course }: { course: VideoDetail }) {
  const user = useUser();
  const subCap = useCapability("subtitles");
  const [open, setOpen] = useState(false);
  const [extractOpen, setExtractOpen] = useState(false);
  const [ytOpen, setYtOpen] = useState(false);
  const withSubs = lessonsWithSubtitles(course.lessons);
  const { data } = useSubtitleJob(course);
  const busy = !!data?.active;
  return (
    <>
      {user.is_admin && course.lessons.length > 0 && !!course.whisper?.ffmpeg && (
        <button className="btn btn-small" onClick={() => setExtractOpen(true)} disabled={busy} data-testid="course-extract-subtitles"
                title={t("Text subtitles inside the video files become SRT files next to them (no Whisper, fast)")}>
          <FileInput size={14} /> {t("Extract subtitles from the files")}
        </button>
      )}
      {user.is_admin && course.lessons.length > 0 && subCap.show && (
        <button className="btn btn-small" onClick={() => setOpen(true)} disabled={busy || subCap.disabled} data-testid="course-subtitles"
                title={subCap.hint || t("Subtitles of every lesson from your local Whisper server")}>
          <Captions size={14} /> {t("Generate subtitles for the whole course")}
        </button>
      )}
      {user.is_admin && course.lessons.length > 0 && !!course.youtube?.available && (
        <button className="btn btn-small" onClick={() => setYtOpen(true)} disabled={busy} data-testid="course-youtube"
                title={t("Find the lessons on YouTube and download their subtitles")}>
          <MonitorPlay size={14} /> {t("Subtitles from YouTube")}
        </button>
      )}
      {withSubs > 0 && course.subtitles_zip_url && (
        <a className="btn btn-small" href={course.subtitles_zip_url} download data-testid="course-subtitles-zip">
          <Download size={14} /> {t("Download course subtitles (ZIP)")}
        </a>
      )}
      {open && <GenerateCourseDialog course={course} onClose={() => setOpen(false)} />}
      {extractOpen && <ExtractDialog course={course} onClose={() => setExtractOpen(false)} />}
      {ytOpen && <CourseYoutubeDialog course={course} onClose={() => setYtOpen(false)} />}
    </>
  );
}

function GenerateCourseDialog({ course, onClose }: { course: VideoDetail; onClose: () => void }) {
  const generate = useGenerate(course);
  const [overwrite, setOverwrite] = useState(false);
  const [mode, setMode] = useState<SubtitleMode>("best");
  const choice = useLanguageChoice(course);
  const todo = lessonsToDo(course.lessons, choice.lang, overwrite);
  return (
    <Modal title={t("Generate subtitles for the whole course")} onClose={onClose} footer={
      <>
        <button className="btn" onClick={onClose}>{t("Cancel")}</button>
        <button className="btn btn-primary" disabled={!canStart(course, mode) || todo === 0} data-testid="course-subtitles-start"
                onClick={async () => { if (await generate(null, overwrite, mode, choice)) onClose(); }}>{t("Start")}</button>
      </>
    }>
      <SetupHint course={course} />
      <p>{t("Your local Whisper server listens to the lessons one by one and writes an SRT file next to each video. A 10-minute lesson takes about 10 minutes.")}</p>
      <SourceChoice course={course} mode={mode} setMode={setMode} testid="course-subtitles" />
      <LanguageChoice choice={choice} testid="course-subtitles" />
      <p className="small muted" data-testid="course-subtitles-todo">{t("Lessons to do: {n} of {total}", { n: todo, total: course.lessons.length })}</p>
      <label className="check">
        <input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} data-testid="subtitles-overwrite" />{" "}
        {t("Overwrite existing")}
      </label>
      <p className="small muted">{t("Only subtitle files made here are overwritten; your own subtitle files always stay.")}</p>
    </Modal>
  );
}

/** "Extract subtitles from the files": the same language choice; a stream without a language tag
 * gets the chosen language ("Automatic" = "und"), tagged streams keep their tag. Lessons with subtitles in the chosen
 * language (automatic: any subtitles) are skipped unless "Overwrite existing". */
function ExtractDialog({ course, onClose }: { course: VideoDetail; onClose: () => void }) {
  const generate = useGenerate(course);
  const [overwrite, setOverwrite] = useState(false);
  const choice = useLanguageChoice(course);
  const todo = lessonsToDo(course.lessons, choice.lang, overwrite);
  return (
    <Modal title={t("Extract subtitles from the files")} onClose={onClose} footer={
      <>
        <button className="btn" onClick={onClose}>{t("Cancel")}</button>
        <button className="btn btn-primary" disabled={!course.whisper?.ffmpeg || todo === 0} data-testid="extract-subtitles-start"
                onClick={async () => { if (await generate(null, overwrite, "extract", choice)) onClose(); }}>{t("Start")}</button>
      </>
    }>
      <p>{t("Text subtitles inside the video files become SRT files next to them (no Whisper, fast)")}</p>
      <p className="small muted">{t("Subtitles without a language tag get the language chosen here (automatic: “und”); tagged ones keep their own.")}</p>
      <LanguageChoice choice={choice} testid="extract-subtitles" />
      <p className="small muted" data-testid="extract-subtitles-todo">{t("Lessons to do: {n} of {total}", { n: todo, total: course.lessons.length })}</p>
      <label className="check">
        <input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} data-testid="extract-subtitles-overwrite" />{" "}
        {t("Overwrite existing")}
      </label>
      <p className="small muted">{t("Only subtitle files made here are overwritten; your own subtitle files always stay.")}</p>
    </Modal>
  );
}

/** The running (or just finished) subtitle job of the course, for admins. */
export function SubtitleJobLine({ course }: { course: VideoDetail }) {
  const { data } = useSubtitleJob(course);
  const job = data?.active;
  const qc = useQueryClient();
  if (!job) return null;
  const share = jobShare(job);
  return (
    <div className="video-subtitle-job small" data-testid="subtitle-job">
      <div className="row gap-s center-v">
        <LoaderCircle size={14} className="spin" />
        <span className="grow">
          {job.status === "queued"
            ? (job.type === "video_youtube_subs" ? t("YouTube subtitles: waiting for their turn…") : t("Subtitles: waiting for the Whisper lane…"))
            : job.message ? jobMessage(job.message, t, serverText) : t("Making subtitles…")}
        </span>
        {job.total > 0 && <span className="muted">{job.progress}/{job.total}</span>}
        <StopJobButton jobId={job.id} stopping={job.stop_requested}
                       onStopped={() => qc.invalidateQueries({ queryKey: ["video-subtitle-job", course.id] })} />
      </div>
      {share !== null && <div className="progress-line"><div style={{ width: `${share * 100}%` }} /></div>}
    </div>
  );
}

/** The lesson row's subtitles button: shown to admins always, to others when the lesson has subtitles. */
export function LessonSubtitlesButton({ course, lesson }: { course: VideoDetail; lesson: VideoLesson }) {
  const user = useUser();
  const [open, setOpen] = useState(false);
  if (!user.is_admin && !lesson.subtitles.length) return null;
  return (
    <>
      <button className="icon-btn video-lesson-subs" onClick={() => setOpen(true)} data-testid={`lesson-subs-${lesson.idx}`}
              title={t("Subtitles")} aria-label={t("Subtitles")}>
        <Captions size={15} />
      </button>
      {open && <LessonSubtitlesDialog course={course} lesson={lesson} onClose={() => setOpen(false)} />}
    </>
  );
}

/** How the app made a subtitle file (the lesson dialog's list, admins). */
function sourceText(source: string | null | undefined): string {
  if (source === "embedded") return t("extracted from the file");
  if (source === "youtube") return t("from YouTube (the author's)");
  if (source === "youtube_auto") return t("YouTube's automatic captions (YT auto)");
  if (source === "youtube_translated") return t("YouTube's machine translation (YT translation)");
  return t("made by Whisper");
}

function LessonSubtitlesDialog({ course, lesson, onClose }: { course: VideoDetail; lesson: VideoLesson; onClose: () => void }) {
  const subCap = useCapability("subtitles");
  const user = useUser();
  const generate = useGenerate(course);
  const { data } = useSubtitleJob(course);
  const [overwrite, setOverwrite] = useState(false);
  const [mode, setMode] = useState<SubtitleMode>("best");
  const choice = useLanguageChoice(course);
  const has = hasSubtitlesFor(lesson.subtitles, choice.lang);
  return (
    <Modal title={t("Subtitles: {title}", { title: lessonTitle(lesson) })} onClose={onClose}>
      {lesson.subtitles.length ? (
        <ul className="video-files is-compact" data-testid="lesson-subtitle-files">
          {lesson.subtitles.map((s) => (
            <li key={s.n} className="video-file">
              <div className="video-file-row">
                <span className="fmt">{trackName(subtitleLabel(s.lang, "CC"), s, t("YT translation"))}</span>
                <span className="video-file-name"><span className="video-file-title">{s.name || subtitleLabel(s.lang, t("Subtitles"))}</span>
                  {s.generated && <span className="small muted">{sourceText(s.source)}</span>}</span>
                {s.srt_url && (
                  <a className="btn btn-small" href={s.srt_url} download data-testid="subtitle-srt">
                    <Download size={14} /> SRT
                  </a>
                )}
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <p className="small muted">{t("This lesson has no subtitles yet.")}</p>
      )}
      {embeddedKind(lesson.embedded) === "text" && (
        <p className="small" data-testid="lesson-embedded">{t("The video file holds subtitles: {list}", { list: lesson.embedded!.text.map((l) => subtitleLabel(l, "?")).join(", ") })}</p>
      )}
      {embeddedKind(lesson.embedded) === "bitmap" && (
        <p className="small warn-text" data-testid="lesson-embedded">{t("Picture subtitles in the file: their text cannot be extracted (Whisper listens instead)")}</p>
      )}
      {user.is_admin && !!course.youtube?.available && <LessonYoutube course={course} lesson={lesson} busy={!!data?.active} />}
      {user.is_admin && (
        <div className="video-subtitle-make">
          <SetupHint course={course} />
          <SourceChoice course={course} mode={mode} setMode={setMode} testid="lesson-subtitles" />
          <LanguageChoice choice={choice} testid="lesson-subtitles" />
          <label className="check">
            <input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} data-testid="lesson-subtitles-overwrite" />{" "}
            {t("Overwrite existing")}
          </label>
          {has && !overwrite && <p className="small muted">{t("This lesson has subtitles in this language already: tick “Overwrite existing” to make them again.")}</p>}
          <p className="small muted">{t("Only subtitle files made here are overwritten; your own subtitle files always stay.")}</p>
          <button className="btn btn-primary" disabled={subCap.disabled || !canStart(course, mode) || !!data?.active || (has && !overwrite)}
                  title={subCap.hint || undefined} data-testid="lesson-subtitles-start"
                  onClick={async () => { if (await generate([lesson], overwrite, mode, choice)) onClose(); }}>
            <Captions size={14} /> {t("Generate subtitles")}
          </button>
          {data?.active && <p className="small muted">{t("Subtitles of this course are being made already: wait for that job to finish")}</p>}
        </div>
      )}
    </Modal>
  );
}
