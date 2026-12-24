import { Captions, ExternalLink, Maximize, MonitorX, Pause, Play, RotateCcw, RotateCw, SkipBack, SkipForward } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type VideoDetail, type VideoLesson } from "../api";
import { locale, t } from "../i18n";
import { usePlace } from "../usePlace";
import { clock, cx } from "../util";
import {
  keyAction, knownPlayed, neighbour, nextOffer, playable, resumeFrom, lessonTitle, SPEEDS, stepSpeed, subtitleTrack,
  type ProgressAnswer, type SaveReason, type SentProgress, type VideoPlace,
} from "../videoCourse";
import { trackName } from "../videoYoutube"; // "YT auto" / "YT translation" on YouTube's tracks
import ElsewhereNote from "./ElsewhereNote";

const SPEED_KEY = "rl-video-speed";
const SUBS_KEY = "rl-video-subtitles"; // "off" or the language picked last ("" = the unnamed track)
const SAVE_EVERY_MS = 10_000;

function stored(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}
function store(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* not remembered */
  }
}

function probe(): ((mime: string) => string) | null {
  try {
    const el = document.createElement("video");
    return typeof el.canPlayType === "function" ? (m: string) => el.canPlayType(m) : null;
  } catch {
    return null;
  }
}

export function m3uUrl(courseId: number, query = "", base: PlayerBase = "videos"): string {
  const origin = encodeURIComponent(window.location.origin);
  return `/api/${base}/${courseId}/playlist.m3u?origin=${origin}${query ? `&${query}` : ""}`;
}

/** whose player it is: a video course's lessons, a podcast's video episodes, or one saved video of the EXPERIMENTAL
 *  Watch later section (the same player, other words and their own addresses; a single video has no previous / next) */
export type PlayerBase = "videos" | "podcasts" | "watch-later";
/** what the player needs of a course (a podcast passes its episodes in the order it shows them) */
export type PlayerCourse = Pick<VideoDetail, "id" | "title" | "author" | "cover_url" | "chapters"> & { lessons: VideoLesson[] };

export function subtitleLabel(lang: string, n: number): string {
  if (!lang) return n ? t("Subtitles {n}", { n: n + 1 }) : t("Subtitles");
  try {  // "pl" -> "polski", "en" -> "angielski" (a name the browser does not know stays as it is)
    const name = /^[a-z]{2,3}(-[A-Za-z]{2,4})?$/.test(lang) ? new Intl.DisplayNames([locale()], { type: "language" }).of(lang) : null;
    return name && name !== lang ? name : lang;
  } catch {
    return lang;
  }
}

/**
 * The course player: HTML5 video with the browser's own controls (seek bar, volume, fullscreen, picture in
 * picture) plus a bar of its own: previous / next lesson, back / forward 10 s, speed, subtitles, fullscreen; keyboard
 * shortcuts (videoCourse.keyAction). A lesson the browser cannot play (MKV, AVI: canPlayType) shows "Open in VLC"
 * instead of a broken player, with "Try anyway". The position is saved per lesson on the server every 10 s while
 * playing, at every pause, jump and lesson change, and when the page goes after it moved (placeKeeper.ts). Nothing happens on its own at a
 * lesson's end: a card over the player asks "Mark as watched?" and "Start the next lesson?" (hidden after the course's
 * last lesson; names the next chapter when it opens one) and waits for the user's answers (buttons, keyboard, touch).
 * 0.90: `onSaved` gets each save's answer with the reason (the page writes it into the cached course and fetches the
 * course only when it matters), and before that the place itself with the reason null, so a page opened again before the
 * answer came starts there too.
 */
