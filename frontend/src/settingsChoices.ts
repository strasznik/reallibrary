// One control over two stored settings (settingsRegistry.ts ALSO): which choice the stored values make and what a choice
// saves. A mix that no choice makes keeps an entry of its own while it is stored ("odd"), so nothing is rewritten until
// the user picks something. Pure (no React, no i18n import), so scripts/test-settings-choices.mjs runs it under Node.
import type { Settings } from "./api";

export interface Choice {
  id: string;
  label: string;
  /** what it saves */
  values: Partial<Settings>;
  /** shown only while the stored values are this mix */
  odd?: boolean;
}

export const CHOICES = {
  watch_enabled: [
    { id: "events", label: "At once", values: { watch_enabled: true, watch_force_polling: false } },
    { id: "polling", label: "By checking the folders", values: { watch_enabled: true, watch_force_polling: true } },
    { id: "off", label: "Only when I scan", values: { watch_enabled: false } },
  ],
  write_comicinfo: [
    { id: "off", label: "No", values: { write_comicinfo: false, comicinfo_convert: false } },
    { id: "cbz", label: "Into CBZ files", values: { write_comicinfo: true, comicinfo_convert: false } },
    { id: "convert", label: "Into all, CBR and CB7 become CBZ", values: { write_comicinfo: true, comicinfo_convert: true } },
    { id: "tool", label: "Only with the tool, CBR and CB7 become CBZ", values: { write_comicinfo: false, comicinfo_convert: true }, odd: true },
  ],
  auto_disk_cleanup: [
    { id: "off", label: "Off", values: { auto_disk_cleanup: false } },
    { id: "junk", label: "Junk and empty folders", values: { auto_disk_cleanup: true, auto_tidy_folders: false } },
    { id: "tidy", label: "Also move files into their folders", values: { auto_disk_cleanup: true, auto_tidy_folders: true } },
  ],
  ocr_enabled: [
    { id: "on", label: "On", values: { ocr_enabled: true, detect_language_ocr: true } },
    { id: "off", label: "Off", values: { ocr_enabled: false, detect_language_ocr: false } },
    { id: "issues", label: "Only the collected issues", values: { ocr_enabled: true, detect_language_ocr: false }, odd: true },
    { id: "language", label: "Only the language", values: { ocr_enabled: false, detect_language_ocr: true }, odd: true },
  ],
  description_language_mode: [
    { id: "en", label: "English", values: { description_language_mode: "app", auto_ai_language: "en" } },
    { id: "pl", label: "Polish", values: { description_language_mode: "app", auto_ai_language: "pl" } },
    { id: "publication", label: "The publication's own language", values: { description_language_mode: "publication" } },
  ],
} satisfies Record<string, Choice[]>;

export type ChoiceKey = keyof typeof CHOICES;

/** The choice the stored values make (undefined: none, e.g. a language this list does not have). */
export function currentChoice(key: ChoiceKey, s: Partial<Settings>): Choice | undefined {
  return (CHOICES[key] as Choice[]).find((c) => Object.entries(c.values).every(([k, v]) => (s as Record<string, unknown>)[k] === v));
}

/** The choices to show: an odd mix only while it is the stored one. */
export function shownChoices(key: ChoiceKey, s: Partial<Settings>): Choice[] {
  const now = currentChoice(key, s);
  return (CHOICES[key] as Choice[]).filter((c) => !c.odd || c.id === now?.id);
}
