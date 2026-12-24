/**
 * Training videos: the course page's logic without React or the network, so a test can run it
 * (scripts/test-video-course.mjs).
 *
 * - `playable`: what this browser can play (`canPlayType`): MP4/WebM yes; MKV/AVI usually not, FLV/MPG/WMV/TS never; then the page shows
 *   "Open in VLC" for that lesson instead of a broken player (no transcoding on the server).
 * - `startAt`: where "Continue" starts: the last lesson watched, or the next one when it was finished.
 * - `keyAction`: the player's keyboard shortcuts.
 * - `nextOffer`: what the end-of-lesson card offers; `followLesson`: the lesson shown after a change.
 */

export interface LessonLike {
  idx: number;
  chapter: number;
  ext: string;
  mime: string;
  duration_s: number;
  progress: { position: number; completed: boolean } | null;
}

export interface CourseLike {
  lessons: LessonLike[];
  progress: { last_lesson: number } | null;
}

/** canPlayType answers "", "maybe" or "probably". */
export type Probe = (mime: string) => string;

const PROBES: Record<string, string[]> = {
  ".mp4": ["video/mp4", 'video/mp4; codecs="avc1.42E01E, mp4a.40.2"'],
  ".m4v": ["video/mp4", "video/x-m4v"],
  ".webm": ["video/webm", 'video/webm; codecs="vp8, vorbis"'],
  ".mkv": ["video/x-matroska", "video/mkv"],
  ".avi": ["video/x-msvideo", "video/avi"],
  ".mov": ["video/quicktime"],
  ".flv": ["video/x-flv", "video/flv"],
  ".3gp": ["video/3gpp"],
  // audio lessons (an MP3 can be a course lesson too): the browser's player plays most of them
  ".mp3": ["audio/mpeg"],
  ".m4a": ["audio/mp4", "audio/x-m4a"],
  ".aac": ["audio/aac", "audio/mp4"],
  ".ogg": ["audio/ogg"],
  ".oga": ["audio/ogg"],
  ".opus": ["audio/ogg; codecs=opus", "audio/opus"],
  ".flac": ["audio/flac"],
  ".wav": ["audio/wav", "audio/wave"],
};
/** FLV is a lesson too, but no browser's video element plays Flash video (a "maybe" from some
 *  engine would only end in an error): always "Open in VLC". MPEG
 *  program and transport streams and WMV too (a browser's "maybe" for video/mpeg or video/mp2t is not a working
 *  player). A 3GP is asked (some phones play it). */
const NEVER_IN_BROWSER = new Set([".flv", ".mpg", ".mpeg", ".vob", ".wmv", ".ts", ".m2ts", ".mts"]);

/** "yes" when the browser says it can play the file type, else "no" (the page offers VLC and "try anyway"). */
export function playable(lesson: { ext: string; mime: string }, probe: Probe | null): "yes" | "no" {
  if (!probe) return "yes"; // no element to ask (tests, server rendering): let the player try
  if (NEVER_IN_BROWSER.has(lesson.ext)) return "no";
  const types = PROBES[lesson.ext] ?? [lesson.mime];
  return types.some((type) => {
    try {
      return probe(type) !== "";
    } catch {
      return false;
    }
  }) ? "yes" : "no";
}

/** Where to start watching: the lesson watched last (from its saved position), or the one after it when it was
 *  finished; the first lesson for a course never opened. */
export function startAt(course: CourseLike): { lesson: number; position: number } {
  const lessons = course.lessons;
  if (!lessons.length) return { lesson: 0, position: 0 };
  const last = course.progress ? lessons.find((x) => x.idx === course.progress!.last_lesson) : undefined;
  if (!last) return { lesson: lessons[0].idx, position: 0 };
  if (last.progress?.completed) {
    const next = lessons.find((x) => x.idx > last.idx && !x.progress?.completed);
    return { lesson: next ? next.idx : last.idx, position: 0 };
  }
  return { lesson: last.idx, position: resumeFrom(last) };
}

/** 0.90: the lesson the course list marks "Continue here": where `startAt` resumes, only once the course was opened
 *  and while it is not finished (a finished course has nothing to continue). */
