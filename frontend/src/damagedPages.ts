/**
 * One damaged page never ends the reading: the reader says so in its place and goes on, and Diagnostics names the
 * pages (the server's part: services/unreadable.py).
 */
export const PAGE_DAMAGED = "This page is damaged";

/** Whether a page that did not show is damaged in the file (the server says 422), so asking for it again is no use. */
export async function pageIsDamaged(url: string, ask: (url: string) => Promise<{ status: number }> = fetch): Promise<boolean> {
  try {
    return (await ask(url)).status === 422;
  } catch {
    return false;
  }
}

/** [5, 8, 9, 10] -> "5, 8–10" */
export function pageRanges(pages: number[]): string {
  const runs: [number, number][] = [];
  for (const n of [...new Set(pages)].sort((a, b) => a - b)) {
    const last = runs.at(-1);
    if (last && last[1] === n - 1) last[1] = n;
    else runs.push([n, n]);
  }
  return runs.map(([a, b]) => (a === b ? `${a}` : b === a + 1 ? `${a}, ${b}` : `${a}–${b}`)).join(", ");
}
