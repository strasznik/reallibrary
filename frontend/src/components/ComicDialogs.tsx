import { useQuery } from "@tanstack/react-query";
import { useBookTypes } from "../bookTypes";
import { useBookTypeAdd } from "./BookTypeAdd";
import { ChevronLeft, ChevronRight, Download, Search, Sparkles } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { aliasNote, api, ApiError, type ComicDetail, type CvIssue, type CvVolume, type Format, type Library } from "../api";
import { pageUrl, thumbUrl } from "../fileAddress";
import { createLatest } from "../latest";
import { wholeNumber } from "../numberField";
import { CREATOR_LABELS, cx, formatLabel, formatsFor, isbn13, issnNorm, LANGUAGES, numberText, VOLUME_FORMATS } from "../util";
import CoverZoom from "./CoverZoom";
import ComboInput, { useSuggestions } from "./ComboInput";
import Modal, { Confirm } from "./Modal";
import { ProgressBar } from "./Progress";
import { useToast } from "./Toast";
import { getLang, t, tn } from "../i18n";
import { useAiProvider } from "./AiProviderChooser";
import { BOOK_ROLE_LABELS, isBookItem, isReflowable, shownRoles as rolesShown } from "../bookLabels";

// --- Edit metadata ----------------------------------------------------------------

type CvFields = {
  issue_id: number | null;
  volume_id: number | null;
  url: string | null;
  series_name: string | null;
  number: string | null;
  title: string | null;
  year: number | null;
  month: number | null;
  publisher_name: string | null;
  summary: string | null;
  description: string | null;
};
type NumberField = "volume" | "year" | "month";
const NUMBER_FIELDS: NumberField[] = ["volume", "year", "month"];
const NUMBER_RANGE: Record<NumberField, [number, number]> = { volume: [0, 9999], year: [1, 9999], month: [1, 12] };

type CvFieldKey = "series_name" | "number" | "title" | "year" | "month" | "publisher_name" | "summary";

