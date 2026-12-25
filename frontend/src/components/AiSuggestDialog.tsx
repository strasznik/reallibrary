import { LoaderCircle, Sparkles } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { api, ApiError, type ComicDetail, type DumpData, type DumpItem } from "../api";
import { getLang, t } from "../i18n";
import { formatLabel, KIND_LABELS, languageLabel } from "../util";
import Modal from "./Modal";
import { ProgressBar, useElapsed } from "./Progress";
import SelectAll from "./SelectAll";
import { useToast } from "./Toast";

interface Suggestion {
  series: string | null;
  number: string | null;
  volume: number | null;
  year: number | null;
  month: number | null;
  title: string | null;
  publisher: string | null;
  format: string | null;
  kind: string | null;
  language: string | null;
  summary: string | null;
  tags: string[];
  collected: string[];
  writer: string[];
  artist: string[];
  /** 0.31: only one of the ISBNs the app found in the file (the server drops any other) */
  isbn: string | null;
  confidence: number;
  notes: string | null;
}

type Field = Exclude<keyof Suggestion, "confidence" | "notes">;

const LABELS: Record<Field, string> = {
  series: "Series name",
  number: "Number / volume",
  volume: "Series volume",
  year: "Year",
  month: "Month",
  title: "Issue title",
  publisher: "Publisher",
  format: "Format",
  kind: "Type",
  language: "Language",
  summary: "Description",
  tags: "Tags",
  collected: "Issues collected in this edition (one per line)",
  writer: "Writer",
  artist: "Artist",
  isbn: "ISBN",
};

const show = (field: Field, value: unknown): string => {
  if (value === null || value === undefined || value === "") return "—";
  if (Array.isArray(value)) return value.length ? value.join(", ") : "—";
  if (field === "format") return formatLabel(value as never);
  if (field === "kind") return t(KIND_LABELS[value as string] ?? String(value));
  if (field === "language") return languageLabel(value as string);
  return String(value);
};

const nothingSuggested = (value: unknown) => value === null || (Array.isArray(value) && !value.length);

