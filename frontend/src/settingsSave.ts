/**
 * How the admin settings are saved. A setting that is a list or an object goes to the server whole, so a tab that loaded
 * an older one would take back what was added since: its stamp (backend `settings_store.stamps`) goes with it, and the
 * server answers 409 when the setting is another one by now.
 *
 * A patch is the values themselves (a text the user typed over what was on the screen), or a function of the settings:
 * a change to one entry of a list. The function is asked again with the current settings after a 409, so the change is
 * made and nothing of the other tab is lost. Tests: scripts/test-settings-save.mjs
 */
export interface Stamped {
  /** setting -> stamp of the value this page loaded (only lists and objects) */
  stamps?: Record<string, string>;
}
export type Edit<S, P> = P | ((now: S) => P);

/** the patch with the stamps of the values it was made from (a form that stayed open brings its own) */
export function withStamps<P extends object>(patch: P & Stamped, from: Stamped | undefined): P & Stamped {
  if (patch.stamps) return patch;
  const stamps = Object.entries(from?.stamps ?? {}).filter(([key]) => key in patch);
  return stamps.length ? { ...patch, stamps: Object.fromEntries(stamps) } : patch;
}

export interface Store<S, P> {
  /** what the page shows; a patch of values was made from it */
  shown: S | undefined;
  /** the settings as the server sent them last */
  latest: () => S | undefined;
  load: () => Promise<S>;
  put: (patch: P & Stamped) => Promise<S>;
  changedElsewhere: (err: unknown) => boolean;
}

export async function saveEdit<S extends Stamped, P extends object>(edit: Edit<S, P>, store: Store<S, P>): Promise<S> {
  if (typeof edit !== "function") return store.put(withStamps(edit, store.shown));
  const now = store.latest() ?? (await store.load());
  try {
    return await store.put(withStamps(edit(now), now));
  } catch (err) {
    if (!store.changedElsewhere(err)) throw err;
    const fresh = await store.load();
    return store.put(withStamps(edit(fresh), fresh));
  }
}