export function EditComicDialog({ comic, onClose, onSaved }: { comic: ComicDetail; onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const [cv, setCv] = useState<CvFields | null>(null);
  const [cvBusy, setCvBusy] = useState(false);
  const [picking, setPicking] = useState(false);
  const linked = Boolean(comic.cv_issue_id || comic.cv_volume_id);
  const loadCv = async (params = "") => {
    setCvBusy(true);
    try {
      setCv(await api.get<CvFields>(`/comics/${comic.id}/comicvine-fields${params}`));
    } catch (err) {
      toast(err instanceof ApiError ? err.message : t("ComicVine error"), "error");
    } finally {
      setCvBusy(false);
    }
  };
  const [initial] = useState(() => ({
    series_name: comic.series_name ?? "",
    number: numberText(comic),
    volume: comic.volume?.toString() ?? "",
    year: comic.year?.toString() ?? "",
    month: comic.month?.toString() ?? "",
    title: comic.title ?? "",
    publisher_name: comic.publisher ?? "",
    format: comic.format,
    reading_direction: comic.reading_direction,
    language: comic.language ?? "",
    isbn: comic.isbn ?? "",
    issn: comic.issn ?? "", // 0.90: a magazine issue's ISSN (shown for magazines only)
    book_type: comic.book_type ?? "",
    summary: comic.summary ?? "",
    tags: (comic.tags.tag ?? []).join(", "),
    genres: (comic.tags.genre ?? []).join(", "), // 1.3: a book's themes and the genres of ComicVine and ComicInfo.xml
    collected: comic.collected.issues.map((i) => i.label).join("\n"),
    library_id: String(comic.library_id),
    edition: comic.edition ?? "", // 0.77: a book's edition ("II", "Edycja polska")
  }));
  const [form, setForm] = useState(initial);
  const bookTypesQuery = useBookTypes(comic.library_kind === "book");
  // "+ New type…" (admins): the new type is picked as if chosen by hand (saved with the dialog)
  const typeAdder = useBookTypeAdd((name) => setForm((f) => ({ ...f, book_type: name })));
  const publisherOptions = useSuggestions("publisher");
  const seriesOptions = useSuggestions("series", Number(form.library_id) || comic.library_id);
  // the run picked from the list (same-name runs are different series): sent as the series id
  const [seriesId, setSeriesId] = useState<number | null>(null);
  const [initialCreators] = useState<Record<string, string>>(() =>
    Object.fromEntries(Object.entries(comic.creators).map(([role, names]) => [role, names.join(", ")])),
  );
  const [creators, setCreators] = useState(initialCreators);
  // 0.77: a book is no comic: "Volume", "Title", "Author", "Edition", no "(comics)" reading direction for an
  // e-book whose text flows; a magazine issue keeps "Number" and never asks ComicVine
  const isEbook = isBookItem(comic.library_kind, comic.format);
  const isMagazine = comic.library_kind === "magazine";
  const roleLabels = isEbook ? BOOK_ROLE_LABELS : CREATOR_LABELS;
  const shownRoles = rolesShown(Object.keys(creators), roleLabels, { book: isEbook, manga: comic.reading_direction === "rtl" });
  const { data: libraries } = useQuery({ queryKey: ["libraries"], queryFn: () => api.get<Library[]>("/libraries") });
  // a CBZ cannot go into Books, nor an EPUB into Comics: the server refuses those moves
  const targets = (libraries ?? []).filter((l) => !l.is_dump && (comic.move_targets?.includes(l.id) ?? true));
  const [busy, setBusy] = useState(false);
  const [bookConfirm, setBookConfirm] = useState<{ message: string; retry: () => Promise<void> } | null>(null);
  // only what was changed is sent: the server locks every field it receives against scans and ComicVine
  const changed = (k: keyof typeof form) => form[k] !== initial[k];
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });
  const numberIn = (k: NumberField) => wholeNumber(form[k], ...NUMBER_RANGE[k]);
  const numberBad = (k: NumberField) => changed(k) && numberIn(k) === undefined;
  const numberHint = (k: NumberField) =>
    numberBad(k) && (
      <span className="warn-text small">{t("A whole number from {min} to {max}, or empty", { min: NUMBER_RANGE[k][0], max: NUMBER_RANGE[k][1] })}</span>
    );
  /** "ComicVine" next to a field label: copies that one value into the form (nothing is saved yet). */
  const fromCv = (k: CvFieldKey, value?: string | number | null) => {
    const v = value !== undefined ? value : cv?.[k];
    if (!cv || v == null || v === "") return null;
    const text = String(v);
    return (
      <button
        type="button"
        className="cv-take"
        title={t("Use the ComicVine value: {v}", { v: text.length > 120 ? text.slice(0, 120) + "…" : text })}
        onClick={(e) => {
          e.preventDefault();
          setForm((f) => ({ ...f, [k]: text }));
        }}
      >
        <Download size={12} /> ComicVine
      </button>
    );
  };

  /** AI values per form field ("creator:writer" for the creators), loaded by "Get values from AI". */
  const [ai, setAi] = useState<Record<string, string> | null>(null);
  const [aiBusy, setAiBusy] = useState(false);
  const pickAi = useAiProvider();
  const loadAi = async () => {
    const provider = await pickAi();
    if (!provider) return;
    setAiBusy(true);
    try {
      const r = await api.post<{ suggestion: Record<string, unknown> }>(
        `/comics/${comic.id}/ai-suggest?lang=${getLang()}&provider=${encodeURIComponent(provider)}`,
      );
      const s = r.suggestion;
      const text = (v: unknown, sep = ", ") => (Array.isArray(v) ? v.join(sep) : v == null ? "" : String(v));
      const values: Record<string, string> = {
        series_name: text(s.series),
        number: text(s.number),
        title: text(s.title),
        year: text(s.year),
        month: text(s.month),
        publisher_name: text(s.publisher),
        summary: text(s.summary),
        volume: text(s.volume),
        // only a format this comic's library holds (the server filters too; never a story arc from the AI)
        format: formatsFor(comic.is_dump ? null : comic.library_kind).includes(s.format as Format) && s.format !== "story_arc"
          ? text(s.format)
          : "",
        language: text(s.language),
        isbn: text(s.isbn), // only one of the file's own ISBNs (the server drops any other)
        book_type: text(s.book_type), // 0.53: only a name of the admin's list (the server checks)
        collected: text(s.collected, "\n"),
        "creator:writer": text(s.writer),
        "creator:artist": text(s.artist),
      };
      setAi(Object.fromEntries(Object.entries(values).filter(([, v]) => v.trim())));
    } catch (err) {
      toast(err instanceof ApiError ? err.message : t("AI error"), "error");
    } finally {
      setAiBusy(false);
    }
  };
  /** "AI" next to a field label: copies the AI's value into the form (nothing is saved yet). */
  /** A book's name only guessed from the file name: a later source may still replace it. */
  const guessed = (field: "title" | "creators") =>
    comic.unsure_fields?.includes(field) && (
      <span className="muted small" title={t("The file name does not say which part is the title and which the author. A catalogue or the AI may correct this; what you type here stays.")}>
        {t("(a guess)")}
      </span>
    );

  const fromAi = (k: string) => {
    const v = ai?.[k];
    if (!v) return null;
    return (
      <button
        type="button"
        className="cv-take"
        title={t("Use the AI value: {v}", { v: v.length > 120 ? v.slice(0, 120) + "…" : v })}
        onClick={(e) => {
          e.preventDefault();
          if (k.startsWith("creator:")) setCreators((c) => ({ ...c, [k.slice(8)]: v }));
          else setForm((f) => ({ ...f, [k]: v }));
        }}
      >
        <Sparkles size={12} /> AI
      </button>
    );
  };

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    const list = (v: string, sep: string) => v.split(sep).map((x) => x.trim()).filter(Boolean);
    const body: Record<string, unknown> = {};
    for (const k of ["series_name", "number", "title", "publisher_name", "format", "reading_direction", "summary", "edition"] as const) {
      if (changed(k)) body[k] = form[k];
    }
    if (seriesId !== null && seriesId !== comic.series_id) body.series_id = seriesId;
    for (const k of NUMBER_FIELDS) if (changed(k)) body[k] = numberIn(k);
    if (changed("tags")) body.tags = list(form.tags, ",");
    if (changed("genres")) body.genres = list(form.genres, ",");
    if (changed("language")) body.language = form.language || null;
    if (changed("isbn")) {
      body.isbn = form.isbn.trim() || null;
      // the AI's pick among the file's ISBNs keeps that origin; anything typed is the user's
      if (ai?.isbn && isbn13(form.isbn) === isbn13(ai.isbn)) body.isbn_source = "ai";
    }
    if (changed("issn")) body.issn = form.issn.trim() || null; // 0.90: empty clears it (kept against the file's reading)
    if (changed("collected")) body.collected = list(form.collected, "\n");
    if (changed("book_type")) body.book_type = form.book_type || null;
    if (changed("library_id")) body.library_id = Number(form.library_id);
    if (Object.keys(creators).some((r) => (creators[r] ?? "") !== (initialCreators[r] ?? ""))) {
      body.creators = Object.fromEntries(Object.entries(creators).map(([r, v]) => [r, list(v, ",")]));
    }
    if (!Object.keys(body).length) {
      onClose();
      return;
    }
    const send = async (sent: Record<string, unknown>) => {
      const res = await api.patch(`/comics/${comic.id}`, sent);
      toast([t("Saved. Edited fields will not be overwritten by scans or ComicVine."), aliasNote(res)].filter(Boolean).join(" "), "success");
      onSaved();
      onClose();
    };
    try {
      await send(body);
    } catch (err) {
      // 428: a book going to a library other than Books; it goes there only when the user confirms (0.28)
      if (err instanceof ApiError && err.status === 428) setBookConfirm({ message: err.message, retry: () => send({ ...body, confirm_not_book: true }) });
      else toast(err instanceof ApiError ? err.message : t("Save failed"), "error");
    } finally {
      setBusy(false);
    }
  };
  const bookTypes = bookTypesQuery.data?.types ?? [];
  const targetKind = comic.is_dump ? null : (targets.find((l) => String(l.id) === form.library_id)?.kind ?? comic.library_kind);
  const formatOptions = formatsFor(targetKind, comic.format);

  const numbersBad = NUMBER_FIELDS.some(numberBad);
  const isbnBad = !!form.isbn.trim() && isbn13(form.isbn) === null;
  const issnBad = isMagazine && !!form.issn.trim() && issnNorm(form.issn) === null;
  const collected = form.format === "tpb" || form.format === "omnibus" || form.format === "story_arc"; // manga volumes collect chapters: no issue list
  return (
    <Modal
      title={t("Edit metadata")}
      onClose={onClose}
      wide
      footer={
        <>
          <button className="btn" onClick={onClose}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" form="edit-comic" disabled={busy || numbersBad || isbnBad || issnBad}>
            {t("Save")}
          </button>
        </>
      }
    >
      <form id="edit-comic" className="form-grid" onSubmit={save}>
        <label className="field span-2">
          <span className="field-label">
            {t("Series name")} {fromCv("series_name")} {fromAi("series_name")}
          </span>
          <ComboInput
            value={form.series_name}
            options={seriesOptions}
            onChange={(v) => { setSeriesId(null); setForm((f) => ({ ...f, series_name: v })); }}
            onPick={(_, key) => setSeriesId(key ? Number(key) : null)}
            required
          />
        </label>
        <label className="field">
          <span className="field-label">
            {isEbook ? t("Volume") : isMagazine ? t("Issue number") : VOLUME_FORMATS.includes(form.format as Format) ? t("Volume number") : t("Issue number / volume")}{" "}
            {fromCv("number")} {fromAi("number")}
          </span>
          {/* which volume of the series this is ("12" for Epic Collection v12): sets the order and "Vol. 12" */}
          <input value={form.number} onChange={set("number")} placeholder={t("e.g. 12")} />
        </label>
        <label className="field">
          <span className="field-label">
            {t("Format")} {fromAi("format")}
          </span>
          <select value={form.format} onChange={set("format")}>
            {formatOptions.map((f: Format) => (
              <option key={f} value={f}>
                {formatLabel(f)}
              </option>
            ))}
          </select>
        </label>
        <label className="field span-2">
          <span className="field-label">
            {isEbook ? t("Title") : t("Issue title")} {guessed("title")} {fromCv("title")} {fromAi("title")}
          </span>
          <input value={form.title} onChange={set("title")} />
        </label>
        {isEbook && (
          <label className="field">
            <span className="field-label">{t("Edition")}</span>
            <input value={form.edition} onChange={set("edition")} placeholder={t("e.g. II")} maxLength={64} />
          </label>
        )}
        <label className="field">
          <span className="field-label">
            {t("Year")} {fromCv("year")} {fromAi("year")}
          </span>
          <input inputMode="numeric" value={form.year} onChange={set("year")} aria-invalid={numberBad("year") || undefined} />
          {numberHint("year")}
        </label>
        <label className="field">
          <span className="field-label">
            {t("Month")} {fromCv("month")} {fromAi("month")}
          </span>
          <input inputMode="numeric" value={form.month} onChange={set("month")} aria-invalid={numberBad("month") || undefined} />
          {numberHint("month")}
        </label>
        <label className="field">
          <span className="field-label">
            {t("Publisher")} {fromCv("publisher_name")} {fromAi("publisher_name")}
          </span>
          <ComboInput value={form.publisher_name} options={publisherOptions} onChange={(v) => setForm((f) => ({ ...f, publisher_name: v }))} />
        </label>
        <label className="field">
          <span className="field-label" title={t("ComicInfo <Volume>: the run of the series (its start year or edition), not this book's volume number")}>
            {t("Series run (start year)")} {fromAi("volume")}
          </span>
          <input inputMode="numeric" value={form.volume} onChange={set("volume")} placeholder={t("e.g. 2 or 2018")}
                 aria-invalid={numberBad("volume") || undefined} />
          {numberHint("volume")}
        </label>
        <label className="field span-2">
          <span className="field-label">
            {t("Language")} {fromAi("language")}
          </span>
          <select value={form.language} onChange={set("language")}>
            <option value="">{t("Unknown")}</option>
            {LANGUAGES.map(([code, label]) => (
              <option key={code} value={code}>
                {t(label)}
              </option>
            ))}
          </select>
        </label>
        {isEbook && !comic.is_dump && (bookTypes.length > 0 || (typeAdder.admin && bookTypesQuery.isSuccess)) && (
          <>
            <label className="field span-2">
              <span className="field-label">
                {t("Book type")} {fromAi("book_type")}
              </span>
              <select value={form.book_type} onChange={(e) => typeAdder.handled(e.target.value) || set("book_type")(e)}>
                <option value="">{t("none")}</option>
                {bookTypes.map((x) => (
                  <option key={x.name} value={x.name}>
                    {x.name}
                  </option>
                ))}
                {form.book_type && !bookTypes.some((x) => x.name === form.book_type) && <option value={form.book_type}>{form.book_type}</option>}
                {typeAdder.option}
              </select>
            </label>
            {typeAdder.form && <div className="span-2">{typeAdder.form}</div>}
          </>
        )}
        <label className="field span-2">
          <span className="field-label">
            ISBN {fromAi("isbn")}
          </span>
          <input
            value={form.isbn}
            onChange={set("isbn")}
            inputMode="text"
            autoComplete="off"
            placeholder={t("ISBN-10 or ISBN-13, hyphens allowed")}
            aria-invalid={isbnBad || undefined}
          />
          {isbnBad ? (
            <span className="warn-text small">{t("Not a valid ISBN: the check digit does not match")}</span>
          ) : (
            changed("isbn") && form.isbn.trim() && <span className="muted small">{t("Saved as {isbn}", { isbn: isbn13(form.isbn) ?? "" })}</span>
          )}
        </label>
        {isMagazine && (
          <label className="field span-2">
            <span className="field-label">ISSN</span>
            <input
              value={form.issn}
              onChange={set("issn")}
              inputMode="text"
              autoComplete="off"
              placeholder={t("8 characters, e.g. 1234-5679")}
              aria-invalid={issnBad || undefined}
            />
            {issnBad ? (
              <span className="warn-text small">{t("Not a valid ISSN: the check digit does not match")}</span>
            ) : (
              changed("issn") && (form.issn.trim()
                ? <span className="muted small">{t("Saved as {issn}", { issn: issnNorm(form.issn) ?? "" })}</span>
                : <span className="muted small">{t("Cleared: the file's ISSN is not read again")}</span>)
            )}
          </label>
        )}
        {!((isEbook || isMagazine) && isReflowable(comic.file_ext)) && (
          <label className="field span-2">
            <span>{t("Reading direction")}</span>
            <select value={form.reading_direction} onChange={set("reading_direction")}>
              <option value="ltr">{isEbook || isMagazine ? t("Left to right") : t("Left to right (comics)")}</option>
              <option value="rtl">{t("Right to left (manga)")}</option>
            </select>
          </label>
        )}
        {!comic.is_dump && targets.length > 1 && (
          <label className="field span-2">
            <span>{t("Library")}</span>
            <select
              value={form.library_id}
              onChange={(e) => {
                const target = targets.find((l) => String(l.id) === e.target.value);
                // into Books or Artbooks: a book at once (the server does the same; an attachment stays one)
                const toBook = (target?.kind === "book" || target?.kind === "artbook") && form.format !== "book" && form.format !== "attachment";
                setForm({ ...form, library_id: e.target.value, ...(toBook ? { format: "book" } : {}) });
              }}
            >
              {targets.map((l) => (
                <option key={l.id} value={String(l.id)}>
                  {l.name}
                </option>
              ))}
            </select>
            {changed("library_id") && <span className="muted small">{t("The file moves into that library's folder.")}</span>}
          </label>
        )}
        {shownRoles.map((role) => (
          <label key={role} className="field span-2">
            <span className="field-label">
              {t(roleLabels[role] ?? CREATOR_LABELS[role] ?? role)} {role === "author" && guessed("creators")} {fromAi(`creator:${role}`)}
            </span>
            <input
              value={creators[role] ?? ""}
              onChange={(e) => setCreators({ ...creators, [role]: e.target.value })}
              placeholder={t("Names, comma separated")}
            />
          </label>
        ))}
        {shownRoles.length < Object.keys(roleLabels).length && (
          <label className="field span-2">
            <span>{t("Add a creator role")}</span>
            <select value="" onChange={(e) => e.target.value && setCreators({ ...creators, [e.target.value]: "" })}>
              <option value="">…</option>
              {Object.keys(roleLabels)
                .filter((r) => !shownRoles.includes(r))
                .map((r) => (
                  <option key={r} value={r}>
                    {t(roleLabels[r])}
                  </option>
                ))}
            </select>
          </label>
        )}
        <div className="field span-4 cv-fetch">
          {/* books never go to ComicVine (0.28): their metadata comes from the file */}
          {isEbook || isMagazine ? null : cv ? (
            <span className="muted small">
              {t("ComicVine values are loaded: use the ComicVine buttons next to the fields you want. Nothing changes until you save.")}{" "}
              {cv.url && (
                <a href={cv.url} target="_blank" rel="noreferrer">
                  {t("Open on ComicVine")}
                </a>
              )}
            </span>
          ) : (
            <div className="row gap-s wrap">
              {linked ? (
                <button type="button" className="btn btn-small" disabled={cvBusy} onClick={() => loadCv()}>
                  <Download size={14} /> {t("Get values from ComicVine")}
                </button>
              ) : (
                <button type="button" className="btn btn-small" disabled={cvBusy} onClick={() => setPicking(true)}>
                  <Search size={14} /> {t("Find on ComicVine (pick fields)")}
                </button>
              )}
              <span className="muted small">{t("Fetch single fields, e.g. only the description, without applying the whole match.")}</span>
            </div>
          )}
          <div className="row gap-s wrap center-v">
            <button type="button" className="btn btn-small" disabled={aiBusy} onClick={loadAi}>
              <Sparkles size={14} /> {aiBusy ? t("Asking the AI…") : ai ? t("Ask the AI again") : t("Get values from AI")}
            </button>
            {ai && <span className="muted small">{t("AI values are loaded: use the AI buttons next to the fields. Check them; nothing changes until you save.")}</span>}
          </div>
        </div>
        <label className="field span-4">
          <span className="field-label">
            {t("Description")} {fromCv("summary")} {fromAi("summary")}
            {cv?.description && cv.description !== cv.summary && (
              <button
                type="button"
                className="cv-take"
                title={t("Use the full ComicVine description")}
                onClick={(e) => {
                  e.preventDefault();
                  setForm((f) => ({ ...f, summary: cv.description ?? "" }));
                }}
              >
                <Download size={12} /> {t("full text")}
              </button>
            )}
          </span>
          <textarea rows={4} value={form.summary} onChange={set("summary")} />
        </label>
        <label className="field span-4">
          <span>{t("Your tags (comma separated)")}</span>
          <input value={form.tags} onChange={set("tags")} placeholder={t("e.g. favourites, buy in print")} />
        </label>
        <label className="field span-4">
          <span>{t("Genres (comma separated)")}</span>
          <input value={form.genres} onChange={set("genres")} placeholder={t("e.g. Horror, Fantasy")} />
        </label>
        {collected && (
          <label className="field span-4">
            <span className="field-label">
              {t("Issues collected in this edition (one per line)")} {fromAi("collected")}
            </span>
            <textarea rows={3} value={form.collected} onChange={set("collected")} placeholder={"Saga #1–6\nSaga #7–12"} />
          </label>
        )}
      </form>
      {bookConfirm && (
        <Confirm
          title={t("This is a book")}
          text={bookConfirm.message}
          confirmLabel="Move it anyway"
          onConfirm={bookConfirm.retry}
          onClose={() => setBookConfirm(null)}
        />
      )}
      {picking && (
        <CvMatchDialog
          comic={comic}
          onClose={() => setPicking(false)}
          onSaved={() => undefined}
          onPick={(pick) => {
            setPicking(false);
            loadCv(pick.issue_id ? `?issue_id=${pick.issue_id}` : `?volume_id=${pick.volume_id}`);
          }}
        />
      )}
    </Modal>
  );
}

