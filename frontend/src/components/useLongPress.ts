// Pointer handlers for a long press on a card (longPress.ts holds the logic). While a press is held the card gets
// the class "pressing" (no text selection, no callout); once it fires, the click that follows is swallowed, so the
// card is not opened, and the phone gives a short vibration where it can.
import { useEffect, useRef, type MouseEvent, type PointerEvent } from "react";
import { begin, blocksMenu, end, fire, move, PRESS_MS, type Press } from "../longPress";

let swallowing: (() => void) | null = null;

/** Swallow the next click anywhere (it comes from the finger that pressed): until the finger is lifted and a
 *  moment after (a click follows the lift), or until the next press starts. The card under the finger may be a new
 *  element by then (the link became a selection button), so the listeners sit on the window. */
function swallowNextClick() {
  swallowing?.();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const onClick = (e: Event) => {
    e.preventDefault();
    e.stopPropagation();
    stop();
  };
  const noMenu = (e: Event) => e.preventDefault(); // the browser's long-press menu on the (new) card
  const lifted = () => {
    clearTimeout(timer);
    timer = setTimeout(stop, 600);
  };
  const stop = () => {
    window.removeEventListener("click", onClick, true);
    window.removeEventListener("contextmenu", noMenu, true);
    window.removeEventListener("pointerup", lifted, true);
    window.removeEventListener("pointercancel", lifted, true);
    window.removeEventListener("pointerdown", stop, true);
    clearTimeout(timer);
    if (swallowing === stop) swallowing = null;
  };
  window.addEventListener("click", onClick, true);
  window.addEventListener("contextmenu", noMenu, true);
  window.addEventListener("pointerup", lifted, true);
  window.addEventListener("pointercancel", lifted, true);
  window.addEventListener("pointerdown", stop, true);
  timer = setTimeout(stop, 30_000); // a lift the page never saw
  swallowing = stop;
}

export interface LongPressHandlers {
  onPointerDown?: (e: PointerEvent<HTMLElement>) => void;
  onPointerMove?: (e: PointerEvent<HTMLElement>) => void;
  onPointerUp?: (e: PointerEvent<HTMLElement>) => void;
  onPointerCancel?: (e: PointerEvent<HTMLElement>) => void;
  onPointerLeave?: (e: PointerEvent<HTMLElement>) => void;
  onContextMenu?: (e: MouseEvent<HTMLElement>) => void;
  onDragStart?: (e: MouseEvent<HTMLElement>) => void;
}

/** Handlers to spread on a card; none when ``onLongPress`` is not given (selection is not offered there). */
export function useLongPress(onLongPress: (() => void) | undefined): LongPressHandlers {
  const press = useRef<Press | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const el = useRef<HTMLElement | null>(null);
  const callback = useRef(onLongPress);
  callback.current = onLongPress;

  const clear = () => {
    clearTimeout(timer.current);
    el.current?.classList.remove("pressing");
  };
  useEffect(() => clear, []);
  if (!onLongPress) return {};

  const stop = () => {
    press.current = end(press.current);
    if (!press.current?.fired) clear();
    press.current = null;
  };
  return {
    onPointerDown: (e) => {
      clear();
      press.current = begin(e.clientX, e.clientY, e.button);
      if (!press.current) return;
      el.current = e.currentTarget;
      el.current.classList.add("pressing");
      timer.current = setTimeout(() => {
        press.current = fire(press.current);
        el.current?.classList.remove("pressing");
        if (!press.current?.fired) return;
        swallowNextClick();
        try {
          navigator.vibrate?.(10);
        } catch {
          /* not allowed here */
        }
        callback.current?.();
      }, PRESS_MS);
    },
    onPointerMove: (e) => {
      press.current = move(press.current, e.clientX, e.clientY);
      if (press.current?.cancelled) stop();
    },
    onPointerUp: stop,
    onPointerCancel: stop, // the browser took the touch over (a scroll)
    onPointerLeave: stop,
    onContextMenu: (e) => {
      // a touch long press opens the browser's menu (image, link): not while the press is ours
      if (blocksMenu(press.current)) e.preventDefault();
    },
    onDragStart: (e) => {
      if (press.current) e.preventDefault();
    },
  };
}
