/**
 * A form over a stored object. `draft` holds only the fields somebody wrote in, so every other field shows what is stored,
 * also when another tab or a job changes it meanwhile; Save sends the fields that are really another value now, never
 * the whole object as this page loaded it. Tests: scripts/test-form-draft.mjs
 */
export function changedFields<T extends object>(draft: Partial<T>, stored: T): Partial<T> {
  return Object.fromEntries(Object.entries(draft).filter(([key, value]) => value !== undefined && value !== stored[key as keyof T])) as Partial<T>;
}

export const isEmpty = (fields: object) => Object.keys(fields).length === 0;
