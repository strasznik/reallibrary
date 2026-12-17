import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { aliasNote, api, type Format } from "../api";
import { formatLabel, FORMATS, LANGUAGES } from "../util";
import ComboInput, { useSuggestions } from "./ComboInput";
import Modal from "./Modal";
import BulkPreview from "./BulkPreview";
import { useRun, useToast } from "./Toast";
import { t } from "../i18n";
import { useBookTypes } from "../bookTypes";
import { useBookTypeAdd } from "./BookTypeAdd";

const splitTags = (text: string) => text.split(",").map((x) => x.trim()).filter(Boolean);

/**
 * Edits several comics at once. Only the fields the user filled in are sent — the server treats an
 * absent key as "unchanged". Publisher and year can also be cleared explicitly (sent as null).
 */
/** ``books`` (0.77): the selection is books of a Books library: "Edit {n} books", no reading direction. */
export default function BulkEditDialog({ ids, onClose, onSaved, books = false }: { ids: number[]; onClose: () => void; onSaved: () => void; books?: boolean }) {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const [preview, setPreview] = useState<Record<string, unknown> | null>(null);
  const busy = !!preview;
  const publisherOptions = useSuggestions("publisher");
  const seriesOptions = useSuggestions("series");
  const [form, setForm] = useState({
    series_name: "",
    publisher_name: "",
    year: "",
    format: "",
    language: "",
    reading_direction: "",
    add_tags: "",
    remove_tags: "",
    book_type: "",
  });
  const { data: bookTypes } = useBookTypes();
  // "+ New type…" (admins): the new type is picked as if chosen by hand
  const typeAdder = useBookTypeAdd((name) => setForm((f) => ({ ...f, book_type: name })));
  const [clearBookType, setClearBookType] = useState(false);
  const [clearPublisher, setClearPublisher] = useState(false);
  const [seriesId, setSeriesId] = useState<number | null>(null);
  const [clearYear, setClearYear] = useState(false);
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });

  const save = async (e: FormEvent) => {
    e.preventDefault();
    const body: Record<string, unknown> = { comic_ids: ids };
    if (form.series_name.trim()) body.series_name = form.series_name.trim();
    if (seriesId !== null && form.series_name.trim()) body.series_id = seriesId; // the run picked from the list
    if (clearPublisher) body.publisher_name = null;
    else if (form.publisher_name.trim()) body.publisher_name = form.publisher_name.trim();
    if (clearYear) body.year = null;
    else if (form.year.trim()) {
      const year = Number(form.year);
      if (!Number.isInteger(year) || year < 1800 || year > 2200) {
        toast(t("Year must be a number, e.g. 2016"), "error");
        return;
      }
      body.year = year;
    }
    if (form.format) body.format = form.format;
    if (form.language === "unknown") body.language = null;
    else if (form.language) body.language = form.language;
    if (form.reading_direction) body.reading_direction = form.reading_direction;
    const add = splitTags(form.add_tags);
    const remove = splitTags(form.remove_tags);
    if (clearBookType) body.book_type = "";
    else if (form.book_type) body.book_type = form.book_type;
    if (add.length) body.add_tags = add;
    if (remove.length) body.remove_tags = remove;
    if (Object.keys(body).length === 1) {
      toast(t("Fill in at least one field — empty fields stay unchanged."), "error");
      return;
    }
    setPreview(body);
  };
  const apply = async () => {
    const body = preview;
    const ok = await run(async () => {
      const res = await api.post<{ updated: number }>("/comics/bulk", body);
      toast([t("Updated {n} comics", { n: res.updated }), aliasNote(res)].filter(Boolean).join(" "), "success");
    });
    if (!ok) return false;
    qc.invalidateQueries();
    onSaved();
    onClose();
  };

  return (
    <Modal
      title={books ? t("Edit {n} books", { n: ids.length }) : t("Edit {n} comics", { n: ids.length })}
      onClose={onClose}
      wide
      footer={
        <>
          <button className="btn" onClick={onClose} disabled={busy}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" form="bulk-edit" disabled={busy}>
            {t("Preview changes")}
          </button>
        </>
      }
    >
      <form id="bulk-edit" className="form-grid" onSubmit={save}>
        <label className="field span-2">
          <span>{t("Series name")}</span>
          <ComboInput
            value={form.series_name}
            options={seriesOptions}
            onChange={(v) => { setSeriesId(null); setForm((f) => ({ ...f, series_name: v })); }}
            onPick={(_, key) => setSeriesId(key ? Number(key) : null)}
            placeholder={t("unchanged")}
          />
        </label>
        <label className="field">
          <span>{t("Publisher")}</span>
          <ComboInput value={form.publisher_name} options={publisherOptions} onChange={(v) => setForm((f) => ({ ...f, publisher_name: v }))} placeholder={clearPublisher ? t("cleared") : t("unchanged")} disabled={clearPublisher} />
          <label className="check small">
            <input type="checkbox" checked={clearPublisher} onChange={(e) => setClearPublisher(e.target.checked)} /> {t("Clear this field")}
          </label>
        </label>
        <label className="field">
          <span>{t("Year")}</span>
          <input inputMode="numeric" value={form.year} onChange={set("year")} placeholder={clearYear ? t("cleared") : t("unchanged")} disabled={clearYear} />
          <label className="check small">
            <input type="checkbox" checked={clearYear} onChange={(e) => setClearYear(e.target.checked)} /> {t("Clear this field")}
          </label>
        </label>
        <label className="field">
          <span>{t("Format")}</span>
          <select value={form.format} onChange={set("format")}>
            <option value="">{t("unchanged")}</option>
            {/* every library's formats (the selection may mix them; the server refuses one a library does not
                hold); "book" files comics of Comics and Manga in the Books library with their other formats */}
            {FORMATS.filter((f) => f !== "unknown" && f !== "artbook").map((f: Format) => (
              <option key={f} value={f}>
                {formatLabel(f)}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>{t("Language")}</span>
          <select value={form.language} onChange={set("language")}>
            <option value="">{t("unchanged")}</option>
            <option value="unknown">{t("Unknown")}</option>
            {LANGUAGES.map(([code, label]) => (
              <option key={code} value={code}>
                {t(label)}
              </option>
            ))}
          </select>
        </label>
        {!books && (
          <label className="field span-2">
            <span>{t("Reading direction")}</span>
            <select value={form.reading_direction} onChange={set("reading_direction")}>
              <option value="">{t("unchanged")}</option>
              <option value="ltr">{t("Left to right (comics)")}</option>
              <option value="rtl">{t("Right to left (manga)")}</option>
            </select>
          </label>
        )}
        {(!!bookTypes?.types.length || (typeAdder.admin && !!bookTypes)) && (
          <>
            <label className="field span-2">
              <span>{books ? t("Book type") : t("Book type (books only)")}</span>
              <select value={form.book_type} onChange={(e) => typeAdder.handled(e.target.value) || set("book_type")(e)} disabled={clearBookType}>
                <option value="">{clearBookType ? t("cleared") : t("unchanged")}</option>
                {(bookTypes?.types ?? []).map((x) => (
                  <option key={x.name} value={x.name}>
                    {x.name}
                  </option>
                ))}
                {typeAdder.option}
              </select>
              <label className="check small">
                <input type="checkbox" checked={clearBookType} onChange={(e) => setClearBookType(e.target.checked)} /> {t("Clear this field")}
              </label>
            </label>
            {typeAdder.form && <div className="span-2">{typeAdder.form}</div>}
          </>
        )}
        <label className="field span-2">
          <span>{t("Tags to add (comma separated)")}</span>
          <input value={form.add_tags} onChange={set("add_tags")} placeholder={t("unchanged")} />
        </label>
        <label className="field span-2">
          <span>{t("Tags to remove (comma separated)")}</span>
          <input value={form.remove_tags} onChange={set("remove_tags")} placeholder={t("unchanged")} />
        </label>
      </form>
      {preview && <BulkPreview action="edit" ids={ids} changes={preview}
        title={t("Preview changes")} text={t("Only the fields you chose will change.")}
        confirmLabel={books ? t("Apply to {n} books", { n: ids.length }) : t("Apply to {n} comics", { n: ids.length })}
        onClose={() => setPreview(null)} onConfirm={apply} />}
      <p className="muted small">{t("Edited fields are locked against ComicVine and scans, like in the single-comic editor.")}</p>
    </Modal>
  );
}
