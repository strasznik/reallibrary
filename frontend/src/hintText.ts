// A setting's hint in one sentence: the first sentence stays visible, the rest opens under "more". A short hint is
// shown whole. Pure (no React), so scripts/test-hint-text.mjs runs it under Node.

/** words that end with a dot inside a sentence (English and Polish) */
const ABBREVIATIONS = new Set(["e.g.", "i.e.", "etc.", "vs.", "vol.", "no.", "np.", "m.in.", "tzn.", "tj.", "itp.", "itd.", "ang.", "nr.", "ok.", "min.", "maks."]);

/** a hint up to this long is shown whole */
export const SHORT_HINT = 130;

/** The first sentence of ``text`` and the rest ("" = nothing to hide). */
export function splitHint(text: string): { first: string; rest: string } {
  const whole = text.trim();
  if (whole.length <= SHORT_HINT) return { first: whole, rest: "" };
  const ends = /[.!?…][”"»)]*\s+(?=[\p{Lu}“„"(])/gu;
  for (let m = ends.exec(whole); m; m = ends.exec(whole)) {
    const end = m.index + m[0].trimEnd().length;
    const word = whole.slice(0, m.index + 1).split(/[\s(]/).pop() ?? "";
    if (ABBREVIATIONS.has(word.toLowerCase())) continue;
    // a dot inside an open parenthesis ends no sentence of the hint
    const head = whole.slice(0, end);
    if ((head.match(/\(/g) ?? []).length > (head.match(/\)/g) ?? []).length) continue;
    // a word or two ("On:") say nothing alone
    if (head.length < 25) continue;
    return { first: head, rest: whole.slice(end).trim() };
  }
  return { first: whole, rest: "" };
}
