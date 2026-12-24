// Which CBR, CB7 and CBT files a click means (Admin -> Tools; backend api/admin.py `convert-cbz`). The list can hold
// thousands and is loaded only when it is opened, so "all of them" is kept as such, with the ones taken out again.
// Pure: scripts/test-convert-pick.mjs.

/** GET /admin/convertible/count */
export interface Convertible {
  count: number;
  size: number;
  /** the highest id among them: "all" means up to this one, never a file added since */
  newest: number;
}

export interface Picked {
  every: boolean;
  /** id -> size: the files ticked by hand, with `every` the ones unticked by hand */
  but: ReadonlyMap<number, number>;
}

type File = { id: number; size: number };

export const NOTHING: Picked = { every: false, but: new Map() };
export const EVERYTHING: Picked = { every: true, but: new Map() };

export const isPicked = (p: Picked, id: number): boolean => p.every !== p.but.has(id);

export function toggle(p: Picked, file: File): Picked {
  const but = new Map(p.but);
  if (!but.delete(file.id)) but.set(file.id, file.size);
  return { ...p, but };
}

/** The list was loaded: what was ticked by hand and is not in it any more is forgotten. */
export function known(p: Picked, files: readonly File[]): Picked {
  const ids = new Set(files.map((f) => f.id));
  const but = [...p.but].filter(([id]) => ids.has(id));
  return but.length === p.but.size ? p : { ...p, but: new Map(but) };
}

/** How many files it is and how large they are together. */
export function chosen(p: Picked, all: Convertible): { count: number; size: number } {
  const size = [...p.but.values()].reduce((sum, n) => sum + n, 0);
  return p.every ? { count: Math.max(0, all.count - p.but.size), size: Math.max(0, all.size - size) } : { count: p.but.size, size };
}

/** What the server is asked to convert. */
export function request(p: Picked, all: Convertible) {
  const ids = [...p.but.keys()];
  return p.every ? { every: true, without: ids, up_to: all.newest } : { comic_ids: ids };
}
