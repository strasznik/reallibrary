/**
 * What a field for a whole number holds: null for an empty one ("no value"), the number, or undefined when the text is
 * no whole number from `min` to `max`. `Number("2016a")` is NaN, which goes out as null: a slip of the finger would
 * clear the value instead of being refused. Tests: scripts/test-number-field.mjs
 */
export function wholeNumber(text: string, min: number, max: number): number | null | undefined {
  const digits = text.trim();
  if (!digits) return null;
  if (!/^\d{1,9}$/.test(digits)) return undefined;
  const n = Number(digits);
  return n >= min && n <= max ? n : undefined;
}
