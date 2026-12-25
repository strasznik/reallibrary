// "Find on YouTube and download subtitles" for video lessons (backend services/video_youtube.py,
// api/video_youtube.py). The lesson dialog's "YouTube" part and the course dialog "Subtitles from YouTube". A lesson
// whose file name holds a YouTube id is checked by the video's length; the others are searched by the course and
// lesson titles - only when the user presses "Find on YouTube" (nothing goes to YouTube before). Up to 5 hits with
// thumbnail, channel and length; the one within 2 s of the file is preselected; nothing is downloaded or remembered
// until the user confirms ("Download"). The chosen video is remembered per lesson (changeable, clearable). The
// author's subtitles first, YouTube's automatic captions as the fallback (labelled "YT auto").
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, ExternalLink, LoaderCircle, Search, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, type VideoDetail, type VideoLesson } from "../api";
import { t } from "../i18n";
import { lessonTitle } from "../videoCourse";
import { clock } from "../util";
import {
  chooseHit, closeLength, declineBody, downloadRows, initialRow, lengthText, matchHit, needsLookup, requestLanguage, rowAfterLookup,
  YT_ALL, type YtHit, type YtLesson, type YtLookup, type YtRow,
} from "../videoYoutube";
import Modal from "./Modal";
import SelectAll from "./SelectAll";
import { useRun, useToast } from "./Toast";
import { LanguageChoice, useLanguageChoice } from "./VideoSubtitles";

type YtState = { available: boolean; version: string | null; lessons: YtLesson[]; busy: boolean };

function useYoutubeState(course: VideoDetail) {
  return useQuery({
    queryKey: ["video-youtube", course.id, course.stamp],
    queryFn: () => api.get<YtState>(`/videos/${course.id}/youtube`),
  });
}

function lookup(course: VideoDetail, lesson: { idx: number; key: string }, query?: string) {
  return api.post<YtLookup>(`/videos/${course.id}/youtube/lookup`, { idx: lesson.idx, key: lesson.key, query: query || null });
}

const STATE_TEXT: Record<YtRow["state"], string> = {
  remembered: "Chosen before",
  declined: "No YouTube video (your choice)",
  name: "Id from the file name",
  found: "Best search hit (length matches)",
  picked: "Your choice",
  unsure: "Check the hits: none has the file's length",
  nothing: "Nothing found",
  error: "Error",
  new: "Not searched yet",
};

/** One YouTube video: thumbnail, title (opens YouTube), channel, length and how far it is from the file's. */
function HitCard({ hit, badge }: { hit: YtHit; badge?: string }) {
  const close = closeLength(hit.diff_s);
  return (
    <div className="yt-hit" data-testid="yt-hit">
      {hit.thumbnail && <img className="yt-thumb" src={hit.thumbnail} alt="" loading="lazy" referrerPolicy="no-referrer"
                                onError={(e) => { e.currentTarget.style.visibility = "hidden"; }} />}
      <div className="yt-hit-text">
        <a className="yt-hit-title" href={hit.url || `https://www.youtube.com/watch?v=${hit.id}`} target="_blank" rel="noreferrer noopener">
          {hit.title || hit.id} <ExternalLink size={12} />
        </a>
        <span className="small muted">
          {[hit.channel, lengthText(hit.duration_s, hit.diff_s, clock)].filter(Boolean).join(" · ")}
          {close && <span className="yt-close"> {t("length matches")}</span>}
        </span>
        {badge && <span className="small yt-badge">{badge}</span>}
      </div>
    </div>
  );
}

function useDownload(course: VideoDetail) {
  const run = useRun();
  const qc = useQueryClient();
  return (lessons: ReturnType<typeof downloadRows>, lang: string, overwrite: boolean, remember: boolean) =>
    run(() => api.post(`/videos/${course.id}/youtube/download`, {
      lessons, language: requestLanguage(lang), overwrite, remember: remember && lang !== YT_ALL,
    }), t("Subtitles are being downloaded from YouTube in the background")).then((ok) => {
      qc.invalidateQueries({ queryKey: ["video-subtitle-job", course.id] });
      qc.invalidateQueries({ queryKey: ["video-youtube", course.id] });
      if (ok && remember) qc.invalidateQueries({ queryKey: ["video", course.id] });
      return ok;
    });
}

function errorText(err: unknown): string {
  return err instanceof ApiError ? err.message : t("Error");
}

