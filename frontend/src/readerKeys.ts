/** Which keys the readers leave to the browser and to the buttons of their bars. */

type Key = { key: string; ctrlKey?: boolean; altKey?: boolean; metaKey?: boolean; target?: unknown };

/** Ctrl, Alt or Cmd with a key is the browser's shortcut (Ctrl+F searches, Alt+Left goes back), never the reader's.
 *  Shift stays with the reader: "?" and "+" need it. */
export function browserKey(e: Key): boolean {
  return !!(e.ctrlKey || e.altKey || e.metaKey);
}

function buttonOf(target: unknown): unknown {
  return (target as { closest?: (selector: string) => unknown } | null)?.closest?.("button") ?? null;
}

/** Space on a button reached with the keyboard presses it. A button clicked with the mouse or a finger keeps the focus
 *  too, but there Space goes on turning pages: whoever clicks "Fullscreen" reads on with Space. `:focus-visible` does
 *  not tell the two apart, a browser sets it at the first key press. */
export class ButtonKeys {
  private clicked: unknown = null;

  /** a click; `detail` is 0 when a key made it */
  click(e: { target?: unknown; detail: number }): void {
    this.clicked = e.detail > 0 ? buttonOf(e.target) : null;
  }

  /** does the key belong to the focused button? */
  presses(e: Key): boolean {
    if (e.key === "Tab") this.clicked = null;
    const button = buttonOf(e.target);
    return e.key === " " && !!button && button !== this.clicked;
  }
}