export function resumeLesson(course: CourseLike & { progress: { last_lesson: number; completed?: boolean } | null }): number | null {
  if (!course.progress || course.progress.completed || !course.lessons.length) return null;
  return startAt(course).lesson;
}

/** The saved position of a lesson, unless it was finished or stopped within its last 5 seconds (then from 0). */
export function resumeFrom(lesson: LessonLike): number {
  const p = lesson.progress;
  if (!p || p.completed) return 0;
  if (lesson.duration_s && p.position >= lesson.duration_s - 5) return 0;
  return Math.max(0, p.position);
}

/** what the end-of-lesson card offers as "next": the following lesson (null after the course's last
 *  lesson), and whether it opens the next chapter (the card then names that chapter). Nothing starts on its own. */
export function nextOffer(lessons: LessonLike[], idx: number): { idx: number; newChapter: boolean } | null {
  const at = lessons.findIndex((x) => x.idx === idx);
  const next = at >= 0 ? lessons[at + 1] : undefined;
  if (!next) return null;
  return { idx: next.idx, newChapter: next.chapter !== lessons[at].chapter };
}

/** After a change of the course (a lesson trashed, a rescan): the lesson to show, by its file key. When the lesson
 *  shown is gone, the one now at its place in the list (else the last one); null for an empty course. */
export function followLesson<T extends { idx: number; key: string }>(before: T[], after: T[], idx: number): T | null {
  if (!after.length) return null;
  const was = before.find((x) => x.idx === idx);
  const same = was ? after.find((x) => x.key === was.key) : undefined;
  if (same) return same;
  const at = Math.max(0, before.findIndex((x) => x.idx === idx));
  return after[Math.min(at, after.length - 1)];
}

/** the manual lesson order (Edit dialog). `stepLesson`: one place up/down within its chapter (phones);
 *  `dropLesson`: dragged onto another lesson of the same chapter, it takes that one's place. Other chapters never mix. */
export function stepLesson<T extends { rel_path: string; chapter: number }>(items: T[], path: string, step: 1 | -1): T[] {
  const at = items.findIndex((x) => x.rel_path === path);
  const other = items[at + step];
  if (at < 0 || !other || other.chapter !== items[at].chapter) return items;
  const out = items.slice();
  [out[at], out[at + step]] = [out[at + step], out[at]];
  return out;
}

export function dropLesson<T extends { rel_path: string; chapter: number }>(items: T[], path: string, onto: string): T[] {
  const from = items.findIndex((x) => x.rel_path === path);
  const to = items.findIndex((x) => x.rel_path === onto);
  if (from < 0 || to < 0 || from === to || items[from].chapter !== items[to].chapter) return items;
  const out = items.slice();
  const [moved] = out.splice(from, 1);
  out.splice(to, 0, moved);
  return out;
}

export function neighbour(lessons: LessonLike[], idx: number, step: 1 | -1): number | null {
  const at = lessons.findIndex((x) => x.idx === idx);
  const next = lessons[at + step];
  return at >= 0 && next ? next.idx : null;
}

/** Lessons grouped by chapter, in order. */
export function byChapter<T extends { chapter: number }>(lessons: T[], chapters: number): T[][] {
  const out: T[][] = Array.from({ length: Math.max(chapters, 1) }, () => []);
  for (const x of lessons) (out[x.chapter] ?? out[out.length - 1]).push(x);
  return out;
}

/** Where a drop on a chapter goes: the chapter's attachments folder, or the course's for the implicit first chapter
 *  (videos lying directly in the course folder have no folder of their own): null = the course. */
export function dropChapter(chapter: { idx: number; folder: string }): number | null {
  return chapter.folder ? chapter.idx : null;
}

export type KeyAction = "toggle" | "back" | "forward" | "next" | "previous" | "fullscreen" | "captions" | "mute"
  | "faster" | "slower";

/** The player's keyboard shortcuts (YouTube's keys where they exist): Space/K, ←/J, →/L, Shift+N, Shift+P, F, C,
 *  M, > and <. Null for any other key, or while the user types in a field. */