// --- Cover picker -------------------------------------------------------------------

export function CoverPicker({ comic, onClose, onSaved }: { comic: ComicDetail; onClose: () => void; onSaved: () => void }) {
  // a comic or a PDF offers its pages; an EPUB has no page images, so it offers the pictures it holds
  // (GET /comics/{id}/cover-choices: mode "pages" | "images" | "none")
  const choices = useQuery({
    queryKey: ["cover-choices", comic.id],
    queryFn: () => api.get<{ mode: "pages" | "images" | "none"; count: number; current: number }>(`/comics/${comic.id}/cover-choices`),
  });
  if (!choices.data) {
    return (
      <Modal title={t("Choose cover")} onClose={onClose} wide>
        <div className="muted center">{choices.isError ? t("Error") : t("Loading…")}</div>
      </Modal>
    );
  }
  if (choices.data.mode === "none") {
    return (
      <Modal title={t("Choose cover")} onClose={onClose}>
        <p className="muted">{t("This e-book has no pictures to choose a cover from.")}</p>
      </Modal>
    );
  }
  return (
    <CoverPickerList
      comic={comic}
      images={choices.data.mode === "images"}
      count={choices.data.count}
      current={choices.data.current}
      onClose={onClose}
      onSaved={onSaved}
    />
  );
}

