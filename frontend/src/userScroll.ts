/**
 * Whether a scroll is the user's. In the vertical reader pictures arrive and go, and a browser that does not hold its
 * place then (no scroll anchoring) shows other pages although nobody scrolled: those pages were not read.
 *
 * A scroll is the user's when it follows the wheel, a finger, a key or the held scrollbar, and as long as it runs on
 * from there without a pause (a phone's momentum). Times are the events' own (`timeStamp`), so a busy page changes
 * nothing.
 */
export const RUNS_ON_MS = 500;

export class UserScroll {
  private last = -Infinity;
  private held = false;
  get holding(): boolean {
    return this.held;
  }

  /** wheel, finger or key */
  input(at: number): void {
    this.last = at;
  }

  /** the mouse button pressed on the scrolled area or its scrollbar, and let go */
  hold(down: boolean, at: number): void {
    if (down || this.held) this.last = at;
    this.held = down;
  }

  /** a scroll event: the user's? */
  scrolled(at: number): boolean {
    if (!this.held && at - this.last > RUNS_ON_MS) return false;
    this.last = at;
    return true;
  }
}

/** Calls `onScroll` for the scrolls of `area` that are the user's, and `onTry` when the user scrolls by wheel or finger,
 *  also where nothing moves. Returns the function that stops it. */
export function watchUserScroll(area: HTMLElement | Window, scroll: UserScroll, onScroll: () => void, onTry?: () => void): () => void {
  const input = (e: Event) => {
    scroll.input(e.timeStamp);
    if (e.type !== "keydown") onTry?.();
  };
  // a scrollbar let go sends no event of its own in every browser: the next move of the mouse tells
  const hold = (e: Event) => {
    const p = e as PointerEvent;
    scroll.hold(p.pointerType === "mouse" && p.buttons > 0 && (e.type === "pointerdown" || scroll.holding), e.timeStamp);
  };
  const scrolled = (e: Event) => scroll.scrolled(e.timeStamp) && onScroll();
  const on: [HTMLElement | Window, string, (e: Event) => unknown][] = [
    [area, "wheel", input], [area, "touchmove", input], [window, "keydown", input],
    [area, "pointerdown", hold], [window, "pointermove", hold], [window, "pointerup", hold],
    [area, "scroll", scrolled],
  ];
  for (const [target, type, listener] of on) target.addEventListener(type, listener, { passive: true });
  return () => {
    for (const [target, type, listener] of on) target.removeEventListener(type, listener);
  };
}