export default function VideoPlayer({ course, lesson, autoplay, startPosition, onLesson, onSaved, base = "videos" }: {
  course: PlayerCourse;
  lesson: VideoLesson;
  autoplay: boolean;
  /** seconds to start from (the saved position), null = the lesson's own saved position */
  startPosition: number | null;
  onLesson: (idx: number, autoplay: boolean) => void;
  onSaved: (sent: SentProgress, answer: ProgressAnswer, reason: SaveReason | null) => void;
  /** "podcasts": a podcast's episode (its progress and playlist addresses, "episode" in the words) */
  base?: PlayerBase;
}) {
  const episode = base === "podcasts";
  const single = base === "watch-later";
  const el = useRef<HTMLVideoElement>(null);
  const can = useMemo(() => playable(lesson, probe()), [lesson]);
  const [force, setForce] = useState(false);
  const [failed, setFailed] = useState(false);
  const [playing, setPlaying] = useState(false);
  // the end-of-lesson card; null = not shown, else what was answered so far
  const [ended, setEnded] = useState<{ watched: boolean | null; next: boolean | null } | null>(null);
  const [speed, setSpeed] = useState(() => {
    const v = Number(stored(SPEED_KEY));
    return SPEEDS.includes(v) ? v : 1;
  });
  // 0.90: the LANGUAGE picked last (or "off"), so every lesson (and subtitles made while the page is open) finds its own
  // track of that language; `picked` = a track chosen by hand on this lesson (two tracks of one language)
  const [subsPref, setSubsPref] = useState<string | null>(() => stored(SUBS_KEY));
  const [picked, setPicked] = useState<{ key: string; n: number } | null>(null);
  const subs = subtitleTrack(lesson.subtitles, subsPref, picked?.key === lesson.key ? picked.n : null);
  const lastSave = useRef(0);
  const pending = useRef<number | null>(startPosition ?? resumeFrom(lesson));
  const savedRef = useRef(onSaved);
  savedRef.current = onSaved;
  const why = useRef<SaveReason>("tick");
  const sentOf = (p: VideoPlace): SentProgress => ({ lesson: lesson.idx, key: lesson.key, ...p });
  const { keeper, elsewhere } = usePlace<VideoPlace>(`${base}:${course.id}:${lesson.key}`, {
    same: (a, b) => Math.abs(a.position - b.position) < 1,
    keep: (p, from) => savedRef.current(sentOf(p), { position: p.position, completed: p.completed, from }, null),
    send: async (p, from) => {
      const reason = why.current;
      why.current = "tick";
      const answer = await api.save<ProgressAnswer>(`/${base}/${course.id}/progress`, { ...sentOf(p), based_on: from });
      savedRef.current(sentOf(p), answer, reason);
      return { ...knownPlayed(answer), elsewhere: answer.elsewhere };
    },
  });
  useEffect(() => {
    keeper.open(knownPlayed(lesson.progress));
  }, [keeper]); // eslint-disable-line react-hooks/exhaustive-deps
  const latest = knownPlayed(lesson.progress);
  useEffect(() => {
    keeper.heard(latest);
  }, [keeper, latest.stamp]); // eslint-disable-line react-hooks/exhaustive-deps
  const jumped = useRef<number | null>(null); // where the player itself goes (the saved place): no move of the user
  const jumpTo = (position: number) => {
    const player = el.current!;
    jumped.current = Math.min(position, Math.max((player.duration || 0) - 0.5, 0));
    player.currentTime = jumped.current;
  };
  const goElsewhere = () => {
    const there = keeper.goThere();
    if (there && el.current) jumpTo(there.position);
  };
  const prev = neighbour(course.lessons, lesson.idx, -1);
  const next = neighbour(course.lessons, lesson.idx, 1);
  const blocked = (can === "no" && !force) || failed;
  const offer = nextOffer(course.lessons, lesson.idx);
  const offered = offer ? course.lessons.find((x) => x.idx === offer.idx) : undefined;
  const answer = (part: "watched" | "next", yes: boolean) => {
    if (!ended) return;
    const now = { ...ended, [part]: yes };
    if (part === "watched" && yes) note("now", "completed", true);
    if (part === "next" && yes && offer) {
      setEnded(null);
      onLesson(offer.idx, true);
      return;
    }
    setEnded(now.watched !== null && now.next !== null ? null : now);
  };

  /** Notes where it plays: saved "now", "soon", or only on leaving ("leave"). */
  const note = useCallback((when: "now" | "soon" | "leave", reason: SaveReason = "tick", completed?: boolean) => {
    const player = el.current;
    if (!player) return;
    if (when === "now") lastSave.current = Date.now();
    if (reason !== "tick") why.current = reason;
    keeper.touch();
    keeper.at({ position: player.currentTime, ...(player.duration && Number.isFinite(player.duration) ? { duration: player.duration } : {}),
                ...(completed ? { completed } : {}) }, when);
  }, [keeper]);

  // a new lesson: forget the "try anyway" and the error of the one before
  useEffect(() => {
    setForce(false);
    setFailed(false);
    setPlaying(false);
    setEnded(null);
    pending.current = startPosition ?? resumeFrom(lesson);
  }, [lesson.idx, lesson.key]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (el.current) el.current.playbackRate = speed;
    store(SPEED_KEY, String(speed));
  }, [speed, lesson.idx]);

  // the subtitles shown: the chosen track's mode "showing", every other "disabled"
  useEffect(() => {
    const player = el.current;
    if (!player) return;
    const apply = () => {
      Array.from(player.textTracks).forEach((track, i) => {
        track.mode = subs !== "off" && String(lesson.subtitles[i]?.n) === subs ? "showing" : "disabled";
      });
    };
    apply();
    player.textTracks.addEventListener?.("addtrack", apply);
    return () => player.textTracks.removeEventListener?.("addtrack", apply);
  }, [subs, lesson]);
  const chooseSubs = (value: string) => {
    const s = value === "off" ? undefined : lesson.subtitles.find((x) => String(x.n) === value);
    const pref = s ? s.lang : "off";
    setSubsPref(pref);
    setPicked(s ? { key: lesson.key, n: s.n } : null);
    store(SUBS_KEY, pref);
  };

  const toggle = useCallback(() => {
    const player = el.current;
    if (!player) return;
    if (player.paused) void player.play().catch(() => undefined);
    else player.pause();
  }, []);
  const skip = useCallback((delta: number) => {
    const player = el.current;
    if (!player) return;
    player.currentTime = Math.max(0, Math.min((player.duration || Infinity) - 0.2, player.currentTime + delta));
  }, []);
  const go = useCallback((idx: number | null, play = true) => {
    if (idx === null) return;
    if (el.current && el.current.currentTime > 0) note("now", "lesson");
    onLesson(idx, play);
  }, [onLesson, note]);
  const fullscreen = useCallback(() => {
    const player = el.current as (HTMLVideoElement & { webkitEnterFullscreen?: () => void }) | null;
    if (!player) return;
    if (document.fullscreenElement) void document.exitFullscreen().catch(() => undefined);
    else if (player.requestFullscreen) void player.requestFullscreen().catch(() => undefined);
    else player.webkitEnterFullscreen?.();
  }, []);

  // keyboard shortcuts while the course page is open (never while typing in a field; 0.90: never while a dialog is
  // open, e.g. Space or F in the Edit dialog's buttons played the video or went full screen behind it)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (document.querySelector(".modal-backdrop, .zoom-backdrop")) return;
      const target = e.target as HTMLElement | null;
      const typing = !!target && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));
      const action = keyAction(e, typing);
      if (!action) return;
      if (action === "toggle" && target?.tagName === "BUTTON") return; // Space on a focused button presses it
      e.preventDefault();
      if (action === "toggle") toggle();
      else if (action === "back") skip(-10);
      else if (action === "forward") skip(10);
      else if (action === "next") go(next);
      else if (action === "previous") go(prev);
      else if (action === "fullscreen") fullscreen();
      else if (action === "mute" && el.current) el.current.muted = !el.current.muted;
      else if (action === "captions" && lesson.subtitles.length) chooseSubs(subs === "off" ? `${lesson.subtitles[0].n}` : "off");
      else if (action === "faster") setSpeed((s) => stepSpeed(s, 1));
      else if (action === "slower") setSpeed((s) => stepSpeed(s, -1));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  useEffect(() => {
    const ms = navigator.mediaSession;
    if (!ms) return;
    try {
      ms.metadata = new MediaMetadata({ title: lessonTitle(lesson), artist: course.author ?? "", album: course.title,
                                        artwork: [{ src: course.cover_url, sizes: "480x720", type: "image/webp" }] });
      ms.setActionHandler("previoustrack", prev === null ? null : () => go(prev));
      ms.setActionHandler("nexttrack", next === null ? null : () => go(next));
      ms.setActionHandler("seekbackward", () => skip(-10));
      ms.setActionHandler("seekforward", () => skip(10));
    } catch {
      /* an older browser */
    }
  }, [lesson, course, prev, next, go, skip]);

  return (
    <div className="video-player" data-testid="video-player">
      <div className="video-frame">
        {blocked ? (
          <div className="video-blocked" data-testid="video-unplayable">
            <MonitorX size={36} />
            <p>
              {failed
                ? episode
                  ? t("This browser could not play this episode ({type}).", { type: lesson.ext.replace(".", "").toUpperCase() })
                  : single
                    ? t("This browser could not play this video ({type}).", { type: lesson.ext.replace(".", "").toUpperCase() })
                    : t("This browser could not play this lesson ({type}).", { type: lesson.ext.replace(".", "").toUpperCase() })
                : t("This browser does not play {type} files.", { type: lesson.ext.replace(".", "").toUpperCase() })}
              {" "}{t("Open it in VLC (or another player); it streams from here.")}
            </p>
            <div className="row gap-s wrap center">
              <a className="btn btn-primary" href={m3uUrl(course.id, `lesson=${lesson.idx}`, base)} download data-testid="open-in-vlc">
                <ExternalLink size={16} /> {t("Open in VLC")}
              </a>
              {!failed && (
                <button className="btn" onClick={() => setForce(true)} data-testid="try-anyway">
                  <Play size={16} /> {t("Try anyway")}
                </button>
              )}
            </div>
          </div>
        ) : (
          <>
          {ended && (
            <EndCard
              episode={episode}
              watchedAsked={ended.watched === null}
              alreadyWatched={!!lesson.progress?.completed && ended.watched === true}
              nextAsked={ended.next === null && !!offered}
              nextTitle={offered?.title ?? ""}
              nextChapter={offer?.newChapter && offered ? course.chapters[offered.chapter]?.title ?? "" : ""}
              onAnswer={answer}
              onClose={() => setEnded(null)}
            />
          )}
          <video
            key={`${lesson.idx}-${lesson.key}`}
            ref={el}
            src={lesson.url}
            // an audio lesson has no picture: the course cover stays in the player
            poster={lesson.audio_only ? course.cover_url : undefined}
            controls
            playsInline
            preload="metadata"
            autoPlay={autoplay}
            data-testid="video-element"
            onLoadedMetadata={() => {
              const player = el.current!;
              player.playbackRate = speed;
              if (pending.current) jumpTo(pending.current);
              pending.current = null;
              keeper.reached();
            }}
            onPlay={() => {
              setPlaying(true);
              setEnded(null);
            }}
            onPause={() => {
              setPlaying(false);
              if (el.current && !el.current.ended) note("now", "pause");
            }}
            onTimeUpdate={() => {
              if (el.current && !el.current.paused) note(Date.now() - lastSave.current > SAVE_EVERY_MS ? "now" : "leave");
            }}
            onSeeking={() => {
              const own = jumped.current;
              jumped.current = null;
              if (el.current?.paused && (own === null || Math.abs(el.current.currentTime - own) > 1)) note("soon");
            }}
            onEnded={() => {
              setPlaying(false);
              note("now", "end"); // the end position only: watched is the user's answer on the card
              setEnded({ watched: lesson.progress?.completed ? true : null, next: offer ? null : false });
            }}
            onError={() => {
              const err = el.current?.error;
              if (err && (err.code === err.MEDIA_ERR_SRC_NOT_SUPPORTED || err.code === err.MEDIA_ERR_DECODE)) setFailed(true);
            }}
          >
            {lesson.subtitles.map((s, i) => (
              <track key={s.url} kind="subtitles" src={s.url} srcLang={s.lang || undefined} label={trackName(subtitleLabel(s.lang, i), s, t("YT translation"))} />
            ))}
          </video>
          </>
        )}
      </div>
      <div className="video-bar">
        {!single && (
          <button className="icon-btn" onClick={() => go(prev)} disabled={prev === null} aria-label={episode ? t("Previous episode") : t("Previous lesson")}
                  title={`${episode ? t("Previous episode") : t("Previous lesson")} (Shift+P)`}>
            <SkipBack size={20} />
          </button>
        )}
        <button className="icon-btn video-skip" onClick={() => skip(-10)} disabled={blocked} aria-label={t("Back 10 seconds")} title={`${t("Back 10 seconds")} (←)`}>
          <RotateCcw size={20} />
          <span>10</span>
        </button>
        <button className={cx("video-play", playing && "is-playing")} onClick={toggle} disabled={blocked}
                aria-label={playing ? t("Pause") : t("Play")} title={`${playing ? t("Pause") : t("Play")} (K)`}>
          {playing ? <Pause size={22} /> : <Play size={22} />}
        </button>
        <button className="icon-btn video-skip" onClick={() => skip(10)} disabled={blocked} aria-label={t("Forward 10 seconds")} title={`${t("Forward 10 seconds")} (→)`}>
          <RotateCw size={20} />
          <span>10</span>
        </button>
        {!single && (
          <button className="icon-btn" onClick={() => go(next)} disabled={next === null} aria-label={episode ? t("Next episode") : t("Next lesson")}
                  title={`${episode ? t("Next episode") : t("Next lesson")} (Shift+N)`}
                  data-testid="next-lesson">
            <SkipForward size={20} />
          </button>
        )}
        <span className="grow" />
        <label className="small video-option" title={`${t("Speed")} (< >)`}>
          <select value={speed} onChange={(e) => setSpeed(Number(e.target.value))} aria-label={t("Speed")}>
            {SPEEDS.map((s) => <option key={s} value={s}>{s}×</option>)}
          </select>
        </label>
        {lesson.subtitles.length > 0 && (
          <label className="small video-option" title={`${t("Subtitles")} (C)`}>
            <Captions size={16} />
            <select value={subs} onChange={(e) => chooseSubs(e.target.value)} aria-label={t("Subtitles")} data-testid="subtitles-picker">
              <option value="off">{t("Off")}</option>
              {lesson.subtitles.map((s, i) => <option key={s.n} value={String(s.n)}>{trackName(subtitleLabel(s.lang, i), s, t("YT translation"))}</option>)}
            </select>
          </label>
        )}
        <button className="icon-btn" onClick={fullscreen} disabled={blocked} aria-label={t("Full screen")} title={`${t("Full screen")} (F)`}>
          <Maximize size={20} />
        </button>
      </div>
      {elsewhere && (
        <ElsewhereNote inPage onGo={goElsewhere} onStay={() => keeper.stay()}
                       text={t("You watched on to {time} on another device", { time: clock(elsewhere.position) })} />
      )}
      <div className="small muted video-hint">
        {lesson.duration_s ? `${clock(lesson.duration_s)} · ` : ""}
        {single
          ? t("Keys: Space play/pause, ← → 10 s, F full screen, C subtitles")
          : episode
            ? t("Keys: Space play/pause, ← → 10 s, Shift+N / Shift+P next / previous episode, F full screen")
            : t("Keys: Space play/pause, ← → 10 s, Shift+N / Shift+P next / previous lesson, F full screen, C subtitles")}
      </div>
    </div>
  );
}

