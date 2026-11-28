// the in-app tour (components/Tour.tsx): which element a step points at and where its card goes. Pure, checked by
// scripts/test-tour.mjs. Steps point at elements marked with data-tour="<name>" in the real UI (never at classes or
// texts); a step whose element is missing or off the screen sideways (the phone menu closed, the Dump of a user
// who is not an administrator) uses its next candidate, else is skipped, or shown in the middle when it says so.

export interface Rect {
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface Viewport {
  width: number;
  height: number;
}

export interface TourStep {
  id: string;
  /** data-tour names to point at, the first usable one wins; empty: a card in the middle of the screen */
  targets: string[];
  /** no target usable: show the card in the middle instead of skipping the step */
  centeredFallback?: boolean;
}

/** an element's box is usable: it has a size and is on the screen sideways (an off-canvas menu is not); above or
 *  below the screen is fine, the tour scrolls it into view */
export function usable(rect: Rect | null | undefined, vp: Viewport): boolean {
  if (!rect || rect.width <= 0 || rect.height <= 0) return false;
  return rect.left + rect.width > 0 && rect.left < vp.width;
}

/** the first usable target of a step: its name, or null (the middle of the screen, or skip: ``resolve``). The other
 *  candidates only stand in for the first one while it exists but cannot be seen (a link in the closed phone menu):
 *  a first target that is not there at all (the Dump of a user who is not an administrator) skips the step. */
export function pickTarget(step: TourStep, rectOf: (name: string) => Rect | null, vp: Viewport): string | null {
  if (step.targets.length > 1 && rectOf(step.targets[0]) === null) return null;
  return step.targets.find((name) => usable(rectOf(name), vp)) ?? null;
}

/** the step can be shown now (in the middle, or at a usable target) */
export function showable(step: TourStep, rectOf: (name: string) => Rect | null, vp: Viewport): boolean {
  return !step.targets.length || !!step.centeredFallback || pickTarget(step, rectOf, vp) !== null;
}

/** "step n of m" over the steps that can be shown now (``index`` itself counts as shown) */
export function position(steps: TourStep[], index: number, rectOf: (name: string) => Rect | null, vp: Viewport): { n: number; of: number } {
  const ok = steps.map((s, i) => i === index || showable(s, rectOf, vp));
  return { n: ok.slice(0, index + 1).filter(Boolean).length, of: ok.filter(Boolean).length };
}

export type Resolved = { index: number; target: string | null } | null;

/** The step to show when moving from ``from`` by ``dir`` (1 Next, -1 Back): the first one in that direction that has
 *  a usable target or may be shown in the middle; null when none is left (Next: the tour ends; Back: stay). */
export function resolve(steps: TourStep[], from: number, dir: 1 | -1, rectOf: (name: string) => Rect | null, vp: Viewport): Resolved {
  for (let i = from; i >= 0 && i < steps.length; i += dir) {
    const step = steps[i];
    if (!step.targets.length) return { index: i, target: null };
    const target = pickTarget(step, rectOf, vp);
    if (target || step.centeredFallback) return { index: i, target };
  }
  return null;
}

export const MARGIN = 16;
/** below this width the card sits at the bottom of the screen, full width */
export const NARROW = 600;

export interface Placement {
  /** "dock": a phone, the card at the bottom; "center": no target */
  mode: "below" | "above" | "right" | "dock" | "center";
  left: number;
  top: number;
  width: number;
}

/** Where the card of ``card`` size goes next to ``target`` (null: the middle), always inside the screen with a margin:
 *  on a phone docked at the bottom (or the top when the target is low); else right of a narrow tall target at the left
 *  edge (the sidebar), below it, or above it when there is no room below. */
export function placeCard(target: Rect | null, card: { width: number; height: number }, vp: Viewport): Placement {
  const width = Math.min(card.width, vp.width - 2 * MARGIN);
  const clampX = (x: number) => Math.max(MARGIN, Math.min(x, vp.width - MARGIN - width));
  const clampY = (y: number) => Math.max(MARGIN, Math.min(y, vp.height - MARGIN - card.height));
  if (!target) return { mode: "center", left: clampX((vp.width - width) / 2), top: clampY((vp.height - card.height) / 2), width };
  if (vp.width < NARROW) {
    const low = target.top + target.height / 2 > vp.height / 2;
    return { mode: "dock", left: MARGIN, top: low ? MARGIN : vp.height - MARGIN - card.height, width };
  }
  const right = target.left + target.width + MARGIN;
  if (target.left < vp.width / 3 && right + width <= vp.width - MARGIN && target.width < vp.width / 3)
    return { mode: "right", left: right, top: clampY(target.top + target.height / 2 - card.height / 2), width };
  const below = target.top + target.height + MARGIN;
  if (below + card.height <= vp.height - MARGIN) return { mode: "below", left: clampX(target.left), top: below, width };
  return { mode: "above", left: clampX(target.left), top: clampY(target.top - MARGIN - card.height), width };
}

/** the highlight around the target, a few pixels larger, cut to the screen */
export function spotlight(target: Rect, vp: Viewport, pad = 6): Rect {
  const left = Math.max(0, target.left - pad);
  const top = Math.max(0, target.top - pad);
  const right = Math.min(vp.width, target.left + target.width + pad);
  const bottom = Math.min(vp.height, target.top + target.height + pad);
  return { left, top, width: Math.max(0, right - left), height: Math.max(0, bottom - top) };
}

/** the target must be scrolled into view first (it is above or below the screen) */
export const offScreenVertically = (rect: Rect, vp: Viewport) => rect.top < 0 || rect.top + rect.height > vp.height;

/** this browser's memory of a user's tour ("done" | "skipped"); storage may be missing (private mode) */
export const doneKey = (userId: number) => `rl-tour:${userId}`;
