/**
 * The IndexedDB databases of what is downloaded to this browser (offline.ts: comics and books, audioOffline.ts:
 * audiobooks). Each keeps a record per item in one object store and the file in pieces of 8 MB in "chunks", under keys
 * that begin with the item's id. The record is written last: an item counts as downloaded once all of it is there.
 */
export const CHUNK = 8 * 1024 * 1024;

/** a download writes down that it is under way this often, and counts as cut off after so long without a word */
const SAY_EVERY = 10_000;
const CUT_OFF_AFTER = 10 * 60_000;

export function done<T>(req: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

/** every piece of one item, or of one of its files (an audiobook's track) */
export const pieces = (...key: number[]): IDBKeyRange => IDBKeyRange.bound(key, [...key, []]); // an array sorts after every number

/** The items whose pieces nobody lists: no record, and no download that still says it is under way. */
export function cutOff(pieceKeys: IDBValidKey[], records: IDBValidKey[], running: (id: number) => boolean): number[] {
  const known = new Set(records);
  const ids = new Set(pieceKeys.map((key) => (key as number[])[0]));
  return [...ids].filter((id) => !known.has(id) && !running(id));
}

export class BrowserStore {
  private readonly name: string;
  private readonly records: string;
  private opened: Promise<IDBDatabase> | null = null;

  constructor(name: string, records: string) {
    this.name = name;
    this.records = records;
  }

  private open(): Promise<IDBDatabase> {
    this.opened ??= new Promise((resolve, reject) => {
      const req = indexedDB.open(this.name, 1);
      req.onupgradeneeded = () => {
        const d = req.result;
        if (!d.objectStoreNames.contains(this.records)) d.createObjectStore(this.records, { keyPath: "id" });
        if (!d.objectStoreNames.contains("chunks")) d.createObjectStore("chunks");
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
    return this.opened;
  }

  /** An object store in a new transaction. A browser may close the database under a page kept in the background, and a
   *  first opening may fail: it is opened once more then. */
  async store(name: string, mode: IDBTransactionMode = "readonly"): Promise<IDBObjectStore> {
    try {
      return (await this.open()).transaction(name, mode).objectStore(name);
    } catch {
      this.opened = null;
      return (await this.open()).transaction(name, mode).objectStore(name);
    }
  }

  private mark(id: number): string {
    return `rl-downloading:${this.name}:${id}`;
  }

  /** Runs one download, which says with `alive` that it goes on: other tabs leave its pieces alone meanwhile. */
  async downloading<T>(id: number, work: (alive: () => void) => Promise<T>): Promise<T> {
    let said = -Infinity;
    const alive = () => {
      if (Date.now() - said < SAY_EVERY) return;
      said = Date.now();
      remember(this.mark(id), String(said));
    };
    const over = () => remember(this.mark(id), null);
    window.addEventListener("pagehide", over); // the tab is closed: the next start may clean up at once
    alive();
    try {
      return await work(alive);
    } finally {
      window.removeEventListener("pagehide", over);
      over();
    }
  }

  /** Whether all `count` pieces of an item are there: checked before its record is written. */
  async complete(id: number, count: number): Promise<boolean> {
    return (await done((await this.store("chunks")).count(pieces(id)))) === count;
  }

  /** Frees what downloads left behind that were cut off (a closed tab, a phone that ended it). */
  async dropCutOff(): Promise<void> {
    const keys = await done((await this.store("chunks")).getAllKeys());
    if (!keys.length) return;
    // looked at before the records: a download that ends in between has its record by then
    const running = new Set(keys.map((key) => (key as number[])[0]).filter((id) => isRecent(this.mark(id))));
    const records = await done((await this.store(this.records)).getAllKeys());
    for (const id of cutOff(keys, records, (id) => running.has(id))) {
      await done((await this.store("chunks", "readwrite")).delete(pieces(id)));
    }
  }
}

function remember(key: string, value: string | null): void {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    /* no storage in this browser mode: `complete` still finds a download whose pieces were taken away */
  }
}

function isRecent(key: string): boolean {
  try {
    return Date.now() - Number(localStorage.getItem(key) ?? 0) < CUT_OFF_AFTER;
  } catch {
    return true; // not known: left alone
  }
}
