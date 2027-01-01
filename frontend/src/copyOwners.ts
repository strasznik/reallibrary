/**
 * Whose a downloaded copy is. A browser may be shared: what one user downloaded is neither listed nor opened for
 * another one, whom the server may not show the item at all. Two users who downloaded the same item share one copy; it
 * goes when the last of them removes it.
 */
import { browserUser } from "./audioLocal";

export interface Owned {
  /** the users who downloaded it */
  users?: number[];
  /** downloads of older versions: the one who did, or nothing (audiobooks, the oldest comics) */
  user?: number | null;
  places?: Record<number, unknown>;
}

const owners = (copy: Owned): number[] | null => copy.users ?? (copy.user ? [copy.user] : null);

/** A copy that does not say whose it is opens as it did, until the server says who may (`claimed`). */
export function isMine(copy: Owned): boolean {
  const users = owners(copy);
  const me = browserUser();
  return !users || (me !== null && users.includes(me));
}

/** The copy with this user as one of its owners: after a download, which the server allowed. */
export function withMe<T extends Owned>(copy: T): T {
  const me = browserUser();
  return me === null || owners(copy)?.includes(me) ? copy : { ...copy, users: [...(owners(copy) ?? []), me] };
}

/** The server has just shown this user the item: a copy that does not say whose it is becomes theirs, and those users'
 *  whose place the server took while they read it. */
export function claimed<T extends Owned>(copy: T): T {
  if (owners(copy)) return copy;
  return withMe({ ...copy, users: Object.keys(copy.places ?? {}).map(Number) });
}

/** The copy as the others keep it, or null when nobody else does. */
export function withoutMe<T extends Owned>(copy: T): T | null {
  const users = (owners(copy) ?? []).filter((id) => id !== browserUser());
  return users.length ? { ...copy, users } : null;
}
