// Admin -> Libraries -> Video course categories (#video-categories), next to Book types. The
// admin's list: add, rename (renames it on the courses), delete (courses carrying it: move them to another category or
// clear it), order. One category per course; the AI only proposes a name of this list ("AI description", and since
// the proposals for new Dump courses and the batch below the list: components/VideoCategoryAi.tsx).
import { useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Pencil, Trash2 } from "lucide-react";
import { useState } from "react";
import { api, ApiError, type VideoCategoriesInfo } from "../api";
import { moved } from "../bookTypes";
import { t, tn } from "../i18n";
import Modal from "./Modal";
import { CategoryAiReview } from "./VideoCategoryAi";
import { useRun, useToast } from "./Toast";
import { useVideoCategories } from "./VideoCourseTools";

export default function VideoCategoriesPanel() {
  const { data } = useVideoCategories();
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const [name, setName] = useState("");
  const [editing, setEditing] = useState<{ old: string; value: string } | null>(null);
  const [deleting, setDeleting] = useState<{ name: string; courses: number } | null>(null);
  const [moveTo, setMoveTo] = useState("");

  const done = (res: VideoCategoriesInfo) => {
    qc.setQueryData(["video-categories"], res);
    qc.invalidateQueries({ queryKey: ["video"] });
    qc.invalidateQueries({ queryKey: ["videos"] });
    qc.invalidateQueries({ queryKey: ["dump-videos"] });
  };
  const add = async () => {
    if (!name.trim()) return;
    if (await run(async () => done(await api.post<VideoCategoriesInfo>("/admin/video-categories", { name })))) setName("");
  };
  const rename = async () => {
    if (!editing) return;
    const ok = await run(async () => {
      const res = await api.post<VideoCategoriesInfo>("/admin/video-categories/rename", { old: editing.old, new: editing.value });
      done(res);
      if (res.courses_changed) toast(t("Renamed on {n} courses", { n: res.courses_changed }), "success");
    });
    if (ok) setEditing(null);
  };
  const remove = async (target: string, courses: number, how?: { move_to?: string; clear?: boolean }) => {
    try {
      done(await api.post<VideoCategoriesInfo>("/admin/video-categories/delete", { name: target, ...how }));
      setDeleting(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setMoveTo(""); // 0.90: a fresh choice each time (the target of the last delete, maybe gone now, stayed picked)
        setDeleting({ name: target, courses });
      }
      else toast(err instanceof ApiError ? err.message : t("Save failed"), "error");
    }
  };
  const order = (index: number, step: -1 | 1) => {
    const names = (data?.categories ?? []).map((x) => x.name);
    const next = moved(names, index, step);
    if (next !== names) run(async () => done(await api.put<VideoCategoriesInfo>("/admin/video-categories/order", { names: next })));
  };

  const list = data?.categories ?? [];
  return (
    <div className="settings">
      <section className="panel" id="video-categories" data-testid="video-categories-panel">
        <div className="panel-title">{t("Video course categories")}</div>
        <p className="muted small">
          {t("One category per video course. You pick it in the course's Edit dialog or on its Dump card (“+ New category…” adds one there); “AI description” proposes one of this list, or a new one when none fits (added to the list only when you save), and never changes a category you chose. Renaming a category renames it on its courses.")}
        </p>
        <ul className="book-types">
          {list.map((x, i) => (
            <li key={x.name} className="row gap-s center-v">
              {editing?.old === x.name ? (
                <>
                  <input value={editing.value} autoFocus aria-label={t("New name")}
                         onChange={(e) => setEditing({ ...editing, value: e.target.value })}
                         onKeyDown={(e) => e.key === "Enter" && rename()} />
                  <button className="btn btn-small btn-primary" onClick={rename}>{t("Save")}</button>
                  <button className="btn btn-small" onClick={() => setEditing(null)}>{t("Cancel")}</button>
                </>
              ) : (
                <>
                  <span className="grow">
                    <b>{x.name}</b> <span className="muted small">{tn(x.courses, "{n} course", "{n} courses")}</span>
                  </span>
                  <button className="btn btn-small" title={t("Move up")} aria-label={t("Move up")} disabled={i === 0} onClick={() => order(i, -1)}>
                    <ArrowUp size={14} />
                  </button>
                  <button className="btn btn-small" title={t("Move down")} aria-label={t("Move down")} disabled={i === list.length - 1} onClick={() => order(i, 1)}>
                    <ArrowDown size={14} />
                  </button>
                  <button className="btn btn-small" title={t("Rename")} aria-label={t("Rename")} onClick={() => setEditing({ old: x.name, value: x.name })}>
                    <Pencil size={14} />
                  </button>
                  <button className="btn btn-small" title={t("Delete")} aria-label={t("Delete")} onClick={() => remove(x.name, x.courses)}>
                    <Trash2 size={14} />
                  </button>
                </>
              )}
            </li>
          ))}
        </ul>
        <div className="row gap-s center-v">
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder={t("New category, e.g. Programming")}
                 aria-label={t("New category")} onKeyDown={(e) => e.key === "Enter" && add()} data-testid="video-category-new" />
          <button className="btn" onClick={add} disabled={!name.trim()} data-testid="video-category-add">{t("Add")}</button>
        </div>
        <p className="muted small">{t("Courses without a category: {n}", { n: data?.uncategorized ?? 0 })}</p>
      </section>
      {/* the AI's proposals for courses without a category */}
      {list.length > 0 && <CategoryAiReview />}
      {deleting && (
        <Modal
          title={t("Delete the category “{name}”", { name: deleting.name })}
          onClose={() => setDeleting(null)}
          footer={
            <>
              <button className="btn" onClick={() => setDeleting(null)}>{t("Cancel")}</button>
              <button className="btn" onClick={() => remove(deleting.name, deleting.courses, { clear: true })}>{t("Clear the category")}</button>
              <button className="btn btn-primary" disabled={!moveTo} onClick={() => remove(deleting.name, deleting.courses, { move_to: moveTo })}>
                {t("Move and delete")}
              </button>
            </>
          }
        >
          <p>{t("{n} courses have this category. Move them to another category, or clear their category?", { n: deleting.courses })}</p>
          <label className="field">
            <span>{t("Move to")}</span>
            <select value={moveTo} onChange={(e) => setMoveTo(e.target.value)}>
              <option value="">—</option>
              {list.filter((x) => x.name !== deleting.name).map((x) => <option key={x.name} value={x.name}>{x.name}</option>)}
            </select>
          </label>
        </Modal>
      )}
    </div>
  );
}
