import { useQueryClient } from "@tanstack/react-query";
import { BookMarked, Circle, CircleCheck, EyeOff, Pencil, Trash2 } from "lucide-react";
import { useCallback, useState } from "react";
import { api } from "../api";
import { useUser } from "../App";
import BulkEditDialog from "./BulkEditDialog";
import { BulkListButtons } from "./Lists";
import { BulkShelvesDialog } from "./Shelves";
import { Confirm } from "./Modal";
import { useRun, useToast } from "./Toast";
import { t } from "../i18n";
import { bulkTrashToast, type BulkTrashResult } from "../trashToast";

export type { BulkTrashResult };

/** Selection mode for comic grids: which ids are ticked and whether the mode is on. */
export function useBulkSelection() {
  const [active, setActive] = useState(false);
  const [ids, setIds] = useState<Set<number>>(() => new Set());
  const toggle = useCallback(
    (id: number) =>
      setIds((s) => {
        const next = new Set(s);
        if (next.has(id)) next.delete(id);
        else next.add(id);
        return next;
      }),
    [],
  );
  const selectAll = useCallback((all: number[]) => setIds(new Set(all)), []);
  const start = useCallback(() => setActive(true), []);
  /** a long press on a card: the selection starts with that card ticked */
  const startWith = useCallback((id: number) => {
    setIds(new Set([id]));
    setActive(true);
  }, []);
  const stop = useCallback(() => {
    setIds(new Set());
    setActive(false);
  }, []);
  return { active, ids, toggle, selectAll, start, startWith, stop };
}

/** Sticky action bar shown while selecting: count, bulk edit, mark read/unread, move to trash (admins), cancel.
 *  ``onTrashed`` (0.43): after "Move to trash", with the answer and the ids sent (a page whose last comics went
 *  can leave). */
export function BulkBar({ ids, onDone, onTrashed, shelves, books, hides }: { ids: Set<number>; onDone: () => void; onTrashed?: (res: BulkTrashResult, ids: number[]) => void; shelves?: boolean; books?: boolean; /** an in-place library: "remove" hides the items (files stay) */ hides?: boolean }) {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const user = useUser();
  const [editing, setEditing] = useState(false);
  const [trashing, setTrashing] = useState(false);
  const [shelving, setShelving] = useState(false); // 0.56: books (Books libraries): statuses and own shelves
  const [busy, setBusy] = useState(false);
  const n = ids.size;

  const markRead = async (completed: boolean) => {
    setBusy(true);
    const ok = await run(
      () => api.post("/comics/read", { completed, comic_ids: [...ids] }),
      completed ? t("Marked {n} comics as read", { n }) : t("Marked {n} comics as unread", { n }),
    );
    setBusy(false);
    if (!ok) return;
    qc.invalidateQueries();
    onDone();
  };

  return (
    <>
      <div className="bulk-bar" role="toolbar" aria-label={t("Selected comics")}>
        <span className="strong">{t("{n} selected", { n })}</span>
        {user.is_admin && (
          <button className="btn btn-small" disabled={!n || busy} onClick={() => setEditing(true)}>
            <Pencil size={14} /> {t("Edit…")}
          </button>
        )}
        {shelves && (
          <button className="btn btn-small" disabled={!n || busy} onClick={() => setShelving(true)}>
            <BookMarked size={14} /> {t("Shelves…")}
          </button>
        )}
        <button className="btn btn-small" disabled={!n || busy} onClick={() => markRead(true)}>
          <CircleCheck size={14} /> {t("Mark as read")}
        </button>
        <button className="btn btn-small" disabled={!n || busy} onClick={() => markRead(false)}>
          <Circle size={14} /> {t("Mark as unread")}
        </button>
        <BulkListButtons kind="comic" ids={[...ids]} disabled={busy} onDone={onDone} />
        {user.is_admin && (
          <button className="btn btn-small btn-danger-ghost" disabled={!n || busy} onClick={() => setTrashing(true)}>
            {hides ? <EyeOff size={14} /> : <Trash2 size={14} />} {hides ? t("Hide ({n})", { n }) : t("Move to trash ({n})", { n })}
          </button>
        )}
        <button className="btn btn-small btn-ghost" onClick={onDone} disabled={busy}>
          {t("Cancel")}
        </button>
      </div>
      {shelving && <BulkShelvesDialog ids={[...ids]} onClose={() => setShelving(false)} onDone={onDone} />}
      {editing && <BulkEditDialog ids={[...ids]} onClose={() => setEditing(false)} onSaved={onDone} books={books} />}
      {trashing && (
        <Confirm
          title={hides ? t("Hide {n} items?", { n }) : t("Move {n} comics to the trash?", { n })}
          text={hides
            ? t("This library keeps its files in place: nothing on the disk changes. The items are hidden in the app and can be shown again from the trash page (Restore).")
            : t("The files go to the trash (a book with its other formats and attachments); they can be restored from Trash.")}
          confirmLabel={hides ? "Hide" : "Move to trash"}
          danger={!hides}
          onConfirm={async () => {
            const sent = [...ids];
            const res = await api.post<BulkTrashResult>("/comics/trash", { comic_ids: sent, with_files: true });
            const shown = bulkTrashToast(res, sent.length, t); // 0.45: moved, queued behind another job, skipped
            toast(shown.text, shown.kind);
            await qc.invalidateQueries();
            onTrashed?.(res, sent);
            onDone();
          }}
          onClose={() => setTrashing(false)}
        />
      )}
    </>
  );
}
