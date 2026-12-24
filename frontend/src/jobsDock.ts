// The one line the folded jobs dock shows (components/JobsDock.tsx; on a phone it starts folded). Pure;
// scripts/test-jobs-dock.mjs checks it.

export type DockHead = { say: "working" | "failed" | "stopped" | "paused" | "done"; n: number; failed: number };

/** Work in progress first; then the job that just failed (or was stopped): "Done" is for jobs that all went well.
 *  ``failed`` counts the failed ones in the list also while others run (a mark next to the text). */
export function dockHead(active: number, finished: readonly { status: string }[], paused: boolean): DockHead {
  const count = (status: string) => finished.filter((j) => j.status === status).length;
  const failed = count("failed");
  const stopped = count("stopped");
  if (active > 0) return { say: "working", n: active, failed };
  if (failed > 0) return { say: "failed", n: failed, failed };
  if (stopped > 0) return { say: "stopped", n: stopped, failed };
  return { say: paused ? "paused" : "done", n: 0, failed };
}
