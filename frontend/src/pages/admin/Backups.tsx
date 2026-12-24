// Admin -> System: the backups.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, RotateCcw, Save, Trash2, Upload } from "lucide-react";
import { useRef, useState } from "react";
import { api, uploadFile, type BackupInfo } from "../../api";
import { Confirm } from "../../components/Modal";
import FoldedList from "../../components/FoldedList";
import { LoadError } from "../../components/LoadError";
import { useRun, useToast } from "../../components/Toast";
import { t } from "../../i18n";
import { follow } from "../../restoreWatch";
import { bytes, dateTime } from "../../util";
import { NumberSetting, reg, useSettings } from "../../components/SettingControls";

export default function Backups() {
  const qc = useQueryClient();
  const toast = useToast();
  const run = useRun();
  const { settings: s, save } = useSettings();
  const { data: backups, error, refetch, isFetching } = useQuery({
    queryKey: ["backups"],
    queryFn: () => api.get<BackupInfo[]>("/admin/backups"),
    refetchInterval: 5000,
  });
  const [restoring, setRestoring] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [uploading, setUploading] = useState<number | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  const create = async () => {
    if (!(await run(() => api.post("/admin/backups")))) return;
    toast(t("Creating a backup…"));
    setTimeout(() => qc.invalidateQueries({ queryKey: ["backups"] }), 1500);
  };
  // restore/remove are called from Confirm, which reports a failure and keeps the dialog open
  const restore = async (name: string) => {
    const { job_id } = await api.post<{ job_id: number }>(`/admin/backups/${encodeURIComponent(name)}/restore`);
    follow({ id: job_id, state: "running" }); // components/RestoreNotice.tsx: the end of it, on whatever page
    toast(t("Restoring the backup — you may need to sign in again afterwards."), "info");
  };
  const remove = async (name: string) => {
    await api.del(`/admin/backups/${encodeURIComponent(name)}`);
    toast(t("Deleted"), "success");
    qc.invalidateQueries({ queryKey: ["backups"] });
  };
  const upload = async (file: File) => {
    setUploading(0);
    const ok = await run(() => uploadFile("/api/admin/backups/upload", file, setUploading), t("Backup uploaded — you can restore it now"));
    if (ok) qc.invalidateQueries({ queryKey: ["backups"] });
    setUploading(null);
  };

  return (
    <>
      <section className="panel" id="backups">
        <div className="panel-title">{t("Database and settings backups")}</div>
        <p className="muted small">
          {t(
            "A backup holds the database (reading progress, metadata, users), the settings — including the ComicVine key, so keep it safe — and the notes and subtitles kept in the data folder. Comic files are not included.",
          )}{" "}
          {t("With in-place libraries, copy the folders “own” and “extras” of the data folder too: pictures and files added to notes, variant covers, found covers and extracted audio are only there.")}{" "}
          {t("New backups are restored to a temporary database and checked before rotation.")}{" "}
          {t("Last backup")}: {dateTime(s?.last_backup_at)}.
        </p>
        <div className="row gap-s wrap">
          <button className="btn btn-primary" onClick={create}>
            <Save size={16} /> {t("Back up now")}
          </button>
          <button className="btn" onClick={() => fileInput.current?.click()} disabled={uploading !== null}>
            <Upload size={16} /> {uploading !== null ? t("Uploading {p}%", { p: Math.round(uploading * 100) }) : t("Upload a backup file")}
          </button>
          <input ref={fileInput} type="file" accept=".zip" hidden onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
        </div>
        {s && (
          <div className="mt">
            <NumberSetting {...reg("auto_backup_days")} hint={t("0 = off")} value={s.auto_backup_days} suffix={t("days")} onSave={(v) => save({ auto_backup_days: v })} />
            <NumberSetting {...reg("backup_keep")} hint={undefined} value={s.backup_keep} suffix={t("latest backups")} onSave={(v) => save({ backup_keep: v })} />
          </div>
        )}
        {!backups ? (
          error ? <LoadError error={error} onRetry={refetch} busy={isFetching} /> : <div className="page-loading" />
        ) : !backups.length ? (
          <p className="muted">{t("No backups yet.")}</p>
        ) : (
        <FoldedList id="backups" count={backups.length}>
          <div className="table-wrap mt">
            <table className="table">
              <thead>
                <tr>
                  <th>{t("File")}</th>
                  <th className="hide-phone">{t("Size")}</th>
                  <th>{t("Date")}</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {backups.map((b) => (
                  <tr key={b.name}>
                    <td className="col-title">{b.name}
                      <div className="muted small">{b.verified ? t("Backup verified") : t("Verification pending")}</div>
                    </td>
                    <td className="nowrap hide-phone">{bytes(b.size)}</td>
                    <td className="nowrap wrap-phone">{dateTime(b.created_at)}</td>
                    <td className="nowrap wrap-phone">
                      <div className="row gap-s wrap">
                      <button className="btn btn-small" onClick={() => run(
                        () => api.post(`/admin/backups/${encodeURIComponent(b.name)}/verify`), t("Verification queued")
                      )}>{t("Verify backup")}</button>
                      <a className="btn btn-small" href={`/api/admin/backups/${encodeURIComponent(b.name)}`} download title={t("Download")}>
                        <Download size={14} />
                      </a>
                      <button className="btn btn-small" onClick={() => setRestoring(b.name)} title={t("Restore")}>
                        <RotateCcw size={14} />
                      </button>
                      <button className="btn btn-small btn-danger-ghost" title={t("Delete")} onClick={() => setDeleting(b.name)}>
                        <Trash2 size={14} />
                      </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </FoldedList>
        )}
      </section>
      {restoring && (
        <Confirm
          title={t("Restore this backup?")}
          text={t("The current database will be replaced with {name}. A safety backup of the current state is created first.", { name: restoring })}
          confirmLabel="Restore"
          danger
          onConfirm={() => restore(restoring)}
          onClose={() => setRestoring(null)}
        />
      )}
      {deleting && (
        <Confirm
          title={t("Delete this backup?")}
          text={t("{name} is deleted permanently. This cannot be undone.", { name: deleting })}
          confirmLabel="Delete"
          danger
          onConfirm={() => remove(deleting)}
          onClose={() => setDeleting(null)}
        />
      )}
    </>
  );
}
