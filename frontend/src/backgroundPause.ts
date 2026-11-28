// 0.51: "Pause background work for 1 h" (GET/POST /jobs/pause, POST /jobs/resume). The jobs dock shows the
// minutes left; the server's clock (server_now) gives the offset, so a device with a wrong clock still counts right.
// Checked by scripts/test-background-pause.mjs.

export interface PauseStatus {
  paused: boolean;
  /** UTC ISO end of the pause, null when there is none */
  until: string | null;
  seconds_left: number;
  server_now: string;
  default_minutes: number;
  max_minutes: number;
}

/** Whole minutes left (rounded up: "1 min" until the very end), 0 when not paused or over. ``receivedAt``: the
 *  browser's Date.now() when the status arrived; ``now``: the browser's Date.now() at render. */
export function minutesLeft(status: PauseStatus | undefined, receivedAt: number, now: number): number {
  if (!status?.paused || !status.until) return 0;
  const offset = Date.parse(status.server_now) - receivedAt; // server clock minus ours
  const left = Date.parse(status.until) - (now + offset);
  return left > 0 ? Math.ceil(left / 60000) : 0;
}

/** Room for "+1 h" (the server caps a pause at max_minutes from now). */
export function canExtend(status: PauseStatus | undefined, minutes: number, left: number): boolean {
  return !!status?.paused && left + minutes <= status.max_minutes;
}
