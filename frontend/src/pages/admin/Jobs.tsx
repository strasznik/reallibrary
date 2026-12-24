// Admin -> Jobs (moved out of pages/AdminPage.tsx in 0.90, a chunk loaded on first use): the job history, a failed
// job's retry.
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, RotateCcw } from "lucide-react";
import { useState } from "react";
import { NavLink } from "react-router";
import { api, serverText, type Job } from "../../api";
import RetryDialog from "../../components/RetryDialog";
import { t } from "../../i18n";
import { JobTiming, useNow } from "../../components/JobTiming";
import { cx, dateTime } from "../../util";
import { jobMessage } from "../../jobMessages";

// --- jobs -------------------------------------------------------------------------------------

const JOB_STATUS: Record<Job["status"], string> = {
  queued: "queued",
  running: "running",
  done: "done",
  failed: "failed",
  interrupted: "interrupted",
  stopped: "stopped", // 0.90: ended early (a service could not be asked, or someone stopped it - "Stop" on a media-lane job)
};

/** 0.74: the job history and "Retry failed"; starting a job by hand is in Tools. */
export default function Jobs() {
  const { data: jobs } = useQuery({ queryKey: ["jobs"], queryFn: () => api.get<Job[]>("/jobs?limit=60"), refetchInterval: 2500 });
  const now = useNow(!!jobs?.some((j) => j.status === "running" || j.status === "queued"));
  const [retrying, setRetrying] = useState<Job | null>(null);
  return (
    <div className="settings">
      <section className="panel">
        <div className="panel-title">{t("Job history")}</div>
        <p className="muted small">
          <NavLink to="/admin/tools">
            {t("Start a job by hand: Tools")} <ArrowRight size={13} />
          </NavLink>
        </p>
        <div className="table-wrap">
          <table className="table jobs-table">
            <thead>
              <tr>
                <th>{t("Job")}</th>
                <th>{t("Status")}</th>
                <th>{t("Result")}</th>
                <th>{t("Time")}</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {jobs?.map((j) => (
                <tr key={j.id}>
                  <td className="job-name">{t(j.label)}</td>
                  <td className={cx("nowrap job-status", (j.status === "failed" || j.status === "interrupted") && "warn-text", j.status === "running" && "accent-text", j.status === "stopped" && "stopped-text")}>
                    {t(JOB_STATUS[j.status])}
                    {j.status === "running" && j.total > 0 && ` ${j.progress}/${j.total}`}
                    {j.failed_items > 0 && <div className="small warn-text">{t("{n} item(s) failed", { n: j.failed_items })}</div>}
                    {j.attempt > 1 && <div className="small muted">{t("attempt {n}", { n: j.attempt })}</div>}
                  </td>
                  {/* 0.74: the column takes the rest of the width; results with numbers are translated piece by piece */}
                  <td className="small job-result">
                    {j.message && jobMessage(j.message, t, serverText)}
                    {j.failed_examples.length > 0 && (
                      <div className="muted">{jobMessage(j.failed_examples.map((f) => f.error).filter((v, i, a) => a.indexOf(v) === i).slice(0, 2).join("; "), t, serverText)}</div>
                    )}
                  </td>
                  <td className="nowrap small job-time">
                    {dateTime(j.finished_at ?? j.started_at ?? j.created_at)}
                    <div><JobTiming job={j} now={now} /></div>
                  </td>
                  <td className="job-actions">
                    {j.retryable && (
                      <button className="btn btn-small" onClick={() => setRetrying(j)}>
                        <RotateCcw size={14} /> {j.failed_items > 0 ? t("Retry failed") : t("Retry")}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      {retrying && <RetryDialog job={retrying} onClose={() => setRetrying(null)} />}
    </div>
  );
}
