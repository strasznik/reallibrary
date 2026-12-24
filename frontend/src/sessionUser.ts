/**
 * What one account loaded must not reach the next one in the same tab: the query cache holds lists, reading state and,
 * for an administrator, settings. Whenever `/auth/status` names another user than before (a sign-in, a sign-out, an
 * ended session, another account signed in from another tab: the cookie is the browser's, not the tab's), everything
 * loaded is dropped, before React draws with the new user. Tests: scripts/test-session-user.mjs
 */
import type { QueryClient } from "@tanstack/react-query";

/** Asked without an account, and in use while the setup wizard makes the first one. */
const KEPT = /^(auth|setup-.+)$/;

/** Tells the other tabs of this browser that another account may be signed in now. */
export interface Tabs {
  tell: () => void;
  onTold: (ask: () => void) => void;
}

/** `onUser` gets the user of every first and every changed answer, null when nobody is signed in. */
export function watchUser(qc: QueryClient, onUser: (id: number | null) => void, tabs?: Tabs): void {
  let current: number | null | undefined; // undefined: the server has not said yet
  qc.getQueryCache().subscribe((event) => {
    if (event.type !== "updated" || event.action.type !== "success" || event.query.queryKey[0] !== "auth") return;
    const id = (event.query.state.data as { user?: { id: number } | null } | undefined)?.user?.id ?? null;
    if (id === current) return;
    const known = current !== undefined;
    current = id;
    onUser(id);
    if (!known) return;
    qc.removeQueries({ predicate: (q) => !KEPT.test(String(q.queryKey[0])) });
    tabs?.tell();
  });
  tabs?.onTold(() => void qc.invalidateQueries({ queryKey: ["auth"] }));
}

export function browserTabs(): Tabs | undefined {
  if (typeof BroadcastChannel === "undefined") return undefined;
  const channel = new BroadcastChannel("rc-session");
  return { tell: () => channel.postMessage("user"), onTold: (ask) => (channel.onmessage = ask) };
}