/** the card over the player at a lesson's end. Each question waits for "Yes" or "No"; the first
 *  button takes the focus (Enter/Space answer it, Tab moves on, Escape closes the card without an answer). */
function EndCard({ episode, watchedAsked, alreadyWatched, nextAsked, nextTitle, nextChapter, onAnswer, onClose }: {
  episode: boolean;
  watchedAsked: boolean;
  alreadyWatched: boolean;
  nextAsked: boolean;
  nextTitle: string;
  nextChapter: string;
  onAnswer: (part: "watched" | "next", yes: boolean) => void;
  onClose: () => void;
}) {
  const first = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    first.current?.focus();
  }, [watchedAsked, nextAsked]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="video-end" role="dialog" aria-label={episode ? t("The episode has ended") : t("The lesson has ended")}
         data-testid="video-end-card">
      <div className="video-end-box">
        <div className="video-end-title">{episode ? t("The episode has ended") : t("The lesson has ended")}</div>
        {watchedAsked && (
          <div className="video-end-row" data-testid="end-watched">
            <span>{episode ? t("Mark this episode as watched?") : t("Mark this lesson as watched?")}</span>
            <div className="row gap-s">
              <button ref={first} className="btn btn-primary" onClick={() => onAnswer("watched", true)} data-testid="end-watched-yes">{t("Yes")}</button>
              <button className="btn" onClick={() => onAnswer("watched", false)} data-testid="end-watched-no">{t("No")}</button>
            </div>
          </div>
        )}
        {alreadyWatched && (
          <div className="small video-end-done">
            {episode ? t("This episode is marked as watched.") : t("This lesson is marked as watched.")}
          </div>
        )}
        {nextAsked && (
          <div className="video-end-row" data-testid="end-next">
            <span>
              {episode ? t("Start the next episode?") : t("Start the next lesson?")}
              <span className="small video-end-next">
                {nextChapter ? `${t("Next chapter: {name}", { name: nextChapter })} · ` : ""}{nextTitle}
              </span>
            </span>
            <div className="row gap-s">
              <button ref={watchedAsked ? undefined : first} className="btn btn-primary" onClick={() => onAnswer("next", true)} data-testid="end-next-yes">{t("Yes")}</button>
              <button className="btn" onClick={() => onAnswer("next", false)} data-testid="end-next-no">{t("No")}</button>
            </div>
          </div>
        )}
        <button className="icon-btn video-end-close" onClick={onClose} aria-label={t("Close")} title={`${t("Close")} (Esc)`}>×</button>
      </div>
    </div>
  );
}
