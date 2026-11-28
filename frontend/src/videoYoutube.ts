// "Find on YouTube and download subtitles" for video lessons (backend services/video_youtube.py).
// Pure helpers of the lesson dialog and the course dialog, checked by scripts/test-video-youtube.mjs.

/** "All available" in the language select: every language the author uploaded. */
export const YT_ALL = "all";

/** A YouTube video as the dialogs show it (a search hit, the video named in the file, or the remembered one). */
export interface YtHit {
  id: string;
  title: string;
  channel: string;
  duration_s: number;
  thumbnail: string;
  url?: string;
  /** seconds between the video's length and the file's (null = one of them unknown) */
  diff_s?: number | null;
  /** the id came from the file name */
  from_name?: boolean;
}

export interface YtMatch {
  /** null = the user said this lesson has no YouTube video */
  id: string | null;
  title: string;
  channel: string;
  duration_s: number;
  source: "name" | "search" | "link";
  thumbnail: string | null;
  url: string | null;
  confirmed_at: string | null;
}

export interface YtLesson {
  idx: number;
  key: string;
  title: string;
  duration_s: number;
  name: string;
  name_id: { id: string; form: "bracket" | "dash" | "stem"; thumbnail: string; url: string } | null;
  match: YtMatch | null;
}

export interface YtLookup {
  results: YtHit[];
  preselect: string | null;
  name_id: { id: string; form: string; confirmed: boolean | null } | null;
  name_error: string | null;
  queries: string[];
}

/** One row of the course dialog: the lesson, what was found for it, the choice and whether it is ticked. */
export interface YtRow {
  lesson: YtLesson;
  /** the hits of the last lookup (the remembered video first when there is one) */
  results: YtHit[];
  /** the chosen video id, "" = no YouTube video, null = nothing chosen yet */
  choice: string | null;
  checked: boolean;
  state: "remembered" | "declined" | "name" | "found" | "picked" | "unsure" | "nothing" | "error" | "new";
  error?: string;
  searched: boolean;
}

/** A remembered video as a hit (for the lists). */
export function matchHit(m: YtMatch): YtHit | null {
  if (!m.id) return null;
  return { id: m.id, title: m.title, channel: m.channel, duration_s: m.duration_s, thumbnail: m.thumbnail ?? "", url: m.url ?? undefined };
}

/** The course dialog's first state of a lesson, before any request to YouTube: a remembered video is ticked; a
 * lesson the user said has none stays unticked; an id in the file name is waiting for its check ("name"). */
export function initialRow(lesson: YtLesson): YtRow {
  const m = lesson.match;
  if (m && m.id) {
    const h = matchHit(m);
    return { lesson, results: h ? [h] : [], choice: m.id, checked: true, state: "remembered", searched: false };
  }
  if (m && !m.id) return { lesson, results: [], choice: "", checked: false, state: "declined", searched: false };
  if (lesson.name_id) return { lesson, results: [], choice: null, checked: false, state: "name", searched: false };
  return { lesson, results: [], choice: null, checked: false, state: "new", searched: false };
}

/** Which rows "Find on YouTube" asks about: the ones with no remembered choice (an id from the name is checked too). */
export function needsLookup(row: YtRow): boolean {
  return !row.searched && (row.state === "name" || row.state === "new");
}

/** A row after its lookup: the preselected hit is chosen and ticked (an id from the name that YouTube's length
 * confirms, or the search hit within 2 s); otherwise the hits are offered and the row stays unticked. */
export function rowAfterLookup(row: YtRow, res: YtLookup): YtRow {
  const choice = res.preselect;
  const state: YtRow["state"] = choice
    ? (res.results.find((r) => r.id === choice)?.from_name ? "name" : "found")
    : res.results.length ? "unsure" : "nothing";
  return { ...row, results: res.results, choice, checked: !!choice, state, searched: true, error: undefined };
}

/** The user picks another hit (or "" = no YouTube video): a video is ticked, "none" unticked. */
export function chooseHit(row: YtRow, id: string): YtRow {
  if (id === "") return { ...row, choice: "", checked: false, state: "declined" };
  const h = row.results.find((x) => x.id === id);
  const state: YtRow["state"] = row.lesson.match?.id === id ? "remembered" : h?.from_name ? "name" : "picked";
  return { ...row, choice: id, checked: true, state };
}

/** 0.90: "No YouTube video for this lesson" picked in the course dialog is remembered at once (like the lesson dialog
 *  does), not only shown: the body of `PUT /videos/{id}/youtube/match`, or null when nothing needs saving (another
 *  video picked: "Download" remembers it; "none" remembered already). */
export function declineBody(row: YtRow, id: string): { idx: number; key: string; video_id: string } | null {
  if (id !== "") return null;
  if (row.lesson.match && !row.lesson.match.id) return null;
  return { idx: row.lesson.idx, key: row.lesson.key, video_id: "" };
}

/** The rows "Download" sends: ticked, with a video. Hits not remembered yet carry their facts (stored on confirm). */
export function downloadRows(rows: YtRow[]): { idx: number; key: string; video_id?: string; title?: string; channel?: string; duration_s?: number; source?: string }[] {
  return rows
    .filter((r) => r.checked && r.choice)
    .map((r) => {
      const h = r.results.find((x) => x.id === r.choice);
      if (r.state === "remembered" && r.lesson.match?.id === r.choice) return { idx: r.lesson.idx, key: r.lesson.key };
      return {
        idx: r.lesson.idx, key: r.lesson.key, video_id: r.choice!, title: h?.title ?? "", channel: h?.channel ?? "",
        duration_s: h?.duration_s ?? 0, source: h?.from_name ? "name" : "search",
      };
    });
}

/** "0:31 (+1.5 s)": a video's length and how far it is from the file's. */
export function lengthText(seconds: number, diff: number | null | undefined, clock: (s: number) => string): string {
  if (!seconds) return "";
  if (diff === null || diff === undefined) return clock(seconds);
  return `${clock(seconds)} (±${diff < 10 ? diff.toFixed(1) : Math.round(diff)} s)`;
}

/** Whether a hit's length is within the 2 s tolerance set for the preselection. */
export function closeLength(diff: number | null | undefined): boolean {
  return diff !== null && diff !== undefined && diff <= 2;
}

/** A subtitle track's name in the player and the lists: YouTube's automatic captions carry "YT auto", YouTube's
 * machine translations the translated "YT translation" (``translated`` = t("YT translation")). */
export function trackName(label: string, sub: { yt_auto?: boolean; yt_translated?: boolean }, translated = "YT translation"): string {
  if (sub.yt_translated) return `${label} · ${translated}`;
  return sub.yt_auto ? `${label} · YT auto` : label;
}

/** The language select's value -> the request's "language" ("auto", "all" or a code). */
export function requestLanguage(value: string): string {
  return (value || "auto").toLowerCase();
}
