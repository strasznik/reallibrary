// 0.74: Admin -> Metadata and AI, "Automatic filling of new items": ONE choice over the switches
// of "Where the data comes from". The preset is COMPUTED from the stored settings (no new setting): a mix that matches
// no preset shows as "Custom" and nothing is rewritten. Choosing a preset saves only the switches that differ, in one
// request. Pure (no React, no i18n import), so scripts/test-settings-presets.mjs runs it under Node.
import type { Settings } from "./api";

export type PresetId = "off" | "isbn" | "ai" | "ai_cv" | "cv_first";
export type PresetKey = "auto_ai_fill" | "auto_ai_publishers" | "auto_ai_run_check" | "comicvine_auto" | "isbn_lookup_auto" | "metadata_order";
export type PresetValues = Partial<Record<PresetKey, boolean | string>>;

export interface Preset {
  id: PresetId;
  label: string;
  hint: string;
  /** the switches this preset sets; a key left out is not part of it (kept as it is) */
  values: PresetValues;
}

const AI_ON = { auto_ai_fill: true, auto_ai_publishers: true, auto_ai_run_check: true } as const;

export const PRESETS: Preset[] = [
  {
    id: "off",
    label: "Off",
    hint: "Nothing fills new items by itself: no AI, no ComicVine, no ISBN lookup. Matching and AI assist by hand stay available.",
    values: { auto_ai_fill: false, auto_ai_publishers: false, auto_ai_run_check: false, comicvine_auto: false, isbn_lookup_auto: false },
  },
  {
    // what the setup wizard leaves with "No AI" and "No ComicVine" (the ISBN lookup preselected)
    id: "isbn",
    label: "ISBN lookup only",
    hint: "No AI and no ComicVine: new items keep what their files and names say; books with an ISBN are completed from the online catalogues.",
    values: { auto_ai_fill: false, auto_ai_publishers: false, auto_ai_run_check: false, comicvine_auto: false, isbn_lookup_auto: true },
  },
  {
    id: "ai",
    label: "AI only",
    hint: "The AI fills new comics, manga and books; ComicVine is asked only by hand.",
    values: { ...AI_ON, comicvine_auto: false, isbn_lookup_auto: true },
  },
  {
    id: "ai_cv",
    label: "AI + ComicVine",
    hint: "The AI fills new items first; ComicVine fills what the AI left empty or was unsure about. The default.",
    values: { ...AI_ON, comicvine_auto: true, isbn_lookup_auto: true, metadata_order: "ai_first" },
  },
  {
    id: "cv_first",
    label: "ComicVine first",
    hint: "New comics are matched on ComicVine first; the AI fills what ComicVine cannot find.",
    values: { ...AI_ON, comicvine_auto: true, isbn_lookup_auto: true, metadata_order: "comicvine_first" },
  },
];

/** every key some preset sets */
export const PRESET_KEYS: PresetKey[] = ["auto_ai_fill", "auto_ai_publishers", "auto_ai_run_check", "comicvine_auto", "isbn_lookup_auto", "metadata_order"];

/** a key's value as the app reads it (a setting missing from an older server has its default) */
export function effective(s: Partial<Settings>, key: PresetKey): boolean | string {
  switch (key) {
    case "auto_ai_run_check":
      return s.auto_ai_run_check ?? true;
    case "isbn_lookup_auto":
      return s.isbn_lookup_auto ?? true;
    case "metadata_order":
      return s.metadata_order ?? "ai_first";
    default:
      return !!s[key];
  }
}

/** The preset the stored settings match, or "custom". */
export function currentPreset(s: Partial<Settings>): PresetId | "custom" {
  const hit = PRESETS.find((p) => Object.entries(p.values).every(([k, v]) => effective(s, k as PresetKey) === v));
  return hit ? hit.id : "custom";
}

/** The switches the choice made now stands for (none for "custom": a mix of one's own). */
export function presetKeysInUse(s: Partial<Settings>): PresetKey[] {
  return currentPreset(s) === "custom" ? [] : PRESET_KEYS;
}

export interface PresetChange {
  key: PresetKey;
  from: boolean | string;
  to: boolean | string;
}

/** What choosing ``id`` changes: the switches that differ now (in PRESET_KEYS order) and the body of the one save. */
export function presetChanges(s: Partial<Settings>, id: PresetId): { changes: PresetChange[]; patch: PresetValues } {
  const preset = PRESETS.find((p) => p.id === id);
  if (!preset) throw new Error(`unknown preset ${id}`);
  const changes: PresetChange[] = [];
  const patch: PresetValues = {};
  for (const key of PRESET_KEYS) {
    if (!(key in preset.values)) continue;
    const to = preset.values[key]!;
    const from = effective(s, key);
    if (from !== to) {
      changes.push({ key, from, to });
      patch[key] = to;
    }
  }
  return { changes, patch };
}