export function keyAction(e: { key: string; shiftKey?: boolean; ctrlKey?: boolean; metaKey?: boolean; altKey?: boolean },
                          typing = false): KeyAction | null {
  if (typing || e.ctrlKey || e.metaKey || e.altKey) return null;
  switch (e.key) {
    case " ":
    case "k":
    case "K":
      return e.shiftKey && e.key !== " " ? null : "toggle";
    case "ArrowLeft":
    case "j":
      return "back";
    case "ArrowRight":
    case "l":
      return "forward";
    case "N":
      return e.shiftKey ? "next" : null;
    case "P":
      return e.shiftKey ? "previous" : null;
    case "f":
    case "F":
      return "fullscreen";
    case "c":
    case "C":
      return "captions";
    case "m":
    case "M":
      return "mute";
    case ">":
      return "faster";
    case "<":
      return "slower";
    default:
      return null;
  }
}

export const SPEEDS = [0.75, 1, 1.25, 1.5, 1.75, 2];

export function stepSpeed(speed: number, dir: 1 | -1): number {
  const at = SPEEDS.indexOf(speed);
  const i = at < 0 ? SPEEDS.indexOf(1) : at;
  return SPEEDS[Math.max(0, Math.min(SPEEDS.length - 1, i + dir))];
}

/** 0.90: the subtitle track shown for a lesson, "off" or the track's `n` as text. The player keeps the LANGUAGE picked
 *  last (`pref`: "off", a language, "" = the unnamed track, null = never picked: the first track), not a track number of
 *  the first lesson, so a lesson with other tracks (or tracks that arrive later) still gets that language; a lesson
 *  without it shows its first track. `picked` = a track chosen by hand on THIS lesson (two tracks of one language). */
export function subtitleTrack(subs: { n: number; lang: string }[], pref: string | null, picked: number | null = null): string {
  if (pref === "off" || !subs.length) return "off";
  if (picked !== null && subs.some((s) => s.n === picked)) return String(picked);
  const hit = pref === null ? subs[0] : subs.find((s) => s.lang === pref) ?? subs[0];
  return String(hit.n);
}

/** 0.90: what a progress save sent and what the server answered (`POST /videos/{id}/progress`): the place it holds now
 *  (`elsewhere`: a newer one of another device). While the answer is awaited the page shows the place sent: `from` is
 *  then the server's time stamp it started from. */
export interface SentProgress { lesson: number; key?: string; position: number; duration?: number; completed?: boolean }
export interface ProgressAnswer {
  position: number;
  /** left out: as it was */
  completed?: boolean;
  updated_at?: string;
  from?: string;
  kept?: boolean;
  elsewhere?: boolean;
  progress?: unknown;
}

/** what the player notes of a lesson, an episode or a saved video (placeKeeper.ts) */
export interface VideoPlace { position: number; duration?: number; completed?: boolean }

/** A saved place with the server's time stamp; one that is only ticked as watched has no place, only the mark. */
export function knownPlayed(p: { position: number; completed?: boolean; updated_at?: string; from?: string } | null):
  { place: VideoPlace | null; stamp: string } {
  if (!p) return { place: null, stamp: "" };
  return { place: p.completed && !p.position ? null : { position: p.position }, stamp: p.from ?? p.updated_at ?? "" };
}

type ProgressCourse = {
  duration_s: number;
  progress: unknown;
  lessons: { idx: number; key: string; duration_s: number; progress: SavedPlace | null }[];
};
export interface SavedPlace { position: number; completed: boolean; updated_at: string; from?: string }

/** The place an answer (or a place on its way) puts into a cached lesson, episode or saved video. */
export function placeOf(answer: ProgressAnswer, old: SavedPlace | null, now = new Date().toISOString()): SavedPlace {
  return {
    position: answer.position,
    completed: answer.completed ?? !!old?.completed,
    updated_at: answer.updated_at ?? (answer.kept && old ? old.updated_at : now),
    ...(answer.from !== undefined ? { from: answer.from } : {}),
  };
}

