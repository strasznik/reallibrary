import { ChevronLeft, ChevronRight, LoaderCircle, Moon, Pause, Play, RotateCcw, RotateCw } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { AudiobookDetail, AudioTrackInfo } from "../api";
import * as audio from "../audioOffline";
import { t } from "../i18n";
import type { Known } from "../placeKeeper";
import { usePlace } from "../usePlace";
import { clock, cx } from "../util";
import ElsewhereNote from "./ElsewhereNote";

const SPEEDS = [0.75, 1, 1.1, 1.25, 1.5, 1.75, 2];
const SPEED_KEY = "rl-audio-speed";
const SAVE_EVERY_MS = 15_000;
const SLEEP_CHOICES = [0, 15, 30, 45, 60] as const; // minutes; 0 = off
const END_OF_TRACK = -1;

function readSpeed(): number {
  try {
    const v = Number(localStorage.getItem(SPEED_KEY));
    return SPEEDS.includes(v) ? v : 1;
  } catch {
    return 1;
  }
}

/** what the player needs of an audiobook (a podcast's audio episode passes itself as a one-track book) */
export type PlayerBook = Pick<AudiobookDetail, "id" | "title" | "author" | "cover_url" | "duration_s"> & {
  tracks: AudioTrackInfo[];
};

export interface PlayerChapter {
  title: string;
  /** seconds from the start of the book */
  start: number;
}

/**
 * The built-in player: play/pause, back/forward 30 s, speed, previous/next track or chapter, a sleep
 * timer, a scrubber over the whole book, lock-screen controls (Media Session). Plays the copy stored in this browser
 * when there is one (no network needed), else streams the tracks. The position is saved every 15 s while playing, at
 * every jump, pause and track change, and when the page goes or hides after it moved (placeKeeper.ts).
 */
