// Saved views of a library page (api/saved_views.py): the chips at the top of the library page, "Save this view",
// and the list to rename, reorder and delete them (in a dialog there, and on My reading next to the shelves).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Bookmark, BookmarkPlus, Pencil, Settings2, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { api } from "../api";
import { t } from "../i18n";
import { defaultName, moveId, sameView, viewLink } from "../libraryViews";
import { cx } from "../util";
import Modal, { Confirm } from "./Modal";
import { useRun } from "./Toast";

export interface SavedView {
  id: number;
  name: string;
  library_id: number;
  library_name: string;
  library_kind: string;
  position: number;
  params: Record<string, string>;
}

export function useSavedViews(enabled = true) {
  return useQuery({ queryKey: ["saved-views"], queryFn: () => api.get<SavedView[]>("/saved-views"), staleTime: 30_000, enabled });
}

function useRefresh() {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ queryKey: ["saved-views"] });
}

/** The library page: the user's views of this library as chips, "Save this view" and "Edit views". */
/** ``blocked``: the page has a filter a view does not keep (``otherFilters``): no chip matches it and saving waits. */
export function SavedViewsBar({ libraryId, current, blocked }: { libraryId: number; current: Record<string, string>; blocked?: boolean }) {
  const { data } = useSavedViews();
  const [saving, setSaving] = useState(false);
  const [managing, setManaging] = useState(false);
  const mine = (data ?? []).filter((v) => v.library_id === libraryId);
  const active = blocked ? undefined : mine.find((v) => sameView(current, v.params));
  return (
    <div className="saved-views" data-testid="saved-views">
      <Bookmark size={15} className="muted saved-views-icon" aria-hidden />
      {mine.map((v) => (
        <Link
          key={v.id}
          to={viewLink(v.library_id, v.params)}
          replace
          className={cx("chip", "saved-view-chip", v.id === active?.id && "active")}
          aria-current={v.id === active?.id ? "page" : undefined}
          title={v.name}
        >
          {v.name}
        </Link>
      ))}
      {!active && (
        <button
          type="button"
          className="chip"
          disabled={blocked}
          onClick={() => setSaving(true)}
          title={blocked
            ? t("A saved view keeps the layout, the formats, the search, the sort, the reading status and the language: remove the other filters first")
            : t("Keep the layout and the filters of this page under a name")}
        >
          <BookmarkPlus size={13} /> {t("Save this view")}
        </button>
      )}
      {mine.length > 0 && (
        <button type="button" className="icon-btn small" onClick={() => setManaging(true)} aria-label={t("Edit saved views")} title={t("Edit saved views")}>
          <Settings2 size={15} />
        </button>
      )}
      {saving && <SaveViewDialog libraryId={libraryId} params={current} onClose={() => setSaving(false)} />}
      {managing && (
        <Modal title={t("Saved views")} onClose={() => setManaging(false)}>
          <SavedViewsList libraryId={libraryId} />
        </Modal>
      )}
    </div>
  );
}

function SaveViewDialog({ libraryId, params, onClose }: { libraryId: number; params: Record<string, string>; onClose: () => void }) {
  const run = useRun();
  const refresh = useRefresh();
  const [name, setName] = useState(() => defaultName(params, t));
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    const ok = await run(() => api.post("/saved-views", { library_id: libraryId, name: name.trim(), params }), t("View saved"));
    setBusy(false);
    if (!ok) return;
    await refresh();
    onClose();
  };
  return (
    <Modal
      title={t("Save this view")}
      onClose={onClose}
      footer={
        <>
          <button className="btn btn-ghost" onClick={onClose}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" disabled={busy || !name.trim()} onClick={save} data-testid="save-view">
            {t("Save")}
          </button>
        </>
      }
    >
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (name.trim()) void save();
        }}
      >
        <label className="field">
          <span>{t("Name")}</span>
          <input value={name} maxLength={100} onChange={(e) => setName(e.target.value)} autoFocus data-testid="view-name" />
        </label>
      </form>
      <p className="muted small">{t("The view keeps the layout, the formats, the search text, the sort, the reading status and the language. New items that match show up in it by themselves.")}</p>
    </Modal>
  );
}

/** Rename, reorder and delete views (of one library, or all of them with the library named). */
export function SavedViewsList({ libraryId }: { libraryId?: number }) {
  const run = useRun();
  const refresh = useRefresh();
  const { data } = useSavedViews();
  const [renaming, setRenaming] = useState<number | null>(null);
  const [name, setName] = useState("");
  const [deleting, setDeleting] = useState<SavedView | null>(null);
  const all = data ?? [];
  const shown = libraryId === undefined ? all : all.filter((v) => v.library_id === libraryId);
  const scope = new Set(shown.map((v) => v.id));
  const move = async (id: number, step: -1 | 1) => {
    const ids = moveId(all.map((v) => v.id), id, step, scope);
    if (await run(() => api.put("/saved-views/order", { ids }))) await refresh();
  };
  if (!shown.length) return <p className="muted small">{t("No saved views yet. Set up a library page and press “Save this view”.")}</p>;
  return (
    <>
      <ul className="shelf-list saved-view-list">
        {shown.map((v, i) => (
          <li key={v.id}>
            {renaming === v.id ? (
              <form
                className="row gap-s grow"
                onSubmit={async (e) => {
                  e.preventDefault();
                  if (await run(() => api.patch(`/saved-views/${v.id}`, { name }))) {
                    setRenaming(null);
                    await refresh();
                  }
                }}
              >
                <input value={name} maxLength={100} onChange={(e) => setName(e.target.value)} aria-label={t("Name")} autoFocus />
                <button className="btn btn-small" type="submit">
                  {t("Save")}
                </button>
                <button className="btn btn-small btn-ghost" type="button" onClick={() => setRenaming(null)}>
                  {t("Cancel")}
                </button>
              </form>
            ) : (
              <>
                <Link to={viewLink(v.library_id, v.params)} className="grow saved-view-name">
                  {v.name}
                  {libraryId === undefined && <span className="muted small"> · {v.library_name}</span>}
                </Link>
                <button className="icon-btn small" aria-label={t("Move up")} title={t("Move up")} disabled={i === 0} onClick={() => move(v.id, -1)}>
                  <ArrowUp size={14} />
                </button>
                <button className="icon-btn small" aria-label={t("Move down")} title={t("Move down")} disabled={i === shown.length - 1} onClick={() => move(v.id, 1)}>
                  <ArrowDown size={14} />
                </button>
                <button className="icon-btn small" aria-label={t("Rename")} title={t("Rename")} onClick={() => { setRenaming(v.id); setName(v.name); }}>
                  <Pencil size={14} />
                </button>
                <button className="icon-btn small" aria-label={t("Delete")} title={t("Delete")} onClick={() => setDeleting(v)}>
                  <Trash2 size={14} />
                </button>
              </>
            )}
          </li>
        ))}
      </ul>
      {deleting && (
        <Confirm
          title={t("Delete the saved view “{name}”?", { name: deleting.name })}
          text={t("Only the saved view goes; the items stay in the library.")}
          confirmLabel="Delete"
          danger
          onConfirm={async () => {
            await api.del(`/saved-views/${deleting.id}`);
            await refresh();
          }}
          onClose={() => setDeleting(null)}
        />
      )}
    </>
  );
}
