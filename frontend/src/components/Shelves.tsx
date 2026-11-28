// 0.56 (shelves): the shelf picker on a book page and the "Shelves…" dialog of the selection bar.
// Statuses and own shelves are per user (services/shelves.py); "Read" is the same as "Mark as read".
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Plus } from "lucide-react";
import { useState } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { SHELF_STATUSES, STATUS_LABELS, statusClick, type BookShelves, type ShelfCounts, type ShelfStatus } from "../reading";
import { cx } from "../util";
import Modal from "./Modal";
import { useRun } from "./Toast";

/** Queries a shelf change can change (the lists' filter, Home, the book's own state, the stats). */
const SHELF_QUERIES = ["shelves", "book-shelves", "comics", "series", "comic", "home", "reading-stats", "lists", "list-marks"];

export function useShelfRefresh() {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ predicate: (q) => SHELF_QUERIES.includes(String(q.queryKey[0])) });
}

export function useShelves(enabled = true) {
  return useQuery({ queryKey: ["shelves"], queryFn: () => api.get<ShelfCounts>("/shelves"), staleTime: 30_000, enabled });
}

/** A new own shelf's name: an inline field with an Add button. */
function NewShelf({ onMade }: { onMade?: (id: number) => void }) {
  const run = useRun();
  const refresh = useShelfRefresh();
  const [name, setName] = useState("");
  const add = async () => {
    const text = name.trim();
    if (!text) return;
    let id = 0;
    const ok = await run(async () => {
      id = (await api.post<{ id: number }>("/shelves", { name: text })).id;
    });
    if (!ok) return;
    setName("");
    await refresh();
    onMade?.(id);
  };
  return (
    <form
      className="row gap-s shelf-new"
      onSubmit={(e) => {
        e.preventDefault();
        void add();
      }}
    >
      <input value={name} maxLength={100} onChange={(e) => setName(e.target.value)} placeholder={t("New shelf…")} aria-label={t("New shelf…")} />
      <button className="btn btn-small" type="submit" disabled={!name.trim()}>
        <Plus size={14} /> {t("Add")}
      </button>
    </form>
  );
}

/** The book page: four status buttons and the user's own shelves as chips. */
export function ShelfPicker({ comicId }: { comicId: number }) {
  const run = useRun();
  const refresh = useShelfRefresh();
  const { data: mine } = useQuery({
    queryKey: ["book-shelves", comicId],
    queryFn: () => api.get<BookShelves>(`/comics/${comicId}/shelves`),
  });
  const { data: shelves } = useShelves();
  const [adding, setAdding] = useState(false);
  const put = async (body: Record<string, unknown>) => {
    if (await run(() => api.put(`/comics/${comicId}/shelves`, body))) await refresh();
  };
  const own = shelves?.shelves ?? [];
  return (
    <section className="shelf-picker" aria-label={t("Shelves")}>
      <div className="segmented small wrap" role="group" aria-label={t("Reading status")}>
        {SHELF_STATUSES.map((s: ShelfStatus) => {
          const active = mine?.status === s;
          const body = statusClick(mine, s);
          return (
            <button
              key={s}
              type="button"
              className={cx(active && "active")}
              aria-pressed={active}
              disabled={!mine}
              title={
                active && !mine?.picked
                  ? t("Set by your reading progress")
                  : active
                    ? t("Click again to take the book off this shelf")
                    : undefined
              }
              onClick={() => body && put(body)}
            >
              {active && <Check size={13} />} {t(STATUS_LABELS[s])}
            </button>
          );
        })}
      </div>
      <div className="row gap-s wrap shelf-own">
        {own.map((sh) => {
          const on = !!mine?.shelf_ids.includes(sh.id);
          return (
            <button
              key={sh.id}
              type="button"
              className={cx("chip", on && "active")}
              aria-pressed={on}
              onClick={() => put(on ? { remove: [sh.id] } : { add: [sh.id] })}
            >
              {on && <Check size={12} />} {sh.name}
            </button>
          );
        })}
        {adding ? (
          <NewShelf onMade={(id) => put({ add: [id] }).then(() => setAdding(false))} />
        ) : (
          <button type="button" className="chip" onClick={() => setAdding(true)}>
            <Plus size={12} /> {t("New shelf…")}
          </button>
        )}
      </div>
    </section>
  );
}

/** The selection bar's "Shelves…": a status and/or own shelves for every selected book at once. */
export function BulkShelvesDialog({ ids, onClose, onDone }: { ids: number[]; onClose: () => void; onDone: () => void }) {
  const run = useRun();
  const refresh = useShelfRefresh();
  const { data: shelves } = useShelves();
  const [status, setStatus] = useState<string | null>(null); // null: unchanged
  const [add, setAdd] = useState<Set<number>>(new Set());
  const [remove, setRemove] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const flip = (set: Set<number>, id: number) => {
    const next = new Set(set);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    return next;
  };
  const save = async () => {
    setBusy(true);
    const ok = await run(
      () => api.post("/shelves/apply", { comic_ids: ids, status, add: [...add], remove: [...remove] }),
      t("Shelves changed for {n} books", { n: ids.length }),
    );
    setBusy(false);
    if (!ok) return;
    await refresh();
    onDone();
  };
  const nothing = status === null && !add.size && !remove.size;
  return (
    <Modal
      title={t("Shelves for {n} books", { n: ids.length })}
      onClose={onClose}
      footer={
        <>
          <button className="btn btn-ghost" onClick={onClose}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" disabled={busy || nothing} onClick={save}>
            {t("Save")}
          </button>
        </>
      }
    >
      <label className="field">
        <span>{t("Reading status")}</span>
        <select value={status ?? "__keep"} onChange={(e) => setStatus(e.target.value === "__keep" ? null : e.target.value)}>
          <option value="__keep">{t("Leave as it is")}</option>
          {SHELF_STATUSES.map((s) => (
            <option key={s} value={s}>
              {t(STATUS_LABELS[s])}
            </option>
          ))}
          <option value="">{t("No status picked (progress still counts)")}</option>
        </select>
      </label>
      <div className="strong small mb shelf-bulk-title">{t("Your shelves")}</div>
      {!shelves?.shelves.length && <p className="muted small">{t("You have no shelves of your own yet.")}</p>}
      <ul className="shelf-bulk-list">
        {(shelves?.shelves ?? []).map((sh) => (
          <li key={sh.id} className="row gap-s">
            <span className="grow">{sh.name}</span>
            <button type="button" className={cx("chip", add.has(sh.id) && "active")} aria-pressed={add.has(sh.id)}
              onClick={() => { setAdd(flip(add, sh.id)); setRemove((r) => { const n = new Set(r); n.delete(sh.id); return n; }); }}>
              {t("Put on")}
            </button>
            <button type="button" className={cx("chip", remove.has(sh.id) && "active")} aria-pressed={remove.has(sh.id)}
              onClick={() => { setRemove(flip(remove, sh.id)); setAdd((a) => { const n = new Set(a); n.delete(sh.id); return n; }); }}>
              {t("Take off")}
            </button>
          </li>
        ))}
      </ul>
      <NewShelf onMade={(id) => setAdd((a) => new Set(a).add(id))} />
    </Modal>
  );
}
