// 0.77 (less noise): several jobs started in a row (Admin -> Tools) give one toast "5 jobs added to the queue:
// a, b, c" instead of five identical "Job queued" toasts. Pure parts, checked by scripts/test-queued-toasts.mjs.
export type Translate = (text: string, params?: Record<string, string | number | null | undefined>) => string;

/** The text of one grouped toast. */
export function queuedText(names: string[], t: Translate): string {
  if (names.length === 1) return t("Job queued: {name}", { name: names[0] });
  return t("{n} jobs added to the queue: {names}", { n: names.length, names: names.join(", ") });
}

/** Collects names for ``delay`` ms after the first one, then calls ``flush`` once with all of them. */
export function createBatcher(delay: number, flush: (names: string[]) => void, timers: { set: (fn: () => void, ms: number) => ReturnType<typeof setTimeout>; clear: (id: ReturnType<typeof setTimeout>) => void } = {
    // wrapped: a browser's setTimeout called as a method of another object throws "Illegal invocation"
    set: (fn, ms) => setTimeout(fn, ms),
    clear: (id) => clearTimeout(id),
  }) {
  let names: string[] = [];
  let timer: ReturnType<typeof setTimeout> | null = null;
  return (name: string) => {
    names.push(name);
    if (timer != null) timers.clear(timer);
    timer = timers.set(() => {
      const out = names;
      names = [];
      timer = null;
      flush(out);
    }, delay);
  };
}
