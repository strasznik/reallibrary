/**
 * A text that is saved when its field loses focus. `draft`: what was typed, null while nobody typed: the field then
 * shows what is stored, also when that changes under it (another tab, a job), and leaving it saves nothing.
 * Tests: scripts/test-saved-text.mjs
 */
export function textToSave(draft: string | null, stored: string): string | null {
  const text = draft?.trim();
  return text === undefined || text === stored.trim() ? null : text;
}