function CoverPickerList({ comic, images, count, current, onClose, onSaved }: {
  comic: ComicDetail; images: boolean; count: number; current: number; onClose: () => void; onSaved: () => void;
}) {
  const toast = useToast();
  const [page, setPage] = useState(current);
  const [limit, setLimit] = useState(Math.min(count, 24));
  const [busy, setBusy] = useState(false);
  const src = (i: number, w: number) =>
    images ? `/api/comics/${comic.id}/cover-images/${i}?w=${w}&v=${comic.file_version}` : thumbUrl(comic, i, w);
  const label = (i: number) => (images ? t("Picture {n}", { n: i + 1 }) : t("Page {n}", { n: i + 1 }));

  const save = async () => {
    setBusy(true);
    try {
      await api.put(`/comics/${comic.id}/cover`, { page });
      toast(t("Cover changed"), "success");
      onSaved();
      onClose();
    } catch (err) {
      toast(err instanceof ApiError ? err.message : t("Error"), "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title={t("Choose cover")}
      onClose={onClose}
      wide
      footer={
        <>
          <button className="btn" onClick={onClose}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" onClick={save} disabled={busy || page === current}>
            {images ? t("Use picture {n} as cover", { n: page + 1 }) : t("Use page {n} as cover", { n: page + 1 })}
          </button>
        </>
      }
    >
      <div className="cover-picker">
        <div className="cover-picker-main">
          <button className="icon-btn big" disabled={page <= 0} onClick={() => setPage(page - 1)} aria-label={t("Previous page")}>
            <ChevronLeft size={28} />
          </button>
          <img src={src(page, 480)} alt={label(page)} />
          <button
            className="icon-btn big"
            disabled={page >= count - 1}
            onClick={() => {
              setPage(page + 1);
              if (page + 1 >= limit) setLimit(Math.min(count, limit + 24));
            }}
            aria-label={t("Next page")}
          >
            <ChevronRight size={28} />
          </button>
        </div>
        <div className="muted small center">
          {images
            ? t("Picture {n} of {total} in the file", { n: page + 1, total: count })
            : t("Page {n} of {total}", { n: page + 1, total: count })}
        </div>
        <div className="thumb-strip">
          {Array.from({ length: limit }, (_, i) => (
            <button key={i} className={cx("thumb", i === page && "active")} onClick={() => setPage(i)}>
              <img src={src(i, 160)} alt={label(i)} loading="lazy" />
              <span>{i + 1}</span>
            </button>
          ))}
          {limit < count && (
            <button className="btn" onClick={() => setLimit(Math.min(count, limit + 24))}>
              {images ? t("More pictures") : t("More pages")}
            </button>
          )}
        </div>
      </div>
    </Modal>
  );
}

// --- ComicVine manual match ------------------------------------------------------------

/**
 * Search ComicVine and match the comic. With `onPick` it only reports the chosen issue/volume and applies
 * nothing (used by the editor to fetch single fields).
 */
export function CvMatchDialog({
  comic,
  onClose,
  onSaved,
  onPick,
}: {
  comic: ComicDetail;
  onClose: () => void;
  onSaved: () => void;
  onPick?: (pick: { issue_id?: number; volume_id?: number }) => void;
}) {
  const toast = useToast();
  const [query, setQuery] = useState(comic.series_name);
  const [volumes, setVolumes] = useState<CvVolume[] | null>(null);
  const [volume, setVolume] = useState<CvVolume | null>(null);
  const [issues, setIssues] = useState<CvIssue[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [zoom, setZoom] = useState<null | { image: string; full?: string | null; label: string; issue?: CvIssue }>(null);
  const ourCover = { src: pageUrl(comic, comic.cover_page, 1800), label: t("Your file") };

  const failed = (err: unknown) => toast(err instanceof ApiError ? err.message : t("ComicVine error"), "error");
  // the lists belong to what is open now: a slower answer to an earlier search or volume is dropped
  const [latest] = useState(createLatest);
  const load = async <T,>(path: string, show: (answer: T) => void) => {
    const current = latest.ask();
    setBusy(true);
    try {
      const answer = await api.get<T>(path);
      if (current()) show(answer);
    } catch (err) {
      if (current()) failed(err);
    } finally {
      if (current()) setBusy(false);
    }
  };

  const search = async (e?: FormEvent) => {
    e?.preventDefault();
    setVolume(null);
    setIssues(null);
    await load<CvVolume[]>(`/comicvine/search?q=${encodeURIComponent(query)}`, setVolumes);
  };

  useEffect(() => {
    search();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // who worked on it (cached on the server): tells same-name series apart, e.g. "by Donny Cates"
  const { data: people } = useQuery({
    queryKey: ["cv-people", volume?.id],
    queryFn: () => api.get<{ people: string[] }>(`/comicvine/volumes/${volume!.id}/people`).then((r) => r.people, () => []),
    enabled: !!volume,
  });
  const pickVolume = async (v: CvVolume) => {
    setVolume(v);
    setIssues(null);
    await load<CvIssue[]>(`/comicvine/volumes/${v.id}/issues`, setIssues);
  };

  const apply = async (body: { issue_id?: number; volume_id?: number }) => {
    if (onPick) {
      onPick(body);
      return;
    }
    setBusy(true);
    try {
      await api.post(`/comics/${comic.id}/match`, body);
      toast(t("Matched with ComicVine"), "success");
      onSaved();
      onClose();
    } catch (err) {
      failed(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={onPick ? t("Pick the issue to take values from") : t("Match on ComicVine")} onClose={onClose} wide>
      <form className="row gap" onSubmit={search}>
        <div className="search grow">
          <Search size={16} />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t("Series name")} autoFocus />
        </div>
        <button className="btn btn-primary" disabled={busy}>
          {t("Search")}
        </button>
      </form>
      {busy && (
        <div className="pad">
          <ProgressBar />
        </div>
      )}
      {!volume && volumes && (
        <div className="cv-list">
          {volumes.length === 0 && <div className="muted pad">{t("No results.")}</div>}
          {volumes.map((v) => (
            <div key={v.id} className="cv-row" role="button" tabIndex={0} onClick={() => pickVolume(v)} onKeyDown={(e) => e.key === "Enter" && pickVolume(v)}>
              {v.image ? (
                <button
                  className="cv-cover-btn"
                  title={t("Enlarge the cover")}
                  onClick={(e) => {
                    e.stopPropagation();
                    setZoom({ image: v.image_large || v.image!, full: v.image_full, label: `${v.name}${v.start_year ? ` (${v.start_year})` : ""}` });
                  }}
                >
                  <img src={v.image} alt="" loading="lazy" />
                </button>
              ) : (
                <div className="cv-noimg" />
              )}
              <div>
                <div className="strong">
                  {v.name} {v.start_year && <span className="muted">({v.start_year})</span>}
                </div>
                <div className="muted small">
                  {[v.publisher, v.count_of_issues != null ? tn(v.count_of_issues, "{n} issue", "{n} issues") : null].filter(Boolean).join(" · ")}
                </div>
                {v.deck && <div className="small clamp-2">{v.deck}</div>}
              </div>
            </div>
          ))}
        </div>
      )}
      {volume && (
        <>
          <div className="row gap wrap mt">
            <button className="btn btn-ghost" onClick={() => setVolume(null)}>
              <ChevronLeft size={16} /> {t("Back to results")}
            </button>
            <div className="grow">
              <div className="strong">
                {volume.name} ({volume.start_year})
              </div>
              {people && people.length > 0 && <div className="muted small">{t("Mostly by: {names}", { names: people.join(", ") })}</div>}
            </div>
            <button className="btn" onClick={() => apply({ volume_id: volume.id })} disabled={busy}>
              {t("Use series data only")}
            </button>
          </div>
          <div className="cv-issues">
            {issues?.map((i) => (
              <div key={i.id} className={cx("cv-issue", comic.number && i.issue_number === comic.number && "suggested")}>
                {i.image ? (
                  <button
                    className="cv-cover-btn"
                    title={t("Enlarge the cover")}
                    onClick={() => setZoom({ image: i.image_large || i.image!, full: i.image_full, label: `${volume.name} #${i.issue_number}`, issue: i })}
                  >
                    <img src={i.image} alt="" loading="lazy" />
                  </button>
                ) : (
                  <div className="cv-noimg" />
                )}
                <div className="strong">#{i.issue_number}</div>
                <div className="muted small clamp-2">{i.name || i.cover_date}</div>
                <button className="btn btn-small" disabled={busy} onClick={() => apply({ issue_id: i.id })}>
                  {t("Use this issue")}
                </button>
              </div>
            ))}
          </div>
        </>
      )}
      {zoom && (
        <CoverZoom
          sides={[{ src: zoom.image, full: zoom.full, label: `ComicVine: ${zoom.label}` }, ourCover]}
          onClose={() => setZoom(null)}
          actions={
            zoom.issue ? (
              <button className="btn btn-small btn-primary" disabled={busy} onClick={() => apply({ issue_id: zoom.issue!.id })}>
                {t("Use this issue")}
              </button>
            ) : null
          }
        />
      )}
    </Modal>
  );
}
