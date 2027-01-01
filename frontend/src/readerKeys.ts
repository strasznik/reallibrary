/** Which keys the readers leave to the browser. */

type Key = { key: string; ctrlKey?: boolean; altKey?: boolean; metaKey?: boolean };

/** Ctrl, Alt or Cmd with a key is the browser's shortcut (Ctrl+F searches, Alt+Left goes back), never the reader's.
 *  Shift stays with the reader: "?" and "+" need it. */
export function browserKey(e: Key): boolean {
  return !!(e.ctrlKey || e.altKey || e.metaKey);
}
