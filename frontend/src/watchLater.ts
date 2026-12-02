// EXPERIMENTAL Watch later: pure checks shared by the list page and the bookmarklet's window (pages/SaveArticle.tsx).
// The server decides for itself (services/watch_later.parse_url); this only chooses which form to show. Pure:
// scripts/test-watch-later.mjs checks it.

const HOSTS = new Set(["youtube.com", "www.youtube.com", "m.youtube.com"]);
const ID = /^[A-Za-z0-9_-]{11}$/;

export type YoutubeLink =
  | { kind: "video"; id: string; playlist: boolean }
  | { kind: "playlist" }
  | { kind: "channel" }
  | { kind: "other" };

/** What a YouTube address is: one video (with a playlist it was opened from), a playlist alone, a channel, or not a
 *  YouTube address the app takes (music.youtube.com and every other site included). */
export function youtubeLink(url: string): YoutubeLink {
  let u: URL;
  try {
    u = new URL(url);
  } catch {
    return { kind: "other" };
  }
  if ((u.protocol !== "http:" && u.protocol !== "https:") || u.username || u.password) return { kind: "other" };
  const host = u.hostname.toLowerCase().replace(/\.$/, "");
  const playlist = u.searchParams.has("list") && !!u.searchParams.get("list");
  if (host === "youtu.be") {
    const m = /^\/([A-Za-z0-9_-]{11})\/?$/.exec(u.pathname);
    return m ? { kind: "video", id: m[1], playlist } : playlist ? { kind: "playlist" } : { kind: "other" };
  }
  if (!HOSTS.has(host)) return { kind: "other" };
  const path = u.pathname.replace(/\/+$/, "") || "/";
  if (path === "/watch") {
    const v = u.searchParams.get("v") ?? "";
    if (ID.test(v)) return { kind: "video", id: v, playlist };
  }
  const m = /^\/(?:shorts|live|embed|v)\/([A-Za-z0-9_-]{11})$/.exec(path);
  if (m) return { kind: "video", id: m[1], playlist };
  if (path === "/playlist" || playlist) return { kind: "playlist" };
  if (/^\/(?:@[^/]+|channel\/|c\/|user\/)/.test(path)) return { kind: "channel" };
  return { kind: "other" };
}

/** The bookmarklet's window offers Watch later for this address (a video, a Watch later library, an administrator). */
export function offersWatchLater(url: string, hasLibrary: boolean, isAdmin: boolean): boolean {
  return hasLibrary && isAdmin && youtubeLink(url).kind === "video";
}

/** A quality as the picker shows it ("1080p (Full HD)"). */
export function qualityLabel(height: number): string {
  const names: Record<number, string> = { 720: "HD", 1080: "Full HD", 1440: "2K", 2160: "4K" };
  return names[height] ? `${height}p (${names[height]})` : `${height}p`;
}

/** The video's title as YouTube's page names it ("Title - YouTube" -> "Title"; "(3) Title - YouTube" too). */
export function pageTitle(title: string): string {
  return title.replace(/^\(\d+\)\s+/, "").replace(/\s+[-–]\s+YouTube$/, "").trim();
}