/** The lesson dialog's "YouTube" part (admins). */
export function LessonYoutube({ course, lesson, busy }: { course: VideoDetail; lesson: VideoLesson; busy: boolean }) {
  const qc = useQueryClient();
  const toast = useToast();
  const run = useRun();
  const { data } = useYoutubeState(course);
  const yl = data?.lessons.find((x) => x.idx === lesson.idx && x.key === lesson.key) ?? null;
  const [res, setRes] = useState<YtLookup | null>(null);
  const [choice, setChoice] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [searching, setSearching] = useState(false);
  const [overwrite, setOverwrite] = useState(false);
  const lang = useLanguageChoice(course);
  const download = useDownload(course);
  const remembered = yl?.match?.id ? matchHit(yl.match) : null;
  const chosen = choice ?? (res ? null : remembered?.id ?? null);

  async function find(q?: string) {
    setSearching(true);
    try {
      const r = await lookup(course, lesson, q);
      setRes(r);
      setChoice(r.preselect ?? null);
    } catch (err) {
      toast(errorText(err), "error");
    } finally {
      setSearching(false);
    }
  }

  const refresh = () => qc.invalidateQueries({ queryKey: ["video-youtube", course.id] });

  async function saveNone() {
    if (await run(() => api.put(`/videos/${course.id}/youtube/match`, { idx: lesson.idx, key: lesson.key, video_id: "" }), t("Saved"))) {
      setRes(null);
      setChoice(null);
      refresh();
    }
  }

  async function clear() {
    if (await run(() => api.del(`/videos/${course.id}/youtube/match?idx=${lesson.idx}&key=${encodeURIComponent(lesson.key)}`), t("Forgotten"))) {
      setRes(null);
      setChoice(null);
      refresh();
    }
  }

  async function start() {
    if (!chosen) return;
    const hit = res?.results.find((h) => h.id === chosen);
    const row = hit
      ? { idx: lesson.idx, key: lesson.key, video_id: hit.id, title: hit.title, channel: hit.channel, duration_s: hit.duration_s, source: hit.from_name ? "name" : "search" }
      : { idx: lesson.idx, key: lesson.key };
    if (await download([row], lang.lang, overwrite, lang.remember)) {
      setRes(null);
      setChoice(null);
    }
  }

  return (
    <div className="video-subtitle-make yt-lesson" data-testid="lesson-youtube">
      <strong>{t("Subtitles from YouTube")}</strong>
      {!res && remembered && (
        <>
          <HitCard hit={{ ...remembered, diff_s: lesson.duration_s ? Math.abs(lesson.duration_s - remembered.duration_s) : null }}
                   badge={t("Chosen before")} />
          <div className="row gap-s wrap">
            <button className="btn btn-small" onClick={() => find()} disabled={searching} data-testid="lesson-youtube-change"><Search size={14} /> {t("Change")}</button>
            <button className="btn btn-small" onClick={clear} data-testid="lesson-youtube-clear"><X size={14} /> {t("Forget this video")}</button>
          </div>
        </>
      )}
      {!res && yl?.match && !yl.match.id && (
        <p className="small muted" data-testid="lesson-youtube-declined">{t("No YouTube video (your choice)")}{" "}
          <button className="btn btn-small" onClick={clear}>{t("Forget this choice")}</button></p>
      )}
      {!res && !yl?.match && yl?.name_id && (
        <p className="small" data-testid="lesson-youtube-name-id">{t("The file name holds a YouTube id: {id}", { id: yl.name_id.id })}</p>
      )}
      {!res && !remembered && (
        <p className="small muted">{t("The lesson's title is sent to YouTube's search only when you press “Find on YouTube”. Nothing is downloaded until you confirm.")}</p>
      )}
      <div className="row gap-s wrap">
        {!remembered || res ? (
          <button className="btn btn-small" onClick={() => find()} disabled={searching} data-testid="lesson-youtube-find">
            {searching ? <LoaderCircle size={14} className="spin" /> : <Search size={14} />} {t("Find on YouTube")}
          </button>
        ) : null}
      </div>
      {res && (
        <div className="yt-results" data-testid="lesson-youtube-results">
          {res.name_error && <p className="small warn-text">{t(res.name_error)}</p>}
          {res.name_id && res.name_id.confirmed === false && <p className="small warn-text">{t("The video named in the file has another length than the file: check it")}</p>}
          {res.results.length === 0 && <p className="small muted">{t("Nothing found")}</p>}
          {res.results.map((h) => (
            <label key={h.id} className={`yt-choice${chosen === h.id ? " is-chosen" : ""}`}>
              <input type="radio" name={`yt-${lesson.idx}`} checked={chosen === h.id} onChange={() => setChoice(h.id)} data-testid={`yt-choice-${h.id}`} />
              <HitCard hit={h} badge={h.from_name ? t("Id from the file name") : undefined} />
            </label>
          ))}
          <label className="yt-choice">
            <input type="radio" name={`yt-${lesson.idx}`} checked={chosen === ""} onChange={() => setChoice("")} data-testid="yt-choice-none" />
            <span className="small">{t("No YouTube video for this lesson")}</span>
          </label>
          <form className="row gap-s yt-query" onSubmit={(e) => { e.preventDefault(); if (query.trim()) find(query.trim()); }}>
            <input className="grow" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t("Other search words or a YouTube link")}
                   aria-label={t("Other search words or a YouTube link")} data-testid="lesson-youtube-query" maxLength={300} />
            <button className="btn btn-small" type="submit" disabled={searching || !query.trim()}>{t("Search")}</button>
          </form>
        </div>
      )}
      {chosen === "" ? (
        <button className="btn btn-small" onClick={saveNone} data-testid="lesson-youtube-save-none">{t("Save: no YouTube video")}</button>
      ) : (
        <>
          <LanguageChoice choice={lang} testid="lesson-youtube" allowAll />
          <p className="small muted">{t("The author's subtitles first; without them, YouTube's automatic captions in that language (marked “YT auto”); for a chosen language, as the last resort, YouTube's translation into it (marked “YT translation”).")}</p>
          <label className="check">
            <input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} data-testid="lesson-youtube-overwrite" />{" "}
            {t("Overwrite existing")}
          </label>
          <button className="btn btn-primary" disabled={!chosen || busy} onClick={start} data-testid="lesson-youtube-download">
            <Download size={14} /> {t("Download subtitles from YouTube")}
          </button>
          {busy && <p className="small muted">{t("Subtitles of this course are being made already: wait for that job to finish")}</p>}
        </>
      )}
    </div>
  );
}

