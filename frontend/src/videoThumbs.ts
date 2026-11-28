// frame covers and lesson thumbnails of video courses ("Generate 1 frame" / "Cover from the name").
// Pure helpers for the Edit dialog, the course page and the admin panel, checked by scripts/test-video-thumbs.mjs.

export type CoverMode = "frame" | "name";
/** the Edit dialog's choice: "" = as in the settings */
export type CoverChoice = "" | CoverMode;

/** The mode a course uses now: its own choice, else the admin default. */
export function effectiveCoverMode(course: CoverChoice | null | undefined, fallback: CoverMode | null | undefined): CoverMode {
  if (course === "frame" || course === "name") return course;
  return fallback === "name" ? "name" : "frame";
}

/** Save sends ``cover_mode`` only when the choice changed (sending it locks it; "" unlocks it). */
export function coverModeChanged(choice: CoverChoice, stored: CoverChoice | null | undefined): boolean {
  return choice !== (stored ?? "");
}

/** What the dialog says under the select (English keys of pl.ts): a folder picture wins over both modes. */
export function coverHint(source: string | null | undefined, mode: CoverMode): string {
  if (source === "folder") return "The picture in the course folder is the cover: it always wins over both options.";
  return mode === "frame"
    ? "A frame of the first lesson (the first picture after a black start), made in the background; lessons get small frame thumbnails."
    : "A cover drawn from the title and author; lessons show no frame thumbnails.";
}
