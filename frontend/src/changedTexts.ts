/**
 * What an Edit dialog sends: only the texts that the user changed. Every text sent is locked against rescans and the AI,
 * so an unchanged one must stay out. `opened`: the item as it was when the dialog opened, never the copy the page has read
 * since: what a job wrote meanwhile would look like a change of the user's and be written back. Compared as the server
 * stores them (trimmed, empty = none). Tests: scripts/test-changed-texts.mjs
 */
export function changedTexts<T extends Record<string, string>>(form: T, opened: { [K in keyof T]?: string | null }): Partial<T> {
  const out: Partial<T> = {};
  for (const key of Object.keys(form) as (keyof T)[]) {
    if (form[key].trim() !== (opened[key] ?? "").trim()) out[key] = form[key];
  }
  return out;
}

/** A field that is saved in place, when the item's value went from `before` to `now` (a job, the save of another field):
 *  it follows, but not over something typed and not saved yet. */
export function followedText(text: string, before: string, now: string): string {
  return text.trim() === before.trim() ? now : text;
}
