/**
 * The layout of a book (epub.js "locations": where each part of its text lies, for the percentage and the slider), kept
 * in localStorage because working it out reads the whole book. Only the books read last stay, and every layout gives
 * way when something that cannot be made again needs the room (`putFirst`, used for reading progress not sent yet).
 */
const PREFIX = "rc-book-locs-";
/** the kept layouts, the one used last first */
const ORDER = "rc-book-locs";
export const KEPT_BOOKS = 20;
/** characters of one layout and of all: a browser gives a site about 5 million */
export const ONE_LIMIT = 500_000;
export const ALL_LIMIT = 1_500_000;

const keyOf = (id: number, size: number | null | undefined) => `${PREFIX}${id}-${size}`;

/** Every kept layout, the one used last first; those of older versions, which wrote no order down, come last. */
function kept(): string[] {
  const all = new Set<string>();
  for (let i = 0; i < localStorage.length; i++) {
    const key = localStorage.key(i);
    if (key?.startsWith(PREFIX)) all.add(key);
  }
  let order: unknown;
  try {
    order = JSON.parse(localStorage.getItem(ORDER) ?? "[]");
  } catch {
    order = [];
  }
  const known = (Array.isArray(order) ? order : []).filter((key) => all.has(key));
  return [...new Set([...known, ...all])];
}

/** `key` was used now: it goes first, and the layouts past the limits go. */
function tidy(key: string): void {
  let room = ALL_LIMIT;
  const stay: string[] = [];
  for (const other of [key, ...kept().filter((k) => k !== key)]) {
    room -= localStorage.getItem(other)?.length ?? 0;
    if (room >= 0 && stay.length < KEPT_BOOKS) stay.push(other);
    else localStorage.removeItem(other);
  }
  putFirst(ORDER, JSON.stringify(stay));
}

/** The layout kept for this file, or null. */
export function loadLocations(id: number, size: number | null | undefined): string | null {
  try {
    const found = localStorage.getItem(keyOf(id, size));
    if (found !== null) tidy(keyOf(id, size));
    return found;
  } catch {
    return null; // storage unavailable
  }
}

export function saveLocations(id: number, size: number | null | undefined, json: string): void {
  if (json.length > ONE_LIMIT) return;
  const key = keyOf(id, size);
  try {
    for (const old of kept()) if (old.startsWith(`${PREFIX}${id}-`) && old !== key) localStorage.removeItem(old); // the file was replaced
    putFirst(key, json);
    tidy(key);
  } catch {
    /* storage unavailable: worked out again next time */
  }
}

/** Writes an entry; when there is no room, the layouts of the books go and it is tried once more. Throws as
 *  `setItem` does when there is no room even so, or no storage at all. */
export function putFirst(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch (err) {
    const layouts = kept();
    if (!layouts.length) throw err;
    for (const layout of layouts) localStorage.removeItem(layout);
    localStorage.setItem(key, value);
  }
}
