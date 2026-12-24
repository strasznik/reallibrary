import { useEffect, useRef, useState } from "react";
import { useLocation } from "react-router";
import { createDrawn } from "../portions";

const drawn = createDrawn();

/** How many items (or pages) of the list `name` are drawn: `step` at first, `step` more with each `grow()`. Every
 *  address starts again; going back finds the list as long as it was (portions.ts). */
export function usePortion(name: string, step: number): { shown: number; grow: () => void } {
  const place = `${useLocation().key}:${name}`;
  const [, redraw] = useState(0);
  const shown = drawn.get(place, step);
  return {
    shown,
    grow: () => {
      drawn.set(place, shown + step);
      redraw((n) => n + 1);
    },
  };
}

/** The mark after the last item: `more` is called while it is on the screen or near it. `on`: there is more. `shown`:
 *  changes with every portion, so a mark that is still near calls again. */
export function useEndMark(on: boolean, more: () => void, shown: unknown) {
  const mark = useRef<HTMLDivElement>(null);
  const call = useRef(more);
  useEffect(() => {
    call.current = more;
  });
  useEffect(() => {
    const el = mark.current;
    if (!el || !on) return;
    const io = new IntersectionObserver((entries) => entries.at(-1)?.isIntersecting && call.current(), { rootMargin: "800px" });
    io.observe(el);
    return () => io.disconnect();
  }, [on, shown]);
  return mark;
}
