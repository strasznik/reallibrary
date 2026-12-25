// The jobs dock's one question (components/JobsDock.tsx; backend api/manage.py `/jobs/dock`) and what an answer means:
// which ended jobs are shown for a few seconds, and which job types the open page is refreshed for (jobRefresh.ts).
// Pure: scripts/test-dock-jobs.mjs.
import type { Job } from "./api";

export interface DockJobs {
  /** the server's clock: sent back as `since` */
  now: number;
  running: Job[];
  /** the next ones; `waiting_count` counts all */
  waiting: Job[];
  waiting_count: number;
  /** [id, type] of what ended since the answer before, the last ones of that answer once more */
  ended: [number, string][];
  /** the newest of them */
  finished: Job[];
}

/** What the answers before said. */
export interface Followed {
  /** seen running or waiting here, or started here */
  seen: ReadonlySet<number>;
  /** their end is dealt with */
  handled: ReadonlySet<number>;
  busy: boolean;
}

export const NONE_YET: Followed = { seen: new Set(), handled: new Set(), busy: false };

export const DOCK_KEY = ["jobs-active", "dock"] as const;

export const activeCount = (jobs: DockJobs | undefined): number => (jobs ? jobs.running.length + jobs.waiting_count : 0);

/** How often a page asks for numbers these jobs change: `often` while one of them runs, else once a minute (the end of a
 *  job and the user's own clicks refresh it anyway). */
export const askAgain = (jobs: DockJobs | undefined, types: readonly string[], often: number): number =>
  jobs?.running.some((j) => types.includes(j.type)) ? often : 60_000;

export interface Step {
  followed: Followed;
  /** jobs to show as ended */
  show: Job[];
  /** types to refresh the page for; null = nothing ended */
  refresh: string[] | null;
}

/** One answer. A job is shown as ended when it was in the list, or when the queue was being worked off (too many wait to
 *  name them all); a quick job of the app itself in between is not, but the page is refreshed for it all the same. */
export function step(before: Followed, jobs: DockJobs): Step {
  const fresh = jobs.ended.filter(([id]) => !before.handled.has(id));
  const freshIds = new Set(fresh.map(([id]) => id));
  const busy = activeCount(jobs) > 0;
  return {
    followed: {
      seen: new Set([...before.seen, ...jobs.running.map((j) => j.id), ...jobs.waiting.map((j) => j.id)]),
      handled: new Set([...before.handled, ...freshIds]),
      busy,
    },
    show: jobs.finished.filter((j) => freshIds.has(j.id) && (before.busy || before.seen.has(j.id))),
    // the queue is empty now: what was gathered while it was not is refreshed at once
    refresh: fresh.length ? [...new Set(fresh.map(([, type]) => type))] : before.busy && !busy ? [] : null,
  };
}

/** Started here: shown when it ends, however quick it was. */
export const started = (before: Followed, id: number): Followed => ({ ...before, seen: new Set([...before.seen, id]) });

/** Its end was already shown and the page refreshed for it. */
export const settled = (before: Followed, id: number): Followed => ({ ...before, handled: new Set([...before.handled, id]) });
