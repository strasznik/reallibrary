// 0.48: how comic archives dropped onto a series join it (Issue / TPB / Omnibus / Manga
// volume / Special, with a number and a year per file), and the toast after a special is made regular again.
// Pure (``t`` is passed in), so scripts/test-series-drop.mjs checks it with Node.

type Translate = (text: string, params?: Record<string, string | number | null | undefined>) => string;

/** "special" or one of the formats the server offers for the library (POST /series/{id}/upload-guess "choices") */
export type DropAs = string;

/** One file's defaults from its name (the server's variants.drop_guess). */
export interface DropGuess {
  name: string;
  format: string | null;
  special: boolean;
  number: string | null;
  year: number | null;
}

/** What the dialog starts with for all the files: the most common guess ("special" counts as one), ties go to the
 *  first file's; a format the library does not offer falls back to its first choice. */
export function defaultDropAs(guesses: DropGuess[], choices: string[]): DropAs {
  const votes = new Map<string, number>();
  const asOf = (g: DropGuess) => (g.special ? "special" : g.format && choices.includes(g.format) ? g.format : choices[0] ?? "special");
  for (const g of guesses) votes.set(asOf(g), (votes.get(asOf(g)) ?? 0) + 1);
  let best: string | null = null;
  for (const g of guesses) {
    const key = asOf(g);
    if (best === null || (votes.get(key) ?? 0) > (votes.get(best) ?? 0)) best = key;
  }
  return best ?? choices[0] ?? "special";
}

/** A year typed into the dialog: a whole number 1..9999, else none (the file's own year stays). */
export function cleanYear(text: string): number | null {
  const s = text.trim();
  if (!/^\d{1,4}$/.test(s)) return null;
  const y = Number(s);
  return y >= 1 ? y : null;
}

/** The upload address of one comic archive with the user's choice (PUT /series/{id}/upload, kind "comic"). An
 *  empty number or year is left out: the file's own stays. */
export function dropUrl(seriesId: number, fileName: string, as: DropAs, number: string, year: string): string {
  const q = new URLSearchParams({ name: fileName, kind: "comic", special: as === "special" ? "true" : "false" });
  if (as !== "special") q.set("format", as);
  if (number.trim()) q.set("number", number.trim());
  const y = cleanYear(year);
  if (y !== null) q.set("year", String(y));
  return `/api/series/${seriesId}/upload?${q.toString()}`;
}

/** The formats a special may become again on the comic page ("Regular as:"), the server's variants.DROP_FORMATS;
 *  its current format first when it is another one (a one-shot stays a one-shot unless the user picks). */
export function regularChoices<F extends string>(current: F, libraryKind: string | null | undefined): F[] {
  const offered = (libraryKind === "manga" ? ["manga", "issue", "tpb", "omnibus"] : ["issue", "annual", "tpb", "omnibus"]) as F[];
  return offered.includes(current) ? offered : [current, ...offered];
}

/** The toast after "Special: yes" was switched off: what the comic is now (not "a regular issue" for a TPB). */
export function regularToast(format: string, libraryKind: string | null | undefined, t: Translate): string {
  if (libraryKind === "manga" && format === "issue") return t("Now a regular chapter");
  switch (format) {
    case "issue":
      return t("Now a regular issue");
    case "tpb":
      return t("Now a regular volume (TPB)");
    case "omnibus":
      return t("Now a regular volume (Omnibus)");
    case "manga":
      return t("Now a regular manga volume");
    case "one_shot":
      return t("Now a regular one-shot");
    case "annual":
      return t("Now a regular annual");
    default:
      return t("Now a regular comic");
  }
}
