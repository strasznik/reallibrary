/**
 * The place in an open item (a page, a chapter, a second of a track, a share of an article): the one rule every reader
 * and player follows. Without the network and React, so a test can run it; usePlace.ts is the hook around it.
 *
 * - Where to start: the newest place known (`newestPlace`): the server's, or one read on this device that the server
 *   does not have yet.
 * - A finished item starts at its beginning; once it is read on again it starts where that reading stopped (`resumes`).
 * - What is saved: a place the USER moved to, after the item was loaded and the start place was on the screen. A page
 *   that only stands open saves nothing, whatever happens to its tab.
 * - Another device: every save says which place it started from (the server's time stamp of it). When the server holds
 *   a newer one, it keeps it and says so; the user is asked ("Go there" / "Stay here") and nothing is saved until then.
 *   A place this reader saved itself is never another device's, also when the answer to that save was lost.
 *
 * One save is on its way at a time and the newest place waits for its answer, so a slow server gets no pile of
 * requests; leaving sends what waits at once.
 */

/** the later of two time stamps of the server ("2030-05-01T12:00:00.25Z"; "" = none); microseconds count */
export function laterStamp(a: string, b: string): string {
  return sortable(a) >= sortable(b) ? a : b;
}
function sortable(stamp: string): string {
  const [seconds, fraction = ""] = stamp.replace(/(Z|\+00:00)$/, "").split(".");
  return seconds ? `${seconds}.${fraction.padEnd(6, "0")}` : "";
}

/** a place the server has, with its time stamp */
export interface Known<P> {
  place: P | null;
  stamp: string;
}
/** a place read on this device that the server may not have: when it was read (this device's clock) and the time stamp
 *  of the server's place it started from (entries of older versions: unknown) */
export interface Unsent<P> {
  place: P;
  at: string;
  from?: string;
}

/**
 * The newest of the places known, and the time stamp the next save starts from. An unsent place wins while the server
 * holds nothing newer than what it started from, whatever the clocks say; otherwise the times decide, as they will on
 * the server when it is sent.
 */
export function newestPlace<P>(answered: (Known<P> | null | undefined)[], unsent?: Unsent<P> | null): Known<P> & { unsent: boolean } {
  let best: Known<P> = { place: null, stamp: "" };
  for (const k of answered) if (k && k.stamp && laterStamp(best.stamp, k.stamp) !== best.stamp) best = k;
  if (!unsent) return { ...best, unsent: false };
  const from = unsent.from ?? "";
  const untouched = unsent.from !== undefined && laterStamp(from, best.stamp) === from;
  if (!best.stamp || untouched || Date.parse(unsent.at) > Date.parse(best.stamp)) {
    return { place: unsent.place, stamp: laterStamp(best.stamp, from), unsent: true };
  }
  return { ...best, unsent: false };
}

/** From this share on a place still belongs to the reading that finished the item. */
const LAST_STRETCH = 0.95;

/** Whether an item opens at its saved place (`share`: how far that is, 0..1) and not at its beginning. A finished one
 *  only when it was read on since (`again`, services/reading_places.py; `from`: a place of this device not sent yet). */
export function resumes(saved: { completed: boolean; again?: boolean; from?: string } | null | undefined, share: number): boolean {
  if (!saved) return false;
  return !saved.completed || ((!!saved.again || saved.from !== undefined) && share < LAST_STRETCH);
}

/** the server's answer to a save: the place it holds now. `elsewhere`: a newer one of another device, the save was not
 *  taken. A place of null is a mark ("read") without a place. */
export interface Answer<P> extends Known<P> {
  elsewhere?: boolean;
}

export interface KeeperOptions<P> {
  same: (a: P, b: P) => boolean;
  /** Sends a place; `from`: what it started from. null: it could not go now and waits on this device. */
  send: (place: P, from: string) => Promise<Answer<P> | null>;
  /** The place at once, before it is sent: what this device shows and keeps for itself. */
  keep?: (place: P, from: string) => void;
  /** Another device's newer place was found (null: the user answered). */
  onElsewhere: (place: P | null) => void;
  /** a place is saved this long after the user stopped moving */
  delayMs?: number;
}

/** `place`, also saying that the item was finished when an earlier place that was not sent said so. */
function finishedToo<P extends { completed?: boolean }>(place: P, earlier: P | null): P {
  return earlier?.completed && place.completed === undefined ? { ...place, completed: true } : place;
}

/** a save without an answer holds the next one back this long */
export const PATIENCE_MS = 10_000;
const OWN_PLACES = 30;

