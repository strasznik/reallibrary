import { useEffect, useMemo, useState } from "react";
import type { Job } from "../api";
import { t } from "../i18n";

/** "45 s", "12 min 30 s", "1 h 05 min" (a running time, to the second below an hour). */
export function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`;
  const h = Math.floor(s / 3600);
  return `${h} h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")} min`;
}

/** An estimate, rounded the way it deserves: "< 1 min", "12 min", "1 h 05 min". */
export function formatEstimate(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return t("< 1 min");
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min`;
  return `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} min`;
}

/** The current time, ticking every second while ``active`` (no extra requests: computed in the browser). */
export function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [active]);
  return now;
}

/** 0.39: how long a job runs and how long it will still take (services/job_eta.py), as one line. The server's
 * clock (``server_now``) gives the offset, so a phone with a wrong clock still shows the right time. */
export function JobTiming({ job, now }: { job: Job; now: number }) {
  // when this answer arrived, and how far the server's clock is from ours
  const { offset, received } = useMemo(() => {
    const at = Date.now();
    return { offset: job.server_now ? Date.parse(job.server_now) - at : 0, received: at };
  }, [job.server_now]);
  const since = Math.max(0, (now - received) / 1000);
  const parts: string[] = [];
  if (job.status === "running" && job.started_at) {
    parts.push(formatDuration((now + offset - Date.parse(job.started_at)) / 1000));
    if (job.eta_kind === "rate" && job.eta_s != null) parts.push(t("~{d} left", { d: formatEstimate(Math.max(0, job.eta_s - since)) }));
    else if (job.eta_kind === "estimating") parts.push(t("estimating…"));
    else if (job.eta_kind === "typical" && job.typical_s != null) parts.push(t("usually ~{d}", { d: formatEstimate(job.typical_s) }));
  } else if (job.status === "queued") {
    if (job.typical_s != null) parts.push(t("usually ~{d}", { d: formatEstimate(job.typical_s) }));
    if (job.starts_in_s != null) parts.push(t("starts in ~{d}", { d: formatEstimate(Math.max(0, job.starts_in_s - since)) }));
  } else if (job.started_at && job.finished_at) {
    parts.push(formatDuration((Date.parse(job.finished_at) - Date.parse(job.started_at)) / 1000));
  }
  if (!parts.length) return null;
  return <span className="small muted job-timing">{parts.join(" · ")}</span>;
}