/** 0.90: the course in the cache with one lesson's saved progress written in (instead of fetching the whole course
 *  again every 10 s while a lesson plays). Null when the lesson is not in the cached course any more (its file changed):
 *  the caller fetches the course then. A length the browser learned is written in like the server does it. */
export function patchProgress<C extends ProgressCourse>(course: C, sent: SentProgress, answer: ProgressAnswer,
                                                        now = new Date().toISOString()): C | null {
  const at = course.lessons.findIndex((x) => x.idx === sent.lesson && (!sent.key || x.key === sent.key));
  if (at < 0) return null;
  const old = course.lessons[at];
  const learned = !old.duration_s && sent.duration && sent.duration > 0 ? Math.round(sent.duration * 1000) / 1000 : 0;
  const lesson = {
    ...old,
    ...(learned ? { duration_s: learned } : {}),
    progress: placeOf(answer, old.progress, now),
  };
  const lessons = course.lessons.slice();
  lessons[at] = lesson;
  return {
    ...course,
    lessons,
    ...(learned ? { duration_s: course.duration_s + learned } : {}),
    ...(answer.progress !== undefined ? { progress: answer.progress } : {}),
  };
}

/** Why the player saved: every 10 s while playing ("tick"), a pause, the lesson's end, a lesson change, "watched". */
export type SaveReason = "tick" | "pause" | "end" | "lesson" | "completed";
/** A pause after this long since the course was last fetched fetches it again (subtitles made meanwhile, ...). */
export const REFETCH_AFTER_MS = 5 * 60_000;

/** 0.90: whether a progress save fetches the whole course again; otherwise the answer is only written into the cache. */
export function refetchAfterSave(reason: SaveReason, sinceFetchMs: number): boolean {
  if (reason === "completed" || reason === "lesson") return true;
  return reason === "pause" && sinceFetchMs >= REFETCH_AFTER_MS;
}

/** 0.90: the Edit dialog sends only the texts the user changed (each one sent is locked against rescans and the AI,
 *  and a dialog opened on an older copy of the course must not write that copy back). Compared as the server stores
 *  them: trimmed, empty = none. */
export function changedTexts(form: { title: string; author: string; description: string },
                             course: { title: string; author: string | null; description: string | null }): Partial<typeof form> {
  const out: Partial<typeof form> = {};
  const norm = (v: string | null | undefined) => (v ?? "").trim();
  if (norm(form.title) !== norm(course.title)) out.title = form.title;
  if (norm(form.author) !== norm(course.author)) out.author = form.author;
  if (norm(form.description) !== norm(course.description)) out.description = form.description;
  return out;
}

/** A file name for an upload that does not collide with the names in `taken` (what the server does too). */
export function freeName(name: string, taken: Set<string>): string {
  if (!taken.has(name)) return name;
  const dot = name.lastIndexOf(".");
  const stem = dot > 0 ? name.slice(0, dot) : name;
  const ext = dot > 0 ? name.slice(dot) : "";
  for (let i = 2; i < 1000; i++) {
    const candidate = `${stem} (${i})${ext}`;
    if (!taken.has(candidate)) return candidate;
  }
  return name;
}

// "01 - Title", "1. Title", "02_ Title", "3) Title": an ordering number with a separator before the title
const ORDER_PREFIX = /^\s*\d{1,4}\s*[-–—._:)]\s+(?=\S)/u;

/** The title of a lesson or a chapter as shown: without the ordering number its file or folder name starts with
 * (the list's order already says it). A title that is only a number, or a number that belongs to the title
 * ("2001 A Space Odyssey", "1.5 Update"), stays as it is. Names on disk and stored titles are not changed. */
export function shownTitle(title: string): string;
export function shownTitle(title: string | null | undefined): string | null | undefined;
export function shownTitle(title: string | null | undefined): string | null | undefined {
  if (!title) return title;
  const rest = title.replace(ORDER_PREFIX, "");
  return rest.trim() ? rest : title;
}

/** A lesson's title as shown: the user's own as typed, the one from the file's name without its ordering number. */
export function lessonTitle(lesson: { title: string; title_own?: boolean }): string {
  return lesson.title_own ? lesson.title : shownTitle(lesson.title);
}