/** Field-by-field review of an AI suggestion; only ticked fields are applied. */
export default function AiSuggestDialog({
  comic,
  provider,
  dumpItem,
  dumpLibraries,
  onClose,
  onApplied,
}: {
  comic: ComicDetail;
  /** the AI provider id chosen with useAiProvider() */
  provider: string;
  dumpItem?: DumpItem;
  dumpLibraries?: DumpData["libraries"];
  onClose: () => void;
  onApplied: () => void;
}) {
  const toast = useToast();
  const [data, setData] = useState<{ suggestion: Suggestion; provider: string; label: string; model: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [picked, setPicked] = useState<Set<Field>>(new Set());
  const [busy, setBusy] = useState(false);
  const elapsed = useElapsed(!data && !error);

  const current: Record<Field, unknown> = useMemo(
    () => ({
      series: dumpItem?.series ?? comic.series_name,
      number: dumpItem?.number ?? comic.number,
      volume: comic.volume,
      year: dumpItem?.year ?? comic.year,
      month: comic.month,
      title: dumpItem?.title ?? comic.title,
      publisher: dumpItem?.publisher ?? comic.publisher,
      format: dumpItem?.format ?? comic.format,
      kind: dumpItem ? dumpLibraries?.find((l) => l.id === dumpItem.library_id)?.kind : comic.library_kind,
      language: comic.language,
      summary: comic.summary,
      tags: comic.tags.tag ?? [],
      collected: comic.collected.issues.map((i) => i.label),
      writer: comic.creators.writer ?? [],
      artist: comic.creators.artist ?? [],
      isbn: comic.isbn,
    }),
    [comic, dumpItem, dumpLibraries],
  );

  useEffect(() => {
    api
      .post<{ suggestion: Suggestion; provider: string; label: string; model: string | null }>(
        `/comics/${comic.id}/ai-suggest?lang=${getLang()}&provider=${encodeURIComponent(provider)}`,
      )
      .then((res) => {
        setData(res);
        // pre-tick fields that are empty now and have a suggestion
        const auto = new Set<Field>();
        for (const f of Object.keys(LABELS) as Field[]) {
          const s = res.suggestion[f];
          const c = current[f];
          const empty = c === null || c === undefined || c === "" || (Array.isArray(c) && !c.length) || c === "unknown";
          const has = s !== null && s !== undefined && s !== "" && !(Array.isArray(s) && !s.length);
          if (has && empty) auto.add(f);
        }
        setPicked(auto);
      })
      .catch((err) => setError(err instanceof ApiError ? err.message : t("Error")));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [comic.id, provider]);

  const toggle = (f: Field) => {
    const next = new Set(picked);
    if (next.has(f)) next.delete(f);
    else next.add(f);
    setPicked(next);
  };

  const apply = async () => {
    if (!data) return;
    const s = data.suggestion;
    setBusy(true);
    try {
      const comicPatch: Record<string, unknown> = {};
      const itemPatch: Record<string, unknown> = {};
      for (const f of picked) {
        const v = s[f];
        if (f === "writer" || f === "artist") {
          comicPatch.creators = { ...((comicPatch.creators as Record<string, string[]>) ?? comic.creators), [f]: v };
        } else if (f === "summary") comicPatch.summary = v;
        else if (f === "language") comicPatch.language = v;
        else if (f === "tags") comicPatch.tags = Array.from(new Set([...(comic.tags.tag ?? []), ...(v as string[])]));
        else if (f === "collected") comicPatch.collected = v;
        else if (f === "isbn") {
          comicPatch.isbn = v;
          comicPatch.isbn_source = "ai"; // the server keeps "ai" only for one of the file's own ISBNs
        }
        else if (f === "volume") comicPatch.volume = v;
        else if (f === "month") comicPatch.month = v;
        else if (dumpItem) {
          if (f === "kind") {
            const lib = dumpLibraries?.find((l) => l.kind === v);
            if (lib) itemPatch.library_id = lib.id;
          } else itemPatch[f] = v;
        } else if (f === "kind") {
          // library type is decided by the library, not per comic
        } else if (f === "series") comicPatch.series_name = v;
        else if (f === "publisher") comicPatch.publisher_name = v;
        else comicPatch[f] = v;
      }
      if (Object.keys(comicPatch).length) await api.patch(`/comics/${comic.id}`, comicPatch);
      if (dumpItem && Object.keys(itemPatch).length) await api.patch(`/dump/items/${dumpItem.id}`, itemPatch);
      toast(t("Applied {n} field(s) from the AI suggestion", { n: picked.size }), "success");
      onApplied();
      onClose();
    } catch (err) {
      toast(err instanceof ApiError ? err.message : t("Error"), "error");
    } finally {
      setBusy(false);
    }
  };

  const rows = data
    ? (Object.keys(LABELS) as Field[]).filter((f) => !(dumpItem === undefined && f === "kind"))
    : [];

  return (
    <Modal
      title={t("AI suggestion")}
      onClose={onClose}
      wide
      footer={
        <>
          <button className="btn" onClick={onClose}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" disabled={!data || !picked.size || busy} onClick={apply}>
            {t("Apply selected ({n})", { n: picked.size })}
          </button>
        </>
      }
    >
      {!data && !error && (
        <div className="pad">
          <div className="row gap-s center-v muted small mb">
            <LoaderCircle className="spin" size={16} /> {t("Asking the AI… this can take up to a minute.")}{" "}
            <span className="mono">{elapsed} s</span>
          </div>
          <ProgressBar />
        </div>
      )}
      {error && <div className="alert alert-error">{error}</div>}
      {data && (
        <>
          <p className="small muted">
            <Sparkles size={14} /> {data.label}
            {data.model ? ` · ${data.model}` : ""} · {t("confidence")} {Math.round(data.suggestion.confidence * 100)}%
            {data.suggestion.notes && <> — {data.suggestion.notes}</>}
          </p>
          <p className="small muted">{t("Tick the fields to apply. Empty fields are pre-selected; nothing is saved until you apply.")}</p>
          <div className="row gap-s wrap mb">
            <SelectAll onAll={() => setPicked(new Set(rows.filter((f) => !nothingSuggested(data.suggestion[f]))))} onNone={() => setPicked(new Set())} />
          </div>
          <table className="table ai-table">
            <thead>
              <tr>
                <th />
                <th>{t("Field")}</th>
                <th>{t("Current")}</th>
                <th>{t("Suggested")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((f) => {
                const suggested = data.suggestion[f];
                const none = nothingSuggested(suggested);
                return (
                  <tr key={f} className={none ? "muted" : undefined}>
                    <td>
                      <input type="checkbox" disabled={none} checked={picked.has(f)} onChange={() => toggle(f)} aria-label={t(LABELS[f])} />
                    </td>
                    <td className="nowrap">{t(LABELS[f])}</td>
                    <td className="small break" data-label={t("Current")}>{show(f, current[f])}</td>
                    <td className="small break strong" data-label={t("Suggested")}>{show(f, suggested)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </>
      )}
    </Modal>
  );
}
