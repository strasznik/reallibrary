import { useSyncExternalStore } from "react";

export type ThemeChoice = "system" | "light" | "dark";
export type Palette = "paper" | "graphite" | "sage" | "dusk";

const KEY = "rc-theme";
const PALETTE_KEY = "rc-palette";

export interface PaletteSwatch {
  bg: string;
  card: string;
  accent: string;
  fg: string;
  muted: string;
}

/** the colour palettes ([data-palette] in styles.css; "paper" = the colours before palettes).
 *  `bg` = the page background of each mode, also the browser's theme-color. Checked by scripts/test-palettes.mjs. */
export const PALETTES: { id: Palette; name: string; hint: string; light: PaletteSwatch; dark: PaletteSwatch }[] = [
  { id: "paper", name: "Paper", hint: "Warm paper white with a red accent (the original colours).",
    light: { bg: "#f6f5f2", card: "#ffffff", accent: "#cc3b40", fg: "#1b1c1f", muted: "#6a6c73" },
    dark: { bg: "#111214", card: "#1a1b1f", accent: "#ef5a5f", fg: "#ececee", muted: "#9a9ca5" } },
  { id: "graphite", name: "Graphite", hint: "Cool neutral greys with an indigo accent; crisp and minimal.",
    light: { bg: "#f7f7f8", card: "#ffffff", accent: "#5546d4", fg: "#18181b", muted: "#5b5c66" },
    dark: { bg: "#0e0f12", card: "#17181c", accent: "#a39cf7", fg: "#ededf0", muted: "#9d9fab" } },
  { id: "sage", name: "Sage", hint: "Soft sage green on warm off-white; calm and earthy.",
    light: { bg: "#f4f5f0", card: "#fcfcf9", accent: "#3d6a4d", fg: "#1c211d", muted: "#566055" },
    dark: { bg: "#121613", card: "#1a201c", accent: "#8fbf9b", fg: "#e6ebe5", muted: "#9aa699" } },
  { id: "dusk", name: "Dusk", hint: "Muted lavender and mauve; cosy, especially in the dark.",
    light: { bg: "#f6f3f5", card: "#fffcfe", accent: "#764a94", fg: "#221d24", muted: "#605764" },
    dark: { bg: "#17141b", card: "#201c25", accent: "#c7a6e6", fg: "#ece6f0", muted: "#a59cae" } },
];

const isPalette = (v: unknown): v is Palette => PALETTES.some((p) => p.id === v);

function read(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null; // storage unavailable
  }
}

function write(key: string, value: string | null) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    /* storage unavailable */
  }
}

function readChoice(): ThemeChoice {
  const v = read(KEY);
  return v === "light" || v === "dark" || v === "system" ? v : "system";
}

// one store for the whole page: every switch (Account, the menu, the wizard, the reader) sees the same choice at once
let choice: ThemeChoice = readChoice();
const stored = read(PALETTE_KEY);
let own: Palette | null = isPalette(stored) ? stored : null;
const DEFAULT_KEY = "rc-palette-default"; // the instance default seen last (index.html applies it before paint)
const seen = read(DEFAULT_KEY);
let instanceDefault: Palette = isPalette(seen) ? seen : "paper";
const listeners = new Set<() => void>();
let version = 0;

const isDark = (c: ThemeChoice) => c === "dark" || (c === "system" && matchMedia("(prefers-color-scheme: dark)").matches);

// the setup wizard's palette question shows its answer at once, over the browser's own palette and the
// instance default (which stays "paper" on the server until Finish); null = no preview
let preview: Palette | null = null;

/** The palette shown now: the wizard's preview, else the user's own, else the instance default. */
export function currentPalette(): Palette {
  return preview ?? own ?? instanceDefault;
}

function apply() {
  const dark = isDark(choice);
  const palette = currentPalette();
  const root = document.documentElement;
  root.dataset.theme = dark ? "dark" : "light";
  if (palette === "paper") delete root.dataset.palette;
  else root.dataset.palette = palette;
  const swatch = PALETTES.find((p) => p.id === palette)!;
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", dark ? swatch.dark.bg : swatch.light.bg);
}

function changed() {
  version += 1;
  apply();
  listeners.forEach((fn) => fn());
}

function subscribe(fn: () => void) {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

if (typeof window !== "undefined") {
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    if (choice === "system") changed();
  });
  apply();
}

export function setThemeChoice(c: ThemeChoice) {
  write(KEY, c);
  choice = c;
  changed();
}

/** The user's own palette on this device; null = follow the instance default (Admin). */
export function setOwnPalette(p: Palette | null) {
  write(PALETTE_KEY, p);
  own = p;
  changed();
}

export function ownPalette(): Palette | null {
  return own;
}

export function instancePalette(): Palette {
  return instanceDefault;
}

/** The instance default from /auth/status or /setup/status (setting default_palette). */
export function setInstancePalette(p: string | null | undefined) {
  const next = isPalette(p) ? p : "paper";
  if (next === instanceDefault) return;
  instanceDefault = next;
  write(DEFAULT_KEY, next);
  changed();
}

/** the setup wizard's preview (not stored: a reload shows the draft's answer again); null ends it. */
export function setPreviewPalette(p: string | null) {
  const next = isPalette(p) ? p : null;
  if (next === preview) return;
  preview = next;
  changed();
}

export function useTheme(): [ThemeChoice, (c: ThemeChoice) => void] {
  useSyncExternalStore(subscribe, () => version);
  return [choice, setThemeChoice];
}

/** Re-renders on every palette or theme change: the palette shown and whether it is dark. */
export function useLook(): { palette: Palette; dark: boolean } {
  useSyncExternalStore(subscribe, () => version);
  return { palette: currentPalette(), dark: isDark(choice) };
}
