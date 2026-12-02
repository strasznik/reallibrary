// EXPERIMENTAL Watch later: the list's display styles, as a small registry so a new style is one entry here plus its
// renderer in components/WatchLater.tsx (STYLE_VIEWS), never an if/else in the page. The install's default comes from
// the setting watch_later_style (Admin -> Settings, the setup wizard); each user's own pick on the list page is
// remembered in this browser (localStorage), like the library page's Covers layout. Pure (no React, no i18n):
// scripts/test-watch-styles.mjs checks it. The server keeps the same names (services/watch_later.STYLES).

export type Storage_ = Pick<Storage, "getItem" | "setItem" | "removeItem">;

export interface WatchStyle {
  id: string;
  /** English label, translated with t() where shown */
  label: string;
  /** one line for the setting's hint and the switch's tooltip */
  hint: string;
  /** the icon's name in lucide-react (WatchLater.tsx maps it) */
  icon: "list" | "grid";
  /** a grid of cards (the page asks for more rows at a time) */
  grid: boolean;
}

export const WATCH_STYLES: readonly WatchStyle[] = [
  {
    id: "study",
    label: "Study",
    hint: "Rows: the thumbnail on the left; the title, the address and the start of the description on the right",
    icon: "list",
    grid: false,
  },
  {
    id: "video",
    label: "Video",
    hint: "A grid of thumbnails with small titles under them, like a video site",
    icon: "grid",
    grid: true,
  },
];

export const DEFAULT_STYLE = WATCH_STYLES[0].id;

export function styleById(id: string | null | undefined): WatchStyle | undefined {
  return WATCH_STYLES.find((s) => s.id === id);
}

/** The style to show: the user's remembered pick when it still exists, else the install's default, else the first. */
export function chosenStyle(remembered: string | null | undefined, installDefault: string | null | undefined): WatchStyle {
  return styleById(remembered) ?? styleById(installDefault) ?? WATCH_STYLES[0];
}

export const styleKey = (userId: number) => `rl-watch-style:${userId}`;

export function readStyle(storage: Storage_ | undefined, key: string): string | null {
  try {
    const v = storage?.getItem(key) ?? null;
    return styleById(v) ? v : null;
  } catch {
    return null;
  }
}

/** Remembers the user's pick; picking the install's default forgets it (the page then follows the setting again). */
export function writeStyle(storage: Storage_ | undefined, key: string, id: string, installDefault: string | null | undefined): void {
  try {
    if (!styleById(id)) return;
    if (id === (styleById(installDefault)?.id ?? DEFAULT_STYLE)) storage?.removeItem(key);
    else storage?.setItem(key, id);
  } catch {
    /* storage unavailable: the pick lasts until the page is left */
  }
}

/** "12:05", "1:02:03" (YouTube's way), "" for an unknown length. */
export function duration(seconds: number | null | undefined): string {
  const s = Math.round(Number(seconds) || 0);
  if (s <= 0) return "";
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

/** "youtube.com · Aa1Bb2Cc3Dd": the address as the list shows it (the domain and the video's id). */
export function shortAddress(url: string, videoId: string): string {
  let host = "youtube.com";
  try {
    host = new URL(url).hostname.replace(/^www\./, "") || host;
  } catch {
    /* the default host */
  }
  return videoId ? `${host} · ${videoId}` : host;
}

/** How far the user got, 0..1 (0 when the length is not known). */
export function watchedShare(position: number, durationS: number): number {
  if (!durationS || durationS <= 0 || !position || position <= 0) return 0;
  return Math.max(0, Math.min(1, position / durationS));
}
