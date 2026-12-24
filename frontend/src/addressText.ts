/**
 * A search box whose text also lives in the address (?q=): what is typed goes into the address after a pause, and an
 * address changed from elsewhere (a link, a saved view, the AI's filters) comes into the box. The text that the box
 * itself has written comes back a moment later, when the page has drawn it: that must not replace the letters typed
 * since. Tests: scripts/test-address-text.mjs
 */
export interface AddressText {
  /** The user typed: the text goes to `write` after the pause. */
  typed: (text: string) => void;
  /** The address holds this text now: the text the box has to take, or undefined when it only got its own back. */
  fromAddress: (text: string) => string | undefined;
  /** The page goes away: what still waits is not written. */
  stop: () => void;
}

export function createAddressText(
  start: string,
  { write, delay, trim = false }: { write: (text: string) => void; delay: number; trim?: boolean },
): AddressText {
  let known = start; // what the address holds, or will hold once the page has drawn what the box wrote
  let sent: string[] = []; // written by the box, not seen in the address yet (a slow page can lag behind by several)
  let timer: ReturnType<typeof setTimeout> | undefined;
  const stop = () => clearTimeout(timer);
  return {
    typed: (text) => {
      stop();
      const next = trim ? text.trim() : text;
      if (next === known) return;
      timer = setTimeout(() => {
        known = next;
        sent.push(next);
        write(next);
      }, delay);
    },
    fromAddress: (text) => {
      const own = sent.indexOf(text);
      sent = own < 0 ? [] : sent.slice(own + 1);
      if (own >= 0 || text === known) return undefined;
      stop();
      known = text;
      return text;
    },
    stop,
  };
}
