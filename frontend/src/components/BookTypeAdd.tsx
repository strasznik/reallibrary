// "+ New type…" as the last option of every
// book-type picker (Dump card and frame, book editor, bulk edit), for admins only. Choosing it opens a small inline
// form; Add calls POST /admin/book-types (the Admin -> Libraries -> Book types endpoint), refreshes ["book-types"] and
// picks the new type in that picker, as if picked by hand. Server errors (already on the list, the 50-type limit, an
// empty name) show inline.
import { useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { useUser } from "../App";
import { api, ApiError } from "../api";
import { addedName, canAdd, existingType, isNewTypeChoice, NEW_BOOK_TYPE } from "../bookTypeAdd";
import type { BookTypesInfo } from "../bookTypes";
import { t } from "../i18n";

export interface BookTypeAdd {
  /** the "+ New type…" option for the select (null for non-admins) */
  option: ReactNode;
  /** the select's onChange value: true when it was "+ New type…" (the form opens, nothing is picked) */
  handled: (value: string) => boolean;
  /** opens the form (the Dump's empty list offers it without a select) */
  open: () => void;
  /** the inline form while it is open, else null */
  form: ReactNode;
  admin: boolean;
}

export function useBookTypeAdd(onAdded: (name: string) => void): BookTypeAdd {
  const user = useUser();
  const admin = !!user?.is_admin;
  const [adding, setAdding] = useState(false);
  const open = () => admin && setAdding(true);
  return {
    admin,
    option: admin ? (
      <option value={NEW_BOOK_TYPE} key={NEW_BOOK_TYPE}>
        {t("+ New type…")}
      </option>
    ) : null,
    handled: (value: string) => {
      if (!isNewTypeChoice(value)) return false;
      open();
      return true;
    },
    open,
    form:
      admin && adding ? (
        <NewBookTypeForm
          onCancel={() => setAdding(false)}
          onAdded={(name) => {
            setAdding(false);
            onAdded(name);
          }}
        />
      ) : null,
  };
}

function NewBookTypeForm({ onAdded, onCancel }: { onAdded: (name: string) => void; onCancel: () => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const known = (qc.getQueryData<BookTypesInfo>(["book-types"])?.types ?? []).map((x) => x.name);
  const add = async () => {
    if (busy || !canAdd(name)) return;
    // 0.77: a name already on the list (any case) is that type: picked, nothing is added
    const same = existingType(known, name);
    if (same) {
      onAdded(same);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const before = known;
      const res = await api.post<BookTypesInfo>("/admin/book-types", { name });
      qc.setQueryData(["book-types"], res);
      qc.invalidateQueries({ queryKey: ["book-types"] });
      const after = res.types.map((x) => x.name);
      onAdded(addedName(before, after) ?? after[after.length - 1]);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t("Save failed"));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="field">
      <div className="row gap-s center-v wrap">
        <input
          value={name}
          autoFocus
          maxLength={64}
          placeholder={t("New type, e.g. Cookbook")}
          aria-label={t("New type")}
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault(); // inside the editor's form: Enter adds the type, it does not save the dialog
              add();
            }
          }}
        />
        <button type="button" className="btn btn-small btn-primary" onClick={add} disabled={busy || !canAdd(name)}>
          {t("Add")}
        </button>
        <button type="button" className="btn btn-small" onClick={onCancel} disabled={busy}>
          {t("Cancel")}
        </button>
      </div>
      {existingType(known, name) && (
        <div className="muted small">{t("Already on the list: Add picks “{name}”", { name: existingType(known, name) ?? "" })}</div>
      )}
      {error && (
        <div className="alert alert-error small" role="alert">
          {error}
        </div>
      )}
    </div>
  );
}
