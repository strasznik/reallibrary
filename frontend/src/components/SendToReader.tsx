// 0.56: a book page's "Send to Kindle" (e-mail, a job) and "Download for Kobo" (KEPUB by kepubify, a job, then the
// download). The job's own result comes from /reader/jobs/{id} (the jobs dock hides messages from other users).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Loader2, Send } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { api, ApiError, serverText } from "../api";
import { t } from "../i18n";
import { kindleState, koboState, type ReaderJob, type SendInfo } from "../sendToReader";
import { useToast } from "./Toast";

const POLL_MS = 1500;
const GIVE_UP_MS = 15 * 60 * 1000;

function useJobWatch() {
  const timer = useRef<number | null>(null);
  useEffect(() => () => {
    if (timer.current) window.clearTimeout(timer.current);
  }, []);
  return (id: number): Promise<ReaderJob> =>
    new Promise((resolve, reject) => {
      const started = Date.now();
      const tick = async () => {
        try {
          const job = await api.get<ReaderJob>(`/reader/jobs/${id}`);
          if (job.status === "done" || job.status === "failed" || job.status === "interrupted" || job.status === "stopped") return resolve(job);
          if (Date.now() - started > GIVE_UP_MS) return reject(new Error("timeout"));
          timer.current = window.setTimeout(tick, POLL_MS);
        } catch (err) {
          reject(err);
        }
      };
      timer.current = window.setTimeout(tick, 500);
    });
}

export default function SendToReader({ comicId }: { comicId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const watch = useJobWatch();
  const [busy, setBusy] = useState<"kindle" | "kobo" | null>(null);
  const { data: info } = useQuery({
    queryKey: ["send-info", comicId],
    queryFn: () => api.get<SendInfo>(`/comics/${comicId}/send-info`),
  });
  const kindle = kindleState(info?.kindle, t);
  const kobo = koboState(info?.kobo, t);
  const refresh = () => qc.invalidateQueries({ queryKey: ["send-info", comicId] });
  const fail = (err: unknown) => toast(err instanceof ApiError ? err.message : t("Error"), "error");

  const download = () => {
    const a = document.createElement("a");
    a.href = `/api/comics/${comicId}/converted/kobo`;
    a.download = "";
    document.body.appendChild(a);
    a.click();
    a.remove();
  };

  const sendKindle = async () => {
    setBusy("kindle");
    try {
      const { job_id } = await api.post<{ job_id: number }>(`/comics/${comicId}/send/kindle`);
      const job = await watch(job_id);
      if (job.status === "done") toast(t("Sent to your Kindle. It shows up in the library in a few minutes."), "success");
      else toast(job.message ? serverText(job.message) : t("Sending failed"), "error");
    } catch (err) {
      fail(err);
    } finally {
      setBusy(null);
      refresh();
    }
  };

  const forKobo = async () => {
    if (kobo.action === "download") return download();
    setBusy("kobo");
    try {
      const res = await api.post<{ job_id?: number; ready?: boolean }>(`/comics/${comicId}/convert/kobo`);
      if (res.job_id) {
        const job = await watch(res.job_id);
        if (job.status !== "done") {
          toast(job.message ? serverText(job.message) : t("The conversion failed"), "error");
          return;
        }
      }
      download();
    } catch (err) {
      fail(err);
    } finally {
      setBusy(null);
      refresh();
    }
  };

  if (!info) return null;
  return (
    <section className="send-reader">
      <div className="row gap-s wrap">
        <button className="btn btn-small" disabled={!kindle.enabled || busy !== null} onClick={sendKindle} title={kindle.hint}>
          {busy === "kindle" ? <Loader2 size={14} className="spin" /> : <Send size={14} />} {t("Send to Kindle")}
        </button>
        <button className="btn btn-small" disabled={!kobo.enabled || busy !== null} onClick={forKobo} title={kobo.hint}>
          {busy === "kobo" ? <Loader2 size={14} className="spin" /> : <Download size={14} />} {kobo.label}
        </button>
      </div>
      {!kindle.enabled && kindle.hint && (
        <div className="small muted">
          {kindle.hint}
          {info.kindle.setup === "address" && (
            <>
              {" "}
              <Link to="/account#reader">{t("My account")}</Link>
            </>
          )}
        </div>
      )}
      {busy && <div className="small muted">{busy === "kindle" ? t("Sending… (progress in the jobs panel)") : t("Converting… (progress in the jobs panel)")}</div>}
    </section>
  );
}
