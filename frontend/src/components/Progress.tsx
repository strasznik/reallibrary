import { useEffect, useState, useSyncExternalStore } from "react";
import { busySubscribe, inFlight } from "../api";
import { cx } from "../util";

/** Determinate (value 0..1) or indeterminate progress bar. */
export function ProgressBar({ value, className }: { value?: number | null; className?: string }) {
  const determinate = value !== undefined && value !== null && Number.isFinite(value);
  return (
    <div
      className={cx("pbar", !determinate && "pbar-indeterminate", className)}
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={determinate ? Math.round(value! * 100) : undefined}
    >
      <div style={determinate ? { width: `${Math.max(2, Math.min(100, value! * 100))}%` } : undefined} />
    </div>
  );
}

/** Seconds since mount — for "this can take a while" waits. */
export function useElapsed(running = true): number {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    if (!running) return;
    const start = Date.now();
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - start) / 1000)), 500);
    return () => clearInterval(timer);
  }, [running]);
  return seconds;
}

/** Thin bar at the top of the window while any API request takes longer than a moment. */
export function TopProgress() {
  const busy = useSyncExternalStore(busySubscribe, () => inFlight() > 0);
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    if (!busy) {
      setVisible(false);
      return;
    }
    const timer = setTimeout(() => setVisible(true), 250);
    return () => clearTimeout(timer);
  }, [busy]);
  return visible ? <div className="top-progress" aria-hidden /> : null;
}
