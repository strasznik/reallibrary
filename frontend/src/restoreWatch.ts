/**
 * Following a database restore (Admin -> System -> Backups) to its end. The job replaces the database under the open
 * page, so the page is loaded anew - but only after a real success: a restore that failed left everything as it was, and
 * its reason stays on the screen until the administrator closes it. What is followed is kept for this tab
 * (sessionStorage), as the reload, another page or signing in again come in between. components/RestoreNotice.tsx shows
 * it. Pure but for the storage: scripts/test-restore-watch.mjs
 */
import type { Job } from "./api";

export interface Restore {
  /** the job */
  id: number;
  /** running: asked again; failed: why, on the screen until it is closed; done: said once after the reload */
  state: "running" | "failed" | "done";
  message?: string;
}

const KEY = "rl-restore";
const listeners = new Set<() => void>();
let current: Restore | null | undefined; // undefined: not read yet

/** The one this tab follows. The same object until it changes (useSyncExternalStore). */
export function followed(): Restore | null {
  if (current === undefined) {
    try {
      const kept = JSON.parse(window.sessionStorage.getItem(KEY) ?? "null") as Restore | null;
      current = kept && typeof kept.id === "number" ? kept : null;
    } catch {
      current = null;
    }
  }
  return current;
}

/** Only for the page after the reload. */
export function keep(restore: Restore | null): void {
  try {
    if (restore) window.sessionStorage.setItem(KEY, JSON.stringify(restore));
    else window.sessionStorage.removeItem(KEY);
  } catch {
    /* no storage: followed for as long as the page stays */
  }
}

export function follow(restore: Restore | null): void {
  current = restore;
  keep(restore);
  listeners.forEach((fn) => fn());
}

export function onFollowed(fn: () => void): () => void {
  listeners.add(fn);
  return () => void listeners.delete(fn);
}

/** What the job's answer means; null = go on asking. `job` is undefined when the server does not know the id: the
 *  restored database has its own list of jobs, where the id may also stand for another one. */
export function outcome(id: number, job: Pick<Job, "type" | "status" | "message"> | undefined): Restore | null {
  if (!job || job.type !== "restore" || job.status === "done") return { id, state: "done" };
  if (job.status === "failed" || job.status === "stopped") return { id, state: "failed", message: job.message ?? "" };
  return null;
}