export class PlaceKeeper<P extends { completed?: boolean }> {
  private readonly o: KeeperOptions<P>;
  private stamp = "";
  /** the places it opened with or sent, the newest last: never another device's */
  private own: P[] = [];
  private opened = false;
  private shown = false;
  private moved = false;
  /** the newest place not sent yet; `due`: to be sent as soon as possible, not only on leaving */
  private waiting: P | null = null;
  private due = false;
  /** what `keep` was told last */
  private kept: P | null = null;
  private keptFrom = "";
  private timer: ReturnType<typeof setTimeout> | null = null;
  private sends = 0;
  private busySince = 0;
  private other: { place: P; stamp: string } | null = null;

  constructor(options: KeeperOptions<P>) {
    this.o = options;
  }

  /** The item opens at this place (null: at its beginning, nothing read yet). */
  open(known: Known<P>): void {
    this.opened = true;
    this.stamp = known.stamp;
    if (known.place) this.own.push(known.place);
  }

  /** The item is loaded and its start place is on the screen: from now on moving counts. */
  reached(): void {
    this.shown = true;
  }

  /** The user moves: turns, seeks, scrolls, plays (while the item still loads there is no place to move from). */
  touch(): void {
    if (this.shown) this.moved = true;
  }

  /** Where the reader is. Saved when the user moved there: after a moment, "now", or only on leaving ("leave"). */
  at(place: P, when: "soon" | "now" | "leave" = "soon"): void {
    if (!this.shown || !this.moved) return;
    const last = this.own.at(-1);
    if (!this.waiting && last && this.o.same(last, place) && (!place.completed || last.completed)) return;
    this.waiting = finishedToo(place, this.waiting);
    if (when === "leave") return;
    this.due = true;
    if (when === "now") {
      this.fire();
      return;
    }
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = setTimeout(() => this.fire(), this.o.delayMs ?? 700);
  }

  /** The page goes or hides: what waits is sent now. */
  leave(): void {
    if (this.waiting) this.fire(true);
  }

  /** The item's details came from the server again (the tab was opened after a while). */
  heard(known: Known<P>): void {
    if (!this.opened || !known.stamp || laterStamp(this.stamp, known.stamp) === this.stamp) return;
    if (this.other?.stamp === known.stamp) return;
    this.found(known, null, this.stamp);
  }

  /** "Go there": the other device's place, now this reader's own. */
  goThere(): P | null {
    const other = this.answered();
    if (!other) return null;
    this.own.push(other.place);
    this.waiting = null;
    this.due = this.moved = false;
    return other.place;
  }

  /** "Stay here": this reader's place counts again, from its next save on. */
  stay(): void {
    if (this.answered() && this.waiting) this.fire();
  }

  private answered() {
    const other = this.other;
    if (!other) return null;
    this.stamp = other.stamp;
    this.other = null;
    this.o.onElsewhere(null);
    return other;
  }

  private fire(leaving = false): void {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
    const place = this.waiting;
    if (!place || this.other) return;
    if (this.kept !== place || this.keptFrom !== this.stamp) {
      this.kept = place;
      this.keptFrom = this.stamp;
      this.o.keep?.(place, this.stamp);
    }
    if (!leaving && this.busySince && Date.now() - this.busySince < PATIENCE_MS) return; // sent after the answer
    this.waiting = null;
    this.due = false;
    void this.push(place);
  }

  private async push(place: P): Promise<void> {
    this.own.push(place);
    if (this.own.length > OWN_PLACES) this.own.shift();
    const nr = ++this.sends;
    const from = this.stamp;
    this.busySince = Date.now();
    let answer: Answer<P> | null = null;
    let failed = false;
    try {
      answer = await this.o.send(place, from);
    } catch {
      failed = true;
    }
    const newest = nr === this.sends;
    if (newest) this.busySince = 0;
    if (failed) {
      if (newest) this.waiting = this.waiting ? finishedToo(this.waiting, place) : place; // with the next move, or on leaving
    } else if (answer?.elsewhere) {
      this.found(answer, newest ? place : null, from);
    } else if (answer) {
      this.stamp = laterStamp(this.stamp, answer.stamp);
    }
    if (newest && this.due) this.fire();
  }

  /** The server holds a newer place than `from`, the one this reader started from; `refused`: the save not taken. */
  private found(known: Known<P>, refused: P | null, from: string): void {
    const place = known.place;
    if (refused) this.waiting = this.waiting ? finishedToo(this.waiting, refused) : refused;
    if (!place || this.own.some((p) => this.o.same(p, place))) {
      // a mark, or a save of this very reader whose answer came late or never: the refused one goes again, from there
      this.stamp = laterStamp(this.stamp, known.stamp);
      if (refused && laterStamp(from, known.stamp) !== from) this.due = true;
      return;
    }
    this.other = { place, stamp: known.stamp };
    this.o.onElsewhere(place);
  }
}
