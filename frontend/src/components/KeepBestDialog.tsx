import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Award, ShieldCheck, Trash2 } from "lucide-react";
import { useState } from "react";
import { api, serverText, type DuplicateGroup, type DuplicateMember } from "../api";
import { t } from "../i18n";
import { keepBestBody, keepBestToast, keepBestTotals, setAllGroups, toggleGroup, type KeepBestPreview } from "../keepBest";
import { bytes, comicTitle, cx } from "../util";
import Modal, { TrashNote } from "./Modal";
import { useRun, useToast } from "./Toast";

/** 0.51: "Keep the best, trash the rest" over every group the page shows: a preview first (what stays, what
 *  goes, protected copies with the reason), groups can be unticked, then one trash job (restorable). */
export default function KeepBestDialog({
  groups,
  onClose,
  onDone,
}: {
  groups: DuplicateGroup[];
  onClose: () => void;
  /** after the job was queued (the page drops its own ticks: the groups are being resolved) */
  onDone?: () => void;
}) {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const ids = groups.map((g) => g.id);
  const { data, isLoading, error } = useQuery({
    queryKey: ["keep-best-preview", ids],
    queryFn: () => api.post<KeepBestPreview>("/duplicates/keep-best/preview", { group_ids: ids }),
    gcTime: 0,
  });
  const [unticked, setUnticked] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const members = new Map<number, DuplicateMember>(groups.flatMap((g) => g.members.map((m) => [m.id, m] as const)));
  const plans = data?.groups ?? [];
  const totals = keepBestTotals(plans, unticked);
  const withWork = plans.filter((p) => p.trash.length > 0);
  const nothing = plans.length - withWork.length;
  const name = (id: number) => members.get(id)?.file_name ?? `#${id}`;

  const confirm = async () => {
    setBusy(true);
    let res: { job_id: number; queued: number; dropped: unknown[] } | undefined;
    const ok = await run(async () => {
      res = await api.post("/duplicates/keep-best", keepBestBody(plans, unticked));
    });
    setBusy(false);
    if (!ok || !res) return;
    toast(keepBestToast(res, t));
    qc.invalidateQueries({ queryKey: ["duplicates"] });
    onDone?.();
    onClose();
  };

  return (
    <Modal
      title={t("Keep the best, trash the rest")}
      onClose={onClose}
      wide
      footer={
        <>
          <button className="btn" onClick={onClose}>
            {t("Cancel")}
          </button>
          <button className="btn btn-danger" disabled={busy || !totals.files} onClick={confirm}>
            <Trash2 size={16} /> {t("Move {n} file(s) to the trash", { n: totals.files })}
          </button>
        </>
      }
    >
      <div className="prose">
        {isLoading ? (
          <div className="page-loading" />
        ) : error ? (
          <p className="warn-text">{serverText((error as Error).message)}</p>
        ) : (
          <>
            <p className="strong">
              {t("{n} file(s), {size} in total, from {g} group(s) go to the trash. You can restore them from the trash.", {
                n: totals.files,
                size: bytes(totals.size),
                g: totals.groups,
              })}
            </p>
            <p className="muted small">
              {t("In each group the best version stays (most pages, then sharper pages, a better source, a larger file). Another format of a book, an attachment and another language always stay. Every file is checked again before it moves.")}{" "}
              <TrashNote />
            </p>
            {withWork.length > 1 && (
              <div className="row gap-s mb">
                <button className="btn btn-small" onClick={() => setUnticked(setAllGroups(plans, true))}>
                  {t("Tick all")}
                </button>
                <button className="btn btn-small" onClick={() => setUnticked(setAllGroups(plans, false))}>
                  {t("Untick all")}
                </button>
              </div>
            )}
            <ul className="keep-best-list">
              {withWork.map((p) => {
                const best = p.best_id != null ? members.get(p.best_id) : undefined;
                const on = !unticked.has(p.group_id);
                return (
                  <li key={p.group_id} className={cx("keep-best-group", !on && "muted")}>
                    <label className="check strong">
                      <input type="checkbox" checked={on} onChange={() => setUnticked(toggleGroup(unticked, p.group_id))} />
                      {best ? comicTitle(best) : `#${p.group_id}`}
                      <span className="muted small">
                        {" "}
                        — {t("{n} file(s)", { n: p.trash.length })}, {bytes(p.size)}
                      </span>
                    </label>
                    <div className="small ok-text">
                      <Award size={12} /> {t("Stays")}: {name(p.keep[0]?.comic_id)}
                      {p.tie && <span className="muted"> ({t("all copies equal: the first one stays")})</span>}
                    </div>
                    {p.keep.slice(1).map((k) => (
                      <div key={k.comic_id} className="small ok-text">
                        <ShieldCheck size={12} /> {t("Stays")}: {name(k.comic_id)} — {serverText(k.reason ?? "")}
                      </div>
                    ))}
                    {p.trash.map((x) => (
                      <div key={x.comic_id} className="small warn-text">
                        <Trash2 size={12} /> {t("To the trash")}: {name(x.comic_id)} ({bytes(x.file_size)})
                      </div>
                    ))}
                  </li>
                );
              })}
            </ul>
            {nothing > 0 && (
              <p className="muted small">
                {t("Groups with nothing to move (every other copy is protected): {n}", { n: nothing })}
              </p>
            )}
          </>
        )}
      </div>
    </Modal>
  );
}
