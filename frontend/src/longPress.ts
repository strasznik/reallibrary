// A long press on a cover (touch, pen or a held mouse button) starts the bulk selection with that card ticked.
// Pure logic: scripts/test-long-press.mjs checks it; components/useLongPress.ts binds it to pointer events.

export const PRESS_MS = 500; // how long the finger stays down
export const MOVE_PX = 10; // more movement than this is a scroll or a drag, never a press

export interface Press {
  x: number;
  y: number;
  /** the press became a long press: the click that follows must not open the card */
  fired: boolean;
  /** the finger moved or left: no long press any more */
  cancelled: boolean;
}

/** A press starts: only the main button of a mouse, any touch or pen. */
export function begin(x: number, y: number, button = 0): Press | null {
  if (button !== 0) return null;
  return { x, y, fired: false, cancelled: false };
}

/** The pointer moved: further than ``MOVE_PX`` cancels the press (the page scrolls instead). */
export function move(p: Press | null, x: number, y: number): Press | null {
  if (!p || p.fired || p.cancelled) return p;
  return Math.hypot(x - p.x, y - p.y) > MOVE_PX ? { ...p, cancelled: true } : p;
}

/** The timer ran out: a press still held and not moved becomes a long press. */
export function fire(p: Press | null): Press | null {
  if (!p || p.cancelled || p.fired) return p;
  return { ...p, fired: true };
}

/** The pointer went up, left the card or the browser took it over (a scroll): a press not yet fired ends. */
export function end(p: Press | null): Press | null {
  if (!p || p.fired) return p;
  return null;
}

/** The browser's own long-press menu (image menu, text selection) is held back only while a press is ours. */
export function blocksMenu(p: Press | null): boolean {
  return !!p && !p.cancelled;
}
