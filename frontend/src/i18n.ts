// Minimal gettext-style i18n: English text is the key, other languages map it.
// Usage: t("Continue reading"), t("Page {n} of {total}", { n: 3, total: 20 }).
import { useSyncExternalStore } from "react";
import { pl } from "./locales/pl";
import { pickForm } from "./plural";

export type Lang = "en" | "pl";
export const LANGS: { code: Lang; label: string }[] = [
  { code: "en", label: "English" },
  { code: "pl", label: "Polski" },
];

const KEY = "rc-lang";
const DICTS: Record<Lang, Record<string, string>> = { en: {}, pl };

function initial(): Lang {
  try {
    const v = localStorage.getItem(KEY);
    if (v === "en" || v === "pl") return v;
  } catch {
    /* storage unavailable */
  }
  return "en";
}

let current: Lang = initial();
document.documentElement.lang = current;
const listeners = new Set<() => void>();

export function setLang(lang: Lang) {
  current = lang;
  try {
    localStorage.setItem(KEY, lang);
  } catch {
    /* storage unavailable */
  }
  document.documentElement.lang = lang;
  listeners.forEach((fn) => fn());
}

export function getLang(): Lang {
  return current;
}

export function locale(): string {
  return current === "pl" ? "pl-PL" : "en-GB";
}

export function t(text: string, params?: Record<string, string | number | null | undefined>): string {
  let out = DICTS[current][text] ?? text;
  // an entry with plural forms read with a count picks its form here too ("{n} files" -> "2 pliki")
  if (typeof params?.n === "number" && out.includes("|")) out = pickForm(out, params.n);
  if (params) out = out.replace(/\{(\w+)\}/g, (m, k: string) => (params[k] != null ? String(params[k]) : m));
  return out;
}

/** 0.46: a count with its noun. ``one`` for 1; ``other`` for the rest, whose Polish entry may hold two forms
 *  "few|many" (2-4, 22-24, … "komiksy"; the rest "komiksów"): t("{n} comics in all") -> "{n} komiksy|{n} komiksów". */
export function tn(n: number, one: string, other: string): string {
  return n === 1 ? t(one, { n }) : pickForm(t(other, { n }), n);
}

export function useLang(): [Lang, (l: Lang) => void] {
  const lang = useSyncExternalStore(
    (fn) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    getLang,
  );
  return [lang, setLang];
}
