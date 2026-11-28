import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { cx } from "../util";
import Modal from "./Modal";
import { useRun, useToast } from "./Toast";

interface PublisherName {
  name: string;
  comics: number;
}

/** "Marvel", "Marvel Comics", "Marvel UK" -> one publisher: names, series, folders on disk, and later names. */
export default function MergePublishersDialog({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const { data } = useQuery({
    queryKey: ["admin-publishers"],
    queryFn: () => api.get<{ publishers: PublisherName[]; aliases: Record<string, string> }>("/admin/publishers"),
  });
  const [picked, setPicked] = useState<string[]>([]);
  const [keep, setKeep] = useState("");
  const [filter, setFilter] = useState("");
  const toggle = (name: string) => {
    const next = picked.includes(name) ? picked.filter((n) => n !== name) : [...picked, name];
    setPicked(next);
    if (!next.includes(keep)) setKeep(next[0] ?? "");
  };
  const merge = async () => {
    const ok = await run(() => api.post("/admin/publishers/merge", { target: keep, sources: picked.filter((n) => n !== keep) }));
    if (!ok) return;
    toast(t("Merging — progress in the jobs panel. Files move into the kept publisher's folder."), "success");
    qc.invalidateQueries({ queryKey: ["publishers"] });
    onClose();
  };
  const shown = (data?.publishers ?? []).filter((p) => !filter || p.name.toLowerCase().includes(filter.toLowerCase()));
  return (
    <Modal
      title={t("Merge publishers")}
      onClose={onClose}
      wide
      footer={
        <>
          <button className="btn" onClick={onClose}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" disabled={picked.length < 2 || !keep} onClick={merge}>
            {t("Merge into “{name}”", { name: keep || "…" })}
          </button>
        </>
      }
    >
      <p className="muted small">
        {t("Tick the names that are one publisher and choose the one to keep. Comics and series get that name, files move into its folder, and the other names given later (ComicVine, AI, ComicInfo.xml) become it too.")}
      </p>
      <input className="mb" value={filter} onChange={(e) => setFilter(e.target.value)} placeholder={t("Search…")} />
      <div className="merge-list">
        {shown.map((p) => (
          <div key={p.name} className={cx("merge-row", picked.includes(p.name) && "picked")}>
            <label className="check grow">
              <input type="checkbox" checked={picked.includes(p.name)} onChange={() => toggle(p.name)} />
              {p.name} <span className="muted small">{t("{n} items", { n: p.comics })}</span>
            </label>
            {picked.includes(p.name) && (
              <label className="check small">
                <input type="radio" name="keep" checked={keep === p.name} onChange={() => setKeep(p.name)} />
                {t("Keep this name")}
              </label>
            )}
          </div>
        ))}
      </div>
    </Modal>
  );
}