/** "Subtitles from YouTube" for the whole course: every lesson with its match, confirmable and changeable, then one
 * "Download" for the ticked rows (one background job). */
export function CourseYoutubeDialog({ course, onClose }: { course: VideoDetail; onClose: () => void }) {
  const { data, isLoading } = useYoutubeState(course);
  const run = useRun();
  const qc = useQueryClient();
  const [rows, setRows] = useState<YtRow[] | null>(null);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [overwrite, setOverwrite] = useState(false);
  const stop = useRef(false);
  const lang = useLanguageChoice(course);
  const download = useDownload(course);
  useEffect(() => {
    if (data && rows === null) setRows(data.lessons.map(initialRow));
  }, [data, rows]);
  useEffect(() => () => { stop.current = true; }, []);

  const update = (idx: number, fn: (r: YtRow) => YtRow) => setRows((prev) => (prev ?? []).map((r) => (r.lesson.idx === idx ? fn(r) : r)));

  async function findRows(todo: YtRow[]) {
    stop.current = false;
    setProgress({ done: 0, total: todo.length });
    let errors = 0;
    for (let i = 0; i < todo.length; i++) {
      if (stop.current) break;
      const row = todo[i];
      try {
        const r = await lookup(course, row.lesson);
        update(row.lesson.idx, (x) => rowAfterLookup(x, r));
        errors = 0;
      } catch (err) {
        update(row.lesson.idx, (x) => ({ ...x, state: "error", error: errorText(err), searched: true, checked: false }));
        errors += 1;
        if (errors >= 3) break; // YouTube not reachable or limiting: stop asking
      }
      setProgress({ done: i + 1, total: todo.length });
    }
    setProgress(null);
  }

  // 0.90: "No YouTube video for this lesson" is saved at once, like in the lesson's dialog (it was only shown)
  async function choose(row: YtRow, id: string) {
    update(row.lesson.idx, (x) => chooseHit(x, id));
    const body = declineBody(row, id);
    if (!body) return;
    if (await run(() => api.put(`/videos/${course.id}/youtube/match`, body))) {
      qc.invalidateQueries({ queryKey: ["video-youtube", course.id] });
    } else {
      update(row.lesson.idx, () => row); // not saved: the row as it was
    }
  }

  const list = rows ?? [];
  const toFind = list.filter(needsLookup);
  const ticked = downloadRows(list);
  const busy = !!data?.busy;
  return (
    <Modal wide title={t("Subtitles from YouTube")} onClose={onClose} footer={
      <>
        <button className="btn" onClick={onClose}>{t("Cancel")}</button>
        <button className="btn btn-primary" disabled={!ticked.length || busy || !!progress} data-testid="course-youtube-download"
                onClick={async () => { if (await download(ticked, lang.lang, overwrite, lang.remember)) onClose(); }}>
          <Download size={14} /> {t("Download ({n})", { n: ticked.length })}
        </button>
      </>
    }>
      <p>{t("Lessons with a YouTube id in the file name are checked by the video's length. The others are searched on YouTube by the course and lesson titles - only when you press “Find on YouTube”. Nothing is downloaded until you press “Download”.")}</p>
      <div className="row gap-s wrap center-v">
        {progress ? (
          <>
            <LoaderCircle size={14} className="spin" />
            <span className="small" data-testid="course-youtube-progress">{t("Searching {a} of {b}…", { a: progress.done + 1 > progress.total ? progress.total : progress.done + 1, b: progress.total })}</span>
            <button className="btn btn-small" onClick={() => { stop.current = true; }}>{t("Stop")}</button>
          </>
        ) : (
          <button className="btn btn-small" disabled={!toFind.length || isLoading} onClick={() => findRows(toFind)} data-testid="course-youtube-find">
            <Search size={14} /> {t("Find on YouTube")} {toFind.length ? `(${toFind.length})` : ""}
          </button>
        )}
      </div>
      {isLoading && <p className="small muted">{t("Loading…")}</p>}
      {list.filter((r) => r.choice).length > 1 && (
        <div className="row gap-s wrap mb">
          <SelectAll
            count={list.filter((r) => r.choice).length}
            onAll={() => setRows((prev) => (prev ?? []).map((r) => (r.choice ? { ...r, checked: true } : r)))}
            onNone={() => setRows((prev) => (prev ?? []).map((r) => ({ ...r, checked: false })))}
          />
        </div>
      )}
      <ul className="yt-rows" data-testid="course-youtube-rows">
        {list.map((r) => {
          const hit = r.results.find((h) => h.id === r.choice) ?? null;
          return (
            <li key={`${r.lesson.idx}-${r.lesson.key}`} className="yt-row" data-testid={`yt-row-${r.lesson.idx}`}>
              <label className="yt-row-head check">
                <input type="checkbox" checked={r.checked} disabled={!r.choice}
                       onChange={(e) => update(r.lesson.idx, (x) => ({ ...x, checked: e.target.checked }))} data-testid={`yt-row-check-${r.lesson.idx}`} />
                <span className="yt-row-title">{lessonTitle(r.lesson)}</span>
                {r.lesson.duration_s > 0 && <span className="small muted">{clock(r.lesson.duration_s)}</span>}
              </label>
              <span className={`small yt-state is-${r.state}`} data-testid={`yt-row-state-${r.lesson.idx}`}>
                {r.state === "error" && r.error ? r.error : t(STATE_TEXT[r.state])}
                {r.state === "name" && !r.searched && r.lesson.name_id ? ` (${r.lesson.name_id.id})` : ""}
              </span>
              {hit && <HitCard hit={hit} />}
              <div className="row gap-s wrap center-v">
                {r.results.length > 0 && (
                  <select value={r.choice ?? ""} onChange={(e) => choose(r, e.target.value)}
                          aria-label={t("YouTube video")} data-testid={`yt-row-select-${r.lesson.idx}`}>
                    {r.choice === null && <option value="" disabled>{t("Choose a video…")}</option>}
                    {r.results.map((h) => (
                      <option key={h.id} value={h.id}>{`${h.title || h.id} - ${h.channel} (${lengthText(h.duration_s, h.diff_s, clock)})`}</option>
                    ))}
                    <option value="">{t("No YouTube video for this lesson")}</option>
                  </select>
                )}
                <button className="btn btn-small" disabled={!!progress} data-testid={`yt-row-search-${r.lesson.idx}`}
                        onClick={() => findRows([{ ...r, searched: false }])}>
                  <Search size={14} /> {r.searched || r.state === "remembered" || r.state === "declined" ? t("Search again") : t("Search")}
                </button>
              </div>
            </li>
          );
        })}
      </ul>
      <LanguageChoice choice={lang} testid="course-youtube" allowAll />
      <p className="small muted">{t("The author's subtitles first; without them, YouTube's automatic captions in that language (marked “YT auto”); for a chosen language, as the last resort, YouTube's translation into it (marked “YT translation”).")}</p>
      <label className="check">
        <input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} data-testid="course-youtube-overwrite" />{" "}
        {t("Overwrite existing")}
      </label>
      <p className="small muted">{t("Only subtitle files made here are overwritten; your own subtitle files always stay.")}</p>
      {busy && <p className="small muted">{t("Subtitles of this course are being made already: wait for that job to finish")}</p>}
    </Modal>
  );
}
