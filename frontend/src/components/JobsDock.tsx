import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronUp, CircleCheck, CircleStop, CircleX, Pause, Play } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, JOB_STARTED_EVENT, serverText, type Job } from "../api";
import { useUser } from "../App";
import { canExtend, minutesLeft, type PauseStatus } from "../backgroundPause";
import { t, tn } from "../i18n";
import { jobMessage } from "../jobMessages";
import { refreshAfterJobs } from "../jobRefresh";
import { dockHead } from "../jobsDock";
import { cx } from "../util";
import { ProgressBar } from "./Progress";
import { JobTiming, useNow } from "./JobTiming";
import RetryDialog from "./RetryDialog";
import StopJobButton from "./StopJobButton";
import { useRun } from "./Toast";

const PHONE = "(max-width: 640px)";

/** Floating panel with a progress bar for every background job, on every page. */
export default function JobsDock() {
  const qc = useQueryClient();
  const { data: active, refetch } = useQuery({
    queryKey: ["jobs-active"],
    queryFn: () => api.get<Job[]>("/jobs/active"),
    // the only poller for active jobs (Layout shares this query): 2 s while something runs, 15 s idle
    refetchInterval: (q) => ((q.state.data?.length ?? 0) > 0 ? 2000 : 15000),
  });
  // 0.51: "Pause background work" (the user's own jobs and the fast lane keep running); shown while it lasts, also
  // with no job in the list
  const user = useUser();
  const run = useRun();
  const { data: pause, dataUpdatedAt: pauseAt } = useQuery({
    queryKey: ["jobs-pause"],
    queryFn: () => api.get<PauseStatus>("/jobs/pause"),
    refetchInterval: (q) => (q.state.data?.paused ? 15000 : 60000),
  });
  const setPause = async (path: string, body?: object) => {
    if (await run(() => api.post(path, body ?? {}))) {
      qc.invalidateQueries({ queryKey: ["jobs-pause"] });
      refetch();
    }
  };
  const [finished, setFinished] = useState<Job[]>([]);
  // a phone: starts folded to its one-line head (with the running job's bar), a tap opens the list
  const [collapsed, setCollapsed] = useState(() => window.matchMedia?.(PHONE).matches ?? false);
  const [retrying, setRetrying] = useState<Job | null>(null);
  const seen = useRef(new Set<number>());

  // the finished job, null while it still runs, "gone" when it was cleaned up already
  const showResult = useCallback(async (id: number): Promise<Job | null | "gone"> => {
    try {
      const job = await api.get<Job>(`/jobs/${id}`);
      if (job.status !== "done" && job.status !== "failed" && job.status !== "stopped") return null;
      setFinished((f) => [job, ...f.filter((x) => x.id !== id)].slice(0, 4));
      // a failed or stopped job's message (why) stays longer
      setTimeout(() => setFinished((f) => f.filter((x) => x.id !== id)), job.status === "done" ? 6000 : 15000);
      return job;
    } catch {
      return "gone"; // job cleaned up
    }
  }, []);

  // a job started from the UI is always shown — as progress, or (if it was quick) as its result
  useEffect(() => {
    const onStart = (e: Event) => {
      const id = (e as CustomEvent<number>).detail;
      seen.current.add(id);
      setTimeout(async () => {
        const job = await showResult(id);
        if (job === null) refetch();
        // finished before the active list ever showed it, so Layout's "jobs ended" refresh never fires:
        // refresh here what this job can have changed (0.36; an unknown job: everything, as before)
        else refreshAfterJobs(qc, job === "gone" ? ["?"] : [job.type]);
      }, 400);
    };
    window.addEventListener(JOB_STARTED_EVENT, onStart);
    return () => window.removeEventListener(JOB_STARTED_EVENT, onStart);
  }, [refetch, showResult, qc]);

  // jobs that disappear from the active list: show their result for a few seconds
  useEffect(() => {
    const ids = new Set((active ?? []).map((j) => j.id));
    const gone = [...seen.current].filter((id) => !ids.has(id));
    seen.current = ids;
    gone.forEach((id) => showResult(id));
  }, [active, showResult]);

  const jobs = [...(active ?? []), ...finished];
  const paused = !!pause?.paused;
  const shown = jobs.length > 0 || paused;

  // the page keeps room under its last element for the dock (CSS var --jobs-dock-space on <html>), so the dock
  // never covers a button at the bottom of the page
  const dock = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = dock.current;
    const root = document.documentElement;
    if (!shown || !el) {
      root.style.removeProperty("--jobs-dock-space");
      return;
    }
    const measure = () => root.style.setProperty("--jobs-dock-space", `${Math.ceil(window.innerHeight - el.getBoundingClientRect().top) + 8}px`);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    window.addEventListener("resize", measure);
    return () => {
      ro.disconnect();
      window.removeEventListener("resize", measure);
      root.style.removeProperty("--jobs-dock-space");
    };
  }, [shown]);

  const running = active?.find((j) => j.status === "running");
  const now = useNow(!!shown && (!!active?.length || paused));  // 0.39: the timers tick in the browser, no extra polling
  if (!shown) return null;
  const left = minutesLeft(pause, pauseAt, now);
  const head = dockHead(active?.length ?? 0, finished, paused);
  const pauseRow = paused ? (
    <div className="jobs-dock-pause">
      <div className="small strong">
        <Pause size={13} /> {t("Background work paused, {n} min left", { n: left })}
      </div>
      {user.is_admin && (
        <div className="row gap-s">
          <button className="btn btn-small" onClick={() => setPause("/jobs/resume")}>
            <Play size={13} /> {t("Resume now")}
          </button>
          {canExtend(pause, 60, left) && (
            <button className="btn btn-small" onClick={() => setPause("/jobs/pause", { minutes: 60, extend: true })}>
              {t("+1 h")}
            </button>
          )}
        </div>
      )}
    </div>
  ) : null;

  return (
    <div ref={dock} className={cx("jobs-dock", collapsed && "collapsed")} role="status" aria-live="polite">
      <button className="jobs-dock-head" onClick={() => setCollapsed(!collapsed)}>
        {head.failed > 0 && (
          <CircleX size={14} className="warn-text" aria-label={head.say === "working" ? tn(head.failed, "{n} job failed", "{n} jobs failed") : undefined} />
        )}
        {head.say === "stopped" && <CircleStop size={14} className="stopped-text" />}
        <span className="grow">
          {head.say === "working"
            ? t("Working: {n} job(s)", { n: head.n })
            : head.say === "failed"
              ? tn(head.n, "{n} job failed", "{n} jobs failed")
              : head.say === "stopped"
                ? tn(head.n, "{n} job stopped", "{n} jobs stopped")
                : head.say === "paused" ? t("Background work paused") : t("Done")}
        </span>
        {collapsed ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
      </button>
      {collapsed ? (
        running && <ProgressBar value={running.total ? running.progress / running.total : null} />
      ) : (
        <>
        {pauseRow}
        <ul>
          {jobs.map((j) => {
            const done = j.status === "done" || j.status === "failed" || j.status === "stopped";
            return (
              <li key={j.id}>
                <div className="row gap-s center-v">
                  {j.status === "done" && <CircleCheck size={14} className="ok-text" />}
                  {j.status === "failed" && <CircleX size={14} className="warn-text" />}
                  {/* 0.90: ended early (a service could not be asked, or someone stopped it) */}
                  {j.status === "stopped" && <CircleStop size={14} className="stopped-text" aria-label={t("stopped")} />}
                  <span className="strong small grow ellipsis">{t(j.label)}</span>
                  {!done && j.total > 0 && (
                    <span className="small mono muted">
                      {j.progress}/{j.total}
                    </span>
                  )}
                  {j.status === "queued" && <span className="small muted">{j.held ? t("paused") : t("queued")}</span>}
                  {/* 0.90: subtitle and video thumbnail jobs can be stopped */}
                  {user.is_admin && !done && j.stoppable && (
                    <StopJobButton jobId={j.id} stopping={j.stop_requested} onStopped={() => refetch()} />
                  )}
                </div>
                {!done && <ProgressBar value={j.status === "queued" ? 0 : j.total ? j.progress / j.total : null} />}
                {!done && <JobTiming job={j} now={now} />}
                {j.message && <div className="small muted ellipsis" title={j.message}>{jobMessage(j.message, t, serverText)}</div>}
                {done && j.retryable && (
                  <button className="btn btn-small" onClick={() => setRetrying(j)}>
                    {j.failed_items > 0 ? t("Retry failed") : t("Retry")}
                  </button>
                )}
              </li>
            );
          })}
        </ul>
        {user.is_admin && !paused && !!active?.length && (
          <button
            className="btn btn-small jobs-dock-pause-btn"
            title={t("Background scans, OCR and automatic AI wait; your own jobs and Dump accepts keep running")}
            onClick={() => setPause("/jobs/pause", { minutes: 60 })}
          >
            <Pause size={13} /> {t("Pause background work for 1 h")}
          </button>
        )}
        </>
      )}
      {retrying && <RetryDialog job={retrying} onClose={() => setRetrying(null)} />}
    </div>
  );
}
