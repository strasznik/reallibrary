// The settings search as a command palette: the keyboard shortcut that opens it from any page (administrators only)
// and the arrow-key choice in its list. Pure (no React, no DOM access), so scripts/test-settings-palette.mjs runs it
// under Node.

export interface KeyLike {
  key: string;
  ctrlKey?: boolean;
  metaKey?: boolean;
  altKey?: boolean;
  shiftKey?: boolean;
  repeat?: boolean;
  defaultPrevented?: boolean;
}

export interface TargetLike {
  tagName?: string;
  isContentEditable?: boolean;
}

/** The focus is in a field that takes text (an input, a text area, a select or an editable area). */
export function isTyping(target: TargetLike | null | undefined): boolean {
  if (!target) return false;
  return !!target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName ?? "");
}

/** Whether a key press opens the settings search:
 *  - Ctrl+K or Cmd+K anywhere, also in a text field (the browser's own Ctrl+K is replaced), but not in an editable
 *    area such as the notes editor, where Ctrl+K may belong to the editor;
 *  - "/" when the focus is not in a text field (Shift is allowed: some keyboard layouts type "/" with it).
 *  Never while another dialog is open, for a held key or when a page already handled the key (the readers and the
 *  video player keep their own keys). */
export function opensPalette(e: KeyLike, target: TargetLike | null | undefined, dialogOpen: boolean): boolean {
  if (e.defaultPrevented || e.repeat || dialogOpen || e.altKey) return false;
  const mod = !!e.ctrlKey || !!e.metaKey;
  if (mod) return !e.shiftKey && e.key.toLowerCase() === "k" && !target?.isContentEditable;
  return e.key === "/" && !isTyping(target);
}

/** The shortcut as it is written on this platform ("⌘K" on Apple devices, "Ctrl+K" elsewhere). */
export function shortcutLabel(platform: string): string {
  return /mac|iphone|ipad|ipod/i.test(platform) ? "⌘K" : "Ctrl+K";
}

/** The next highlighted row of a list of ``count`` rows after an arrow key (``delta`` -1 or +1): it wraps round at
 *  both ends; -1 = nothing to highlight. */
export function moveActive(active: number, delta: number, count: number): number {
  if (count <= 0) return -1;
  if (active < 0) return delta > 0 ? 0 : count - 1;
  return (((active + delta) % count) + count) % count;
}
