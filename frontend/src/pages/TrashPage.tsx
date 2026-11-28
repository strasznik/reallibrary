import { useQuery, useQueryClient } from "@tanstack/react-query";
import { RotateCcw, Trash2 } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router";
import { api, ApiError, type TrashData, type TrashItem } from "../api";
import { Cover, Empty } from "../components/Cards";
import { LoadError } from "../components/LoadError";
import { Confirm } from "../components/Modal";
import { useToast } from "../components/Toast";
import { t, tn } from "../i18n";
import { bytes, dateTime } from "../util";

const REASON: Record<TrashItem["reason"], string> = {
  manual: "Removed by hand",
  duplicate: "Duplicate",
  dump: "Rejected in Dump",
  replaced: "Replaced by a newer file",
  converted: "Converted to CBZ",
  variant: "Variant cover",
};

export default function TrashPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const navigate = useNavigate();
  const { data, isLoading, error, refetch, isFetching } = useQuery({ queryKey: ["trash"], queryFn: () => api.get<TrashData>("/trash") });
  const [confirm, setConfirm] = useState<null | "empty" | TrashItem>(null);

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["trash"] });
    qc.invalidateQueries({ queryKey: ["trash-summary"] });
    qc.invalidateQueries({ queryKey: ["badges"] });
  };
  const run = async <T,>(fn: () => Promise<T>): Promise<T | undefined> => {
    try {
      return await fn();
    } catch (err) {
      toast(err instanceof ApiError ? err.message : t("Error"), "error");
    }
  };

  const restore = async (item: TrashItem) => {
    const res = await run(() => api.post<{ comic_id: number | null; audiobook_id?: number | null; video_id?: number | null; podcast_id?: number | null }>(`/trash/${item.id}/restore`));
    if (res) {
      toast(t("Restored: {name}", { name: item.file_name }), "success");
      refresh();
      qc.invalidateQueries();
      if (res.comic_id) navigate(`/comic/${res.comic_id}`); // a variant cover (0.29) has no page of its own
      else if (res.audiobook_id) navigate(`/audiobook/${res.audiobook_id}`);
      else if (res.video_id) navigate(`/video/${res.video_id}`); // a course or one of its attachments
      else if (res.podcast_id) navigate(`/podcast/${res.podcast_id}`); // a podcast or one episode's video
    }
  };
  const remove = async (item: TrashItem) => {
    if (await run(() => api.del(`/trash/${item.id}`))) {
      toast(t("Deleted permanently"), "success");
      refresh();
    }
  };
  const empty = async () => {
    const res = await run(() => api.post<{ deleted: number; freed: number }>("/trash/empty"));
    if (res) {
      toast(t("Trash emptied: {n} file(s), {size} freed", { n: res.deleted, size: bytes(res.freed) }), "success");
      refresh();
    }
  };

  const items = data?.items ?? [];
  const total = items.reduce((n, i) => n + i.file_size, 0);

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>{t("Trash")}</h1>
          <div className="muted">
            {data && data.retention_days > 0
              ? tn(data.retention_days, "Removed files wait here for {n} day, then they are deleted permanently.", "Removed files wait here for {n} days, then they are deleted permanently.")
              : t("Removed files stay here until you empty the trash.")}{" "}
            {t("Files you put into the trash folder yourself are not touched.")}
          </div>
        </div>
        <button className="btn btn-danger" disabled={!items.length} onClick={() => setConfirm("empty")}>
          <Trash2 size={16} /> {t("Empty trash")}
        </button>
      </div>

      {isLoading ? (
        <div className="page-loading" />
      ) : error && !data ? (
        <LoadError error={error} onRetry={refetch} busy={isFetching} />
      ) : !items.length ? (
        <Empty>{t("The trash is empty.")}</Empty>
      ) : (
        <>
          <div className="muted small mb">
            {tn(items.length, "{n} file", "{n} files")} · {bytes(total)} · <code>{data?.path}</code>
          </div>
          <div className="trash-list">
            {items.map((item) => (
              <div key={item.id} className="trash-item">
                <Cover src={item.cover_url} alt={item.file_name} />
                <div className="trash-info">
                  <div className="strong break">{item.file_name}</div>
                  <div className="muted small break">{item.original_path}</div>
                  <div className="small">
                    {t(REASON[item.reason])} · {bytes(item.file_size)} · {t("removed {when}", { when: dateTime(item.trashed_at) })}
                  </div>
                  <div className="warn-text small">
                    {item.expires_at
                      ? t("Deleted permanently on {when}", { when: dateTime(item.expires_at) })
                      : t("Kept until you empty the trash")}
                  </div>
                  <div className="row gap-s wrap">
                    <button className="btn btn-small" onClick={() => restore(item)}>
                      <RotateCcw size={14} /> {t("Restore from trash")}
                    </button>
                    <button className="btn btn-small btn-danger-ghost" onClick={() => setConfirm(item)}>
                      <Trash2 size={14} /> {t("Delete now")}
                    </button>
                  </div>
                </div>
              </div>
            ))}
          </div>
        </>
      )}

      {confirm === "empty" && (
        <Confirm
          title={t("Empty the trash?")}
          text={t("{n} file(s) ({size}) will be deleted permanently. This cannot be undone.", { n: items.length, size: bytes(total) })}
          confirmLabel="Delete permanently"
          danger
          onConfirm={empty}
          onClose={() => setConfirm(null)}
        />
      )}
      {confirm && confirm !== "empty" && (
        <Confirm
          title={t("Delete permanently?")}
          text={t("{name} will be deleted from disk. This cannot be undone.", { name: confirm.file_name })}
          confirmLabel="Delete permanently"
          danger
          onConfirm={() => remove(confirm)}
          onClose={() => setConfirm(null)}
        />
      )}
    </div>
  );
}
