import { useEffect, useState } from "react";
import { api, ApiError, type Job } from "../api";
import { t } from "../i18n";
import { follow } from "../restoreWatch";
import Modal from "./Modal";
import { ProgressBar } from "./Progress";
import { useRun } from "./Toast";

interface Check {
  retryable: boolean;
  items: number | null;
  skipped: { id: number; reason: string }[];
  warnings: string[];
}

/** Shows what a retry would do (checked against the current state) and queues it on confirm. */
export default function RetryDialog({ job, onClose }: { job: Job; onClose: () => void }) {
  const run = useRun();
  const onlyFailed = job.failed_items > 0;
  const [check, setCheck] = useState<Check | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api
      .get<Check>(`/jobs/${job.id}/retry-check?only_failed=${onlyFailed}`)
      .then(setCheck)
      .catch((err) => setError(err instanceof ApiError ? err.message : t("Error")));
  }, [job.id, onlyFailed]);

  const retry = async () => {
    setBusy(true);
    const ok = await run(async () => {
      const { job_id } = await api.post<{ job_id: number }>(`/jobs/${job.id}/retry`, { only_failed: onlyFailed });
      if (job.type === "restore") follow({ id: job_id, state: "running" }); // the page is loaded anew after it
    }, t("Retry queued"));
    setBusy(false);
    if (ok) onClose();
  };

  return (
    <Modal
      title={t("Retry: {job}", { job: t(job.label) })}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" disabled={!check?.retryable || busy} onClick={retry}>
            {t("Retry")}
          </button>
        </>
      }
    >
      {!check && !error && <ProgressBar />}
      {error && <div className="alert alert-error">{error}</div>}
      {check && (
        <div className="stack-form">
          <div className="small muted">
            {t("Checked against the current state of the library just now.")}{" "}
            {!onlyFailed
              ? t("The whole job is retried.")
              : check.items === null
                ? t("The job does everything that still waits, the items that failed included.")
                : t("Only the items that failed are retried.")}
          </div>
          {check.items !== null && <div className="strong">{t("Will be retried: {n}", { n: check.items })}</div>}
          {check.skipped.length > 0 && (
            <div>
              <div className="strong small">{t("Skipped ({n}) — the situation has changed:", { n: check.skipped.length })}</div>
              <ul className="small muted">
                {check.skipped.slice(0, 20).map((s, i) => (
                  <li key={i}>{t(s.reason)}</li>
                ))}
              </ul>
            </div>
          )}
          {check.warnings.map((w) => (
            <div key={w} className="warn-text small">
              {t(w)}
            </div>
          ))}
        </div>
      )}
    </Modal>
  );
}
