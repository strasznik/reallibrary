// 0.90: "Stop" on a media-lane job (subtitles from Whisper or YouTube, video thumbnails): the jobs dock and the
// course page's subtitle job line. Asks first; a queued job ends at once, a running one at its next step (its ffmpeg or
// yt-dlp run is killed, a Whisper request abandoned). What the job made stays, it ends as "stopped" and never starts
// again by itself (backend POST /api/jobs/{id}/stop).
import { Square } from "lucide-react";
import { useState } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { Confirm } from "./Modal";

export default function StopJobButton({ jobId, stopping, onStopped }: { jobId: number; stopping?: boolean; onStopped?: () => void }) {
  const [ask, setAsk] = useState(false);
  if (stopping) return <span className="small muted" data-testid={`job-stopping-${jobId}`}>{t("Stopping…")}</span>;
  return (
    <>
      <button className="btn btn-small" onClick={() => setAsk(true)} data-testid={`job-stop-${jobId}`} title={t("Stop this job")}>
        <Square size={12} /> {t("Stop")}
      </button>
      {ask && (
        <Confirm
          title={t("Stop this job?")}
          text={t("What it has made so far stays. It does not start again by itself; you can start it again later.")}
          confirmLabel="Stop"
          danger
          onConfirm={async () => {
            await api.post(`/jobs/${jobId}/stop`);
            onStopped?.();
          }}
          onClose={() => setAsk(false)}
        />
      )}
    </>
  );
}