export default function AudiobookPlayer({ book, places, latest, stored, chapters, seekTo, onSeekDone }: {
  book: PlayerBook;
  /** the place it starts at and where the next ones go; read once per item (audioOffline.audiobookPlaces) */
  places: audio.AudioPlaces;
  /** the place the server tells now (another device may have moved it) */
  latest: Known<audio.AudioPlace> | null;
  /** this browser holds the whole audiobook */
  stored: boolean;
  chapters: PlayerChapter[];
  /** a chapter clicked in the list: seconds from the start of the book (a new object per click) */
  seekTo: { at: number } | null;
  /** the chapter jump was done: the page forgets it, so a remount (e.g. after a download) never repeats it */
  onSeekDone?: () => void;
}) {
  const el = useRef<HTMLAudioElement>(null);
  const { start } = useMemo(() => places, [places.item]); // eslint-disable-line react-hooks/exhaustive-deps
  const { keeper, elsewhere } = usePlace<audio.AudioPlace>(places.item, { same: samePlace, keep: places.keep, send: places.send });
  useEffect(() => {
    keeper.open({ place: places.place, stamp: places.stamp });
  }, [keeper]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (latest) keeper.heard(latest);
  }, [keeper, latest?.stamp]); // eslint-disable-line react-hooks/exhaustive-deps
  const [track, setTrack] = useState(Math.min(start.track, Math.max(book.tracks.length - 1, 0)));
  const [time, setTime] = useState(start.position);
  const [playing, setPlaying] = useState(false);
  const [loading, setLoading] = useState(false);
  const [speed, setSpeed] = useState(readSpeed);
  const [src, setSrc] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sleep, setSleep] = useState<number>(0); // minutes chosen (END_OF_TRACK = at the end of this track)
  const [sleepAt, setSleepAt] = useState<number | null>(null); // epoch ms
  const pendingSeek = useRef<number | null>(start.position);
  const autoplay = useRef(false);
  const lastSave = useRef(0);
  const trackRef = useRef(track);
  trackRef.current = track;

  const current = book.tracks[track];
  const total = book.duration_s || book.tracks.reduce((n, x) => n + x.duration_s, 0);
  const elapsed = (current?.start ?? 0) + time;

  /** Notes where it plays (`now`: saved at once, else on leaving). While a track loads its place is not known yet. */
  const note = useCallback((now: boolean, completed?: boolean) => {
    const player = el.current;
    if (!player || pendingSeek.current != null) return;
    if (now) lastSave.current = Date.now();
    keeper.touch();
    keeper.at({ track: trackRef.current, position: player.currentTime, ...(completed ? { completed } : {}) }, now ? "now" : "leave");
  }, [keeper]);

  // the track's source: the stored copy when this browser has it, else the server's stream
  useEffect(() => {
    let cancelled = false;
    setError(null);
    (async () => {
      const local = stored ? await audio.trackUrl(book.id, track).catch(() => null) : null;
      if (!cancelled) setSrc(local ?? current?.url ?? null);
    })();
    return () => {
      cancelled = true;
    };
  }, [book.id, track, stored, current?.url]);

  useEffect(() => {
    if (el.current) el.current.playbackRate = speed;
    try {
      localStorage.setItem(SPEED_KEY, String(speed));
    } catch {
      /* not remembered */
    }
  }, [speed, src]);

  const jump = useCallback((idx: number, offset: number, play?: boolean) => {
    if (play !== undefined) autoplay.current = play;
    if (idx === trackRef.current && el.current && el.current.readyState > 0) {
      el.current.currentTime = offset;
      setTime(offset);
      if (play) void el.current.play().catch(() => undefined);
    } else {
      if (el.current && !el.current.paused) autoplay.current = true;
      pendingSeek.current = offset;
      setTime(offset);
      setTrack(idx);
    }
  }, []);
  /** the user's jump, in seconds from the start of the book */
  const seekBook = useCallback((at: number, play?: boolean) => {
    const target = Math.max(0, Math.min(at, Math.max(total - 0.5, 0)));
    let idx = book.tracks.findIndex((x, i) => target < x.start + x.duration_s || i === book.tracks.length - 1);
    if (idx < 0) idx = 0;
    const offset = Math.max(0, target - book.tracks[idx].start);
    keeper.touch();
    keeper.at({ track: idx, position: offset });
    jump(idx, offset, play);
  }, [book.tracks, total, jump, keeper]);
  const goElsewhere = () => {
    const there = keeper.goThere();
    if (there) jump(Math.min(there.track, book.tracks.length - 1), there.position);
  };

  useEffect(() => {
    if (!seekTo) return;
    seekBook(seekTo.at, true);
    onSeekDone?.();
  }, [seekTo, seekBook, onSeekDone]);

  const toggle = () => {
    const player = el.current;
    if (!player) return;
    if (player.paused) {
      void player.play().catch((e) => setError(e instanceof Error ? e.message : String(e)));
    } else {
      player.pause();
    }
  };
  const skip = (delta: number) => seekBook(elapsed + delta);
  const chapterIndex = chapters.reduce((found, c, i) => (c.start <= elapsed + 0.5 ? i : found), 0);
  const prevChapter = () => {
    const c = chapters[chapterIndex];
    // more than 3 s into a chapter: back to its start, else the one before
    seekBook(c && elapsed - c.start > 3 ? c.start : (chapters[chapterIndex - 1]?.start ?? 0));
  };
  const nextChapter = () => {
    const next = chapters[chapterIndex + 1];
    if (next) seekBook(next.start);
  };

  // lock-screen and headset controls
  useEffect(() => {
    const ms = navigator.mediaSession;
    if (!ms) return;
    try {
      ms.metadata = new MediaMetadata({
        title: current?.title || book.title,
        artist: book.author ?? "",
        album: book.title,
        artwork: [{ src: book.cover_url, sizes: "480x720", type: "image/webp" }],
      });
      ms.setActionHandler("play", () => void el.current?.play());
      ms.setActionHandler("pause", () => el.current?.pause());
      ms.setActionHandler("seekbackward", () => skip(-30));
      ms.setActionHandler("seekforward", () => skip(30));
      ms.setActionHandler("previoustrack", prevChapter);
      ms.setActionHandler("nexttrack", nextChapter);
    } catch {
      /* an older browser without some actions */
    }
  });

  // sleep timer
  useEffect(() => {
    if (!sleepAt) return;
    const id = window.setInterval(() => {
      if (Date.now() >= sleepAt) {
        el.current?.pause();
        setSleepAt(null);
        setSleep(0);
      }
    }, 1000);
    return () => window.clearInterval(id);
  }, [sleepAt]);
  const chooseSleep = (minutes: number) => {
    setSleep(minutes);
    setSleepAt(minutes > 0 ? Date.now() + minutes * 60_000 : null);
  };

  if (!book.tracks.length) return <div className="alert alert-error">{t("No playable audio found")}</div>;

  const sleepLeft = sleepAt ? Math.max(0, Math.round((sleepAt - Date.now()) / 60_000)) : 0;
  return (
    <div className="audio-player" data-testid="audio-player">
      <audio
        ref={el}
        src={src ?? undefined}
        preload="metadata"
        onLoadedMetadata={() => {
          const player = el.current!;
          player.playbackRate = speed;
          if (pendingSeek.current != null) {
            player.currentTime = Math.min(pendingSeek.current, Math.max((player.duration || 0) - 0.25, 0));
            pendingSeek.current = null;
          }
          keeper.reached();
          if (autoplay.current) {
            autoplay.current = false;
            void player.play().catch(() => undefined);
          }
        }}
        onWaiting={() => setLoading(true)}
        onPlaying={() => {
          setLoading(false);
          setPlaying(true);
        }}
        onPlay={() => setPlaying(true)}
        onPause={() => {
          setPlaying(false);
          note(true);
        }}
        onTimeUpdate={() => {
          const player = el.current!;
          setTime(player.currentTime);
          if (!player.paused) note(Date.now() - lastSave.current > SAVE_EVERY_MS);
        }}
        onEnded={() => {
          const stopHere = sleep === END_OF_TRACK;
          if (stopHere) setSleep(0);
          if (track + 1 < book.tracks.length) {
            // "End of track": the next track is loaded but waits, so Play goes on from there
            autoplay.current = !stopHere;
            pendingSeek.current = 0;
            setTime(0);
            setTrack(track + 1);
            keeper.at({ track: track + 1, position: 0 }, "now");
          } else {
            setPlaying(false);
            note(true, true);
          }
        }}
        onError={() => setError(stored ? t("The stored copy cannot be played") : t("The track cannot be played"))}
      />
      <div className="audio-now">
        <div className="audio-now-title" title={current?.title}>
          {chapters.length > 1 ? chapters[chapterIndex]?.title : current?.title}
        </div>
        <div className="muted small">
          {book.tracks.length > 1 && t("Track {n} of {total}", { n: track + 1, total: book.tracks.length })}
          {stored && <span className="audio-offline-mark">{" · "}{t("from this device")}</span>}
        </div>
      </div>
      <input
        className="audio-scrub"
        type="range"
        min={0}
        max={Math.max(1, Math.floor(total))}
        step={1}
        value={Math.min(Math.floor(elapsed), Math.floor(total))}
        aria-label={t("Position in the audiobook")}
        onChange={(e) => seekBook(Number(e.target.value))}
      />
      <div className="audio-times muted small">
        <span data-testid="audio-elapsed">{clock(elapsed)}</span>
        <span>-{clock(Math.max(0, total - elapsed))}</span>
      </div>
      <div className="audio-controls">
        <button className="icon-btn" onClick={prevChapter} aria-label={t("Previous chapter")} title={t("Previous chapter")}>
          <ChevronLeft size={22} />
        </button>
        <button className="icon-btn audio-skip" onClick={() => skip(-30)} aria-label={t("Back 30 seconds")} title={t("Back 30 seconds")}>
          <RotateCcw size={22} />
          <span>30</span>
        </button>
        <button className={cx("audio-play", playing && "is-playing")} onClick={toggle} aria-label={playing ? t("Pause") : t("Play")}>
          {loading && playing ? <LoaderCircle size={30} className="spin" /> : playing ? <Pause size={30} /> : <Play size={30} />}
        </button>
        <button className="icon-btn audio-skip" onClick={() => skip(30)} aria-label={t("Forward 30 seconds")} title={t("Forward 30 seconds")}>
          <RotateCw size={22} />
          <span>30</span>
        </button>
        <button className="icon-btn" onClick={nextChapter} disabled={chapterIndex >= chapters.length - 1}
                aria-label={t("Next chapter")} title={t("Next chapter")}>
          <ChevronRight size={22} />
        </button>
      </div>
      <div className="audio-options">
        <label className="small">
          {t("Speed")}{" "}
          <select value={speed} onChange={(e) => setSpeed(Number(e.target.value))}>
            {SPEEDS.map((s) => (
              <option key={s} value={s}>
                {s}×
              </option>
            ))}
          </select>
        </label>
        <label className="small">
          <Moon size={14} /> {t("Sleep timer")}{" "}
          <select value={sleep} onChange={(e) => chooseSleep(Number(e.target.value))}>
            {SLEEP_CHOICES.map((m) => (
              <option key={m} value={m}>
                {m === 0 ? t("Off") : t("{n} min", { n: m })}
              </option>
            ))}
            <option value={END_OF_TRACK}>{t("End of track")}</option>
          </select>
          {sleepAt && <span className="muted"> {t("{n} min left", { n: sleepLeft })}</span>}
        </label>
      </div>
      {error && <div className="alert alert-error small">{error}</div>}
      {elsewhere && (
        <ElsewhereNote inPage onGo={goElsewhere} onStay={() => keeper.stay()}
                       text={t("You listened on to {time} on another device", {
                         time: clock((book.tracks[elsewhere.track]?.start ?? 0) + elsewhere.position),
                       })} />
      )}
    </div>
  );
}

/** two saves of one place: the seconds come back rounded, or a moment later */
const samePlace = (a: audio.AudioPlace, b: audio.AudioPlace) => a.track === b.track && Math.abs(a.position - b.position) < 1;
