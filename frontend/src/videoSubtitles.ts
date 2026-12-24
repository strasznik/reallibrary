// subtitles of video lessons from the local Whisper server, and "+ New category…" / the AI's new
// category in the course pickers. Pure helpers, checked by scripts/test-video-subtitles.mjs.

export interface SubLike {
  lang: string;
  /** the language the label names (the server's reading of "en-US", "English", "en.2"), "" when none */
  code?: string;
  generated?: boolean;
}

/** The value of the "+ New category…" option: never a category name. */
export const NEW_CATEGORY = "__new_video_category__";

export function isNewCategoryChoice(value: string): boolean {
  return value === NEW_CATEGORY;
}

const fold = (s: string) =>
  s
    .normalize("NFKD")
    .replace(/[̀-ͯ]/g, "")
    .replace(/ł/g, "l")
    .replace(/Ł/g, "L")
    .toLocaleLowerCase()
    .replace(/[-_]/g, " ")
    .replace(/\s+/g, " ")
    .trim();

/** The list's own spelling of ``name`` (case, diacritics and spaces ignored, like the server's ``pick``), else null. */
export function onList(names: string[], name: string): string | null {
  const key = fold(name);
  if (!key) return null;
  return names.find((n) => fold(n) === key) ?? null;
}

/** Save sends ``create_category`` only for the AI's new name still chosen and still not on the list. */
export function needsCreate(names: string[], value: string, proposedNew: string | null): boolean {
  return !!value && !!proposedNew && value === proposedNew && onList(names, value) === null;
}

/** Whether a lesson would be skipped by the job without "overwrite existing" (the server decides; this is the hint):
 * a chosen language skips lessons with subtitles in it ("en.2" and "en-US" count as "en"), automatic detection ("" or "auto")
 * any lesson with subtitles. */
export function hasSubtitlesFor(subs: SubLike[], lang: string): boolean {
  const want = lang.toLowerCase();
  if (!want || want === AUTO_LANGUAGE) return subs.length > 0;
  return subs.some((s) => (s.code || s.lang.toLowerCase().split(".")[0]) === want);
}

// the language select of both "Generate subtitles" dialogs
export const AUTO_LANGUAGE = "auto";

/** The common languages offered first (the server accepts every language Whisper knows). */
export const SUBTITLE_LANGUAGES = ["pl", "en", "de", "fr", "es", "it", "uk", "ru", "ja", "cs", "sk", "nl", "pt"];

/** The dialog's preselection: the course's own language, else the admin default, else automatic. */
export function preselectLanguage(courseLang: string | null | undefined, defaultLang: string | null | undefined): string {
  return (courseLang || defaultLang || AUTO_LANGUAGE).toLowerCase();
}

/** The select's language codes: the common ones, plus the preselected one when it is another language. */
export function languageChoices(selected: string): string[] {
  const s = selected.toLowerCase();
  return s && s !== AUTO_LANGUAGE && !SUBTITLE_LANGUAGES.includes(s) ? [...SUBTITLE_LANGUAGES, s] : SUBTITLE_LANGUAGES;
}

/** "Lessons to do: n of N" of the course dialog for the chosen language. */
export function lessonsToDo(lessons: { subtitles: SubLike[] }[], lang: string, overwrite: boolean): number {
  return lessons.filter((x) => overwrite || !hasSubtitlesFor(x.subtitles, lang)).length;
}

/** How many lessons have subtitles at all (the course page's "Download course subtitles (ZIP)" shows when > 0). */
export function lessonsWithSubtitles(lessons: { subtitles: SubLike[] }[]): number {
  return lessons.filter((x) => x.subtitles.length > 0).length;
}

/** A subtitle track's short label: its language code in capitals, else the given fallback ("" = no label). */
export function subtitleLabel(lang: string, fallback: string): string {
  return lang ? lang.toUpperCase() : fallback;
}

/** What a lesson's file holds (the last probe): "text" = text subtitle streams (extractable), "bitmap" = only picture
 * subtitles (no text without OCR), null = nothing found or not probed yet. */
export function embeddedKind(e: { text: string[]; bitmap: number } | null | undefined): "text" | "bitmap" | null {
  if (!e) return null;
  if (e.text.length) return "text";
  return e.bitmap > 0 ? "bitmap" : null;
}

/** 0..1 of a running subtitle job (null while it waits or knows no total). */
export function jobShare(job: { status: string; progress: number; total: number } | null): number | null {
  if (!job || job.status !== "running" || !job.total) return null;
  return Math.max(0, Math.min(1, job.progress / job.total));
}
