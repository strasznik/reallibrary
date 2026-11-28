// Podcasts (pages/PodcastPage.tsx, components/Podcasts.tsx): which episodes are shown in which order, which one the
// page opens on, which file of an episode plays, and what may be offered for it. Pure: scripts/test-podcast.mjs.

export type Media = "audio" | "video";

interface MediaLike {
  url: string;
}

export interface EpisodeLike {
  idx: number;
  audio: MediaLike | null;
  video: MediaLike | null;
  extracted?: boolean;
  progress: { position: number; completed: boolean; updated_at: string } | null;
}

/** The episodes as the user reads them: newest first (the default) or oldest first. ``idx`` 0 is the oldest. */
export function shownOrder<T extends { idx: number }>(episodes: T[], oldestFirst: boolean): T[] {
  return [...episodes].sort((a, b) => (oldestFirst ? a.idx - b.idx : b.idx - a.idx));
}

/** The episode the page opens on: the one heard last while it is not finished, else the first in the shown order
 *  that is not finished, else the first shown (null for a podcast without episodes). */
export function startEpisode<T extends EpisodeLike>(shown: T[]): T | null {
  if (!shown.length) return null;
  let last: T | null = null;
  for (const e of shown) {
    if (e.progress && (!last || e.progress.updated_at > last.progress!.updated_at)) last = e;
  }
  if (last && !last.progress!.completed && last.progress!.position > 0) return last;
  return shown.find((e) => !e.progress?.completed) ?? shown[0];
}

/** Which file of an episode plays: the one asked for when the episode has it, else the one it has (a video when it
 *  has both and nothing was asked). */
export function pickMedia(e: EpisodeLike, wanted: Media | null): Media {
  if (wanted === "audio" && e.audio) return "audio";
  if (wanted === "video" && e.video) return "video";
  return e.video ? "video" : "audio";
}

/** "Extract the audio" is offered for a video without its audio file. */
export const canExtract = (e: EpisodeLike) => !!e.video && !e.audio;

/** "Delete the video, keep the audio" only after the app's checked extract, with both files there. */
export const canDeleteVideo = (e: EpisodeLike) => !!e.extracted && !!e.video && !!e.audio;

/** How many episodes "Extract the audio of all videos" would work on. */
export const extractCount = (episodes: EpisodeLike[]) => episodes.filter(canExtract).length;

/** The episode after ``idx`` in the shown order (what plays next), null after the last one. */
export function nextShown<T extends { idx: number }>(shown: T[], idx: number): T | null {
  const at = shown.findIndex((e) => e.idx === idx);
  return at >= 0 ? shown[at + 1] ?? null : null;
}

/** Where to start an episode: its saved position unless it was finished or stopped in its last seconds. */
export function resumeAt(e: { duration_s: number; progress: EpisodeLike["progress"] }): number {
  const p = e.progress;
  if (!p || p.completed) return 0;
  if (e.duration_s && p.position >= e.duration_s - 5) return 0;
  return Math.max(0, p.position);
}

/** The podcast in the cache with one episode's saved position written in (no fetch of the whole podcast per save). */
export function withProgress<T extends { episodes: E[] }, E extends EpisodeLike>(
  detail: T, idx: number, position: number, completed: boolean, at: string): T {
  return { ...detail, episodes: detail.episodes.map((e) => (e.idx === idx ? { ...e, progress: { position, completed, updated_at: at } } : e)) };
}
