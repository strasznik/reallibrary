// 0.53: Admin -> Libraries -> Book types (#book-types). The user's list: add, rename (renames it on the
// books), delete (books carrying it: move them to another type or clear it), order; and the AI pass that gives
// books without a type one from this list (job book_classify).
import { useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Pencil, Sparkles, Trash2 } from "lucide-react";
import { useState } from "react";
import { api, ApiError } from "../api";
import { moved, useBookTypes, type BookTypesInfo } from "../bookTypes";
import { t } from "../i18n";
import Modal from "./Modal";
import { useRun, useToast } from "./Toast";

export default function BookTypesPanel() {
  const { data } = useBookTypes();
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const [name, setName] = useState("");
  const [editing, setEditing] = useState<{ old: string; value: string } | null>(null);
  const [deleting, setDeleting] = useState<{ name: string; books: number } | null>(null);
  const [moveTo, setMoveTo] = useState("");
  const [again, setAgain] = useState(false);

  const done = (res: BookTypesInfo) => {
    qc.setQueryData(["book-types"], res);
    qc.invalidateQueries({ queryKey: ["comic"] });
    qc.invalidateQueries({ queryKey: ["comics"] });
  };
  const add = async () => {
    if (!name.trim()) return;
    if (await run(async () => done(await api.post<BookTypesInfo>("/admin/book-types", { name })))) setName("");
  };
  const rename = async () => {
    if (!editing) return;
    const ok = await run(async () => {
      const res = await api.post<BookTypesInfo>("/admin/book-types/rename", { old: editing.old, new: editing.value });
      done(res);
      if (res.books_changed) toast(t("Renamed on {n} books", { n: res.books_changed }), "success");
    });
    if (ok) setEditing(null);
  };
  const remove = async (target: string, books: number, how?: { move_to?: string; clear?: boolean }) => {
    try {
      done(await api.post<BookTypesInfo>("/admin/book-types/delete", { name: target, ...how }));
      setDeleting(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) setDeleting({ name: target, books });
      else toast(err instanceof ApiError ? err.message : t("Save failed"), "error");
    }
  };
  const order = (index: number, step: -1 | 1) => {
    const names = (data?.types ?? []).map((x) => x.name);
    const next = moved(names, index, step);
    if (next !== names) run(async () => done(await api.put<BookTypesInfo>("/admin/book-types/order", { names: next })));
  };
  const classify = () =>
    run(async () => {
      await api.post("/admin/book-types/classify", { again });
      qc.invalidateQueries({ queryKey: ["jobs"] });
      qc.invalidateQueries({ queryKey: ["book-types"] });
    }, t("Queued: the AI gives books a type and tags"));

  // the AI checks the type of every book waiting in the Dump again (job dump_book_types); never
  // over a type picked by hand, the card shows the AI's proposal and the accept applies it
  const classifyDump = () =>
    run(async () => {
      await api.post("/admin/book-types/classify-dump");
      qc.invalidateQueries({ queryKey: ["jobs"] });
      qc.invalidateQueries({ queryKey: ["book-types"] });
    }, t("Queued: the AI checks the types of the books in the Dump"));

  const types = data?.types ?? [];
  const cls = data?.classify;
  return (
    <div className="settings">
      <section className="panel" id="book-types">
        <div className="panel-title">{t("Book types")}</div>
        <p className="muted small">
          {t("One type per book, from this list only. The AI picks a type from it for new books and books without one; nothing fits = no type. A type you set on a book is never changed by the AI. Renaming a type renames it on its books.")}
        </p>
        <p className="muted small">{t("The order is the AI's preference: when several types fit a book, it picks the one higher on the list.")}</p>
        <ul className="book-types">
          {types.map((x, i) => (
            <li key={x.name} className="row gap-s center-v">
              {editing?.old === x.name ? (
                <>
                  <input
                    value={editing.value}
                    autoFocus
                    aria-label={t("New name")}
                    onChange={(e) => setEditing({ ...editing, value: e.target.value })}
                    onKeyDown={(e) => e.key === "Enter" && rename()}
                  />
                  <button className="btn btn-small btn-primary" onClick={rename}>
                    {t("Save")}
                  </button>
                  <button className="btn btn-small" onClick={() => setEditing(null)}>
                    {t("Cancel")}
                  </button>
                </>
              ) : (
                <>
                  <span className="grow">
                    <b>{x.name}</b> <span className="muted small">{t("{n} books", { n: x.books })}</span>
                  </span>
                  <button className="btn btn-small" title={t("Move up")} aria-label={t("Move up")} disabled={i === 0} onClick={() => order(i, -1)}>
                    <ArrowUp size={14} />
                  </button>
                  <button className="btn btn-small" title={t("Move down")} aria-label={t("Move down")} disabled={i === types.length - 1} onClick={() => order(i, 1)}>
                    <ArrowDown size={14} />
                  </button>
                  <button className="btn btn-small" title={t("Rename")} aria-label={t("Rename")} onClick={() => setEditing({ old: x.name, value: x.name })}>
                    <Pencil size={14} />
                  </button>
                  <button className="btn btn-small" title={t("Delete")} aria-label={t("Delete")} onClick={() => remove(x.name, x.books)}>
                    <Trash2 size={14} />
                  </button>
                </>
              )}
            </li>
          ))}
        </ul>
        <div className="row gap-s center-v">
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder={t("New type, e.g. Cookbook")} aria-label={t("New type")} onKeyDown={(e) => e.key === "Enter" && add()} />
          <button className="btn" onClick={add} disabled={!name.trim()}>
            {t("Add")}
          </button>
        </div>
        <p className="muted small">
          {t("Books without a type: {n}", { n: data?.untyped ?? 0 })}
          {cls && ` · ${t("waiting for the AI: {n}", { n: cls.waiting })}`}
          {cls?.job && ` · ${cls.job === "running" ? t("the AI is working on them") : t("queued")}`}
        </p>
        <div className="row gap-s wrap center-v">
          <button className="btn" onClick={classify} disabled={!cls?.ai && !!cls}>
            <Sparkles size={16} /> {t("Ask the AI now")}
          </button>
          <button
            className="btn"
            onClick={classifyDump}
            disabled={!types.length || !!data?.dump_classify?.job}
            title={t("Asks the AI again for the type of every book waiting in the Dump. Types you picked by hand stay.")}
          >
            <Sparkles size={16} /> {data?.dump_classify?.job ? t("Checking the Dump books…") : t("Check the types of Dump books")}
          </button>
          <label className="check small">
            <input type="checkbox" checked={again} onChange={(e) => setAgain(e.target.checked)} /> {t("Also books the AI was asked about before and left without a type")}
          </label>
        </div>
        {cls && !cls.ai && <p className="muted small">{t("Switch on “AI fills new comics, manga and books” and an AI provider to let the AI do it in the background.")}</p>}
      </section>
      {deleting && (
        <Modal
          title={t("Delete the type “{name}”", { name: deleting.name })}
          onClose={() => setDeleting(null)}
          footer={
            <>
              <button className="btn" onClick={() => setDeleting(null)}>
                {t("Cancel")}
              </button>
              <button className="btn" onClick={() => remove(deleting.name, deleting.books, { clear: true })}>
                {t("Clear the type")}
              </button>
              <button className="btn btn-primary" disabled={!moveTo} onClick={() => remove(deleting.name, deleting.books, { move_to: moveTo })}>
                {t("Move and delete")}
              </button>
            </>
          }
        >
          <p>{t("{n} books have this type. Move them to another type, or clear their type?", { n: deleting.books })}</p>
          <label className="field">
            <span>{t("Move to")}</span>
            <select value={moveTo} onChange={(e) => setMoveTo(e.target.value)}>
              <option value="">—</option>
              {types
                .filter((x) => x.name !== deleting.name)
                .map((x) => (
                  <option key={x.name} value={x.name}>
                    {x.name}
                  </option>
                ))}
            </select>
          </label>
        </Modal>
      )}
    </div>
  );
}
