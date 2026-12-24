/**
 * What a field for a price holds: null for an empty one ("no price"), the number (a decimal comma is one too), or
 * undefined when the text is no number. `Number("2,5 USD")` is NaN, which goes out as null: a slip of the finger would
 * remove the price instead of being refused. Tests: scripts/test-decimal-field.mjs
 */
export function decimalNumber(text: string): number | null | undefined {
  const digits = text.trim().replace(",", ".");
  if (!digits) return null;
  return /^(\d+\.?\d*|\.\d+)$/.test(digits) ? Number(digits) : undefined;
}
