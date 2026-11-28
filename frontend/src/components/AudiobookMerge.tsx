// tick several Dump audiobooks and merge them into one.
// The dialog asks the server what the merge would do (POST /dump/audiobooks/merge-preview), lets the user put the
// parts in order and name the result and the parts, then merges (POST /dump/audiobooks/merge). Logic:
// backend services/audiobook_merge.py; pure helpers: audiobookMerge.ts.
import { useQuery } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Combine, Scissors } from "lucide-react";
import { useEffect, useState } from "react";
import { api, ApiError, type AudiobookMergePreview, type DumpAudiobook } from "../api";
import { changedTitles, hintLead, stepPart } from "../audiobookMerge";
import { t, tn } from "../i18n";
import { hms } from "../util";
import Modal from "./Modal";
import { useRun } from "./Toast";
import WrapInput from "./WrapInput";

type Part = AudiobookMergePreview["parts"][number];

export function MergeAudiobooksDialog({ ids, onClose, onDone }: { ids: number[]; onClose: () => void; onDone: () => void }) {
  const run = useRun();
  const { data, error, isLoading } = useQuery({
    queryKey: ["audiobook-merge-preview", ids],
    queryFn: () => api.post<AudiobookMergePreview>("/dump/audiobooks/merge-preview", { ids }),
    retry: false,
    gcTime: 0,
  });
  const [parts, setParts] = useState<Part[]>([]);
  const [title, setTitle] = useState("");
  const [author, setAuthor] = useState("");
  const [edited, setEdited] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!data) return;
    setParts(data.parts);
    setTitle(data.title);
    setAuthor(data.author);
    setEdited({});
  }, [data]);
  const merge = async () => {
    setBusy(true);
    const ok = await run(
      () => api.post("/dump/audiobooks/merge", {
        ids: parts.map((p) => p.id),
        title: title.trim(),
        author: author.trim() || null,
        part_titles: changedTitles(parts, edited),
      }),
      t("Merged into one audiobook: {name}", { name: title.trim() }),
    );
    setBusy(false);
    if (ok) onDone();
  };
  const total = parts.reduce((s, p) => s + p.duration_s, 0);
  return (
    <Modal
      title={t("Merge into one audiobook")}
      onClose={onClose}
      wide
      footer={
        <>
          <button className="btn" onClick={onClose}>{t("Cancel")}</button>
          <button className="btn btn-primary" disabled={!data || busy || !title.trim() || parts.length < 2} onClick={merge}
                  data-testid="audiobook-merge-confirm">
            <Combine size={16} /> {t("Merge")}
          </button>
        </>
      }
    >
      {isLoading && <div className="page-loading" />}
      {error && <div className="alert alert-error small">{error instanceof ApiError ? error.message : t("Error")}</div>}
      {data && (
        <div className="audiobook-merge" data-testid="audiobook-merge">
          <div className="small muted">
            {data.mode === "in_place"
              ? t("The folder {folder} becomes one audiobook with its subfolders as parts. Nothing is moved.", { folder: data.folder })
              : t("The parts move into a new folder {folder} (another name if it is taken), each as a subfolder. Nothing is overwritten.", { folder: data.folder })}
          </div>
          <div className="dump-audiobook-fields">
            <label>
              <span className="small">{t("Author")}</span>
              <WrapInput value={author} onChange={(e) => setAuthor(e.target.value)} />
            </label>
            <label>
              <span className="small">{t("Title")}</span>
              <WrapInput value={title} onChange={(e) => setTitle(e.target.value)} />
            </label>
          </div>
          <div className="small strong">
            {t("Parts in playing order")} <span className="muted">· {hms(total)}</span>
          </div>
          <ol className="audiobook-merge-parts">
            {parts.map((p, i) => (
              <li key={p.id} className="audiobook-merge-part" data-testid="audiobook-merge-part">
                <span className="muted small">{i + 1}.</span>
                <div className="grow audiobook-merge-part-body">
                  <WrapInput value={edited[p.id] ?? p.title} aria-label={t("Chapter title")}
                             onChange={(e) => setEdited((x) => ({ ...x, [p.id]: e.target.value }))} />
                  <div className="small muted break" title={p.rel_path}>
                    {p.rel_path} · {tn(p.track_count, "{n} track", "{n} tracks")} · {hms(p.duration_s)}
                  </div>
                </div>
                <button className="icon-btn" disabled={i === 0} onClick={() => setParts((x) => stepPart(x, i, -1))}
                        aria-label={t("Move up")} title={t("Move up")}><ArrowUp size={15} /></button>
                <button className="icon-btn" disabled={i === parts.length - 1} onClick={() => setParts((x) => stepPart(x, i, 1))}
                        aria-label={t("Move down")} title={t("Move down")}><ArrowDown size={15} /></button>
              </li>
            ))}
          </ol>
          {data.listeners > 0 && (
            <div className="small muted">{t("Listening positions go with the merged audiobook (the most recent one per person).")}</div>
          )}
          <div className="small muted">{t("While it waits in the Dump, \"Split back into parts\" undoes the merge.")}</div>
        </div>
      )}
    </Modal>
  );
}

/** On a Dump audiobook row: the "parts of one audiobook" hint (its folder's first row) or a merged one's parts and
 *  "Split back into parts". */
export function MergeRowNote({ item, onMerge, onDone }: { item: DumpAudiobook; onMerge: (ids: number[]) => void; onDone: () => void }) {
  const run = useRun();
  if (item.parts?.length) {
    const split = async () => {
      if (!window.confirm(t("Split \"{name}\" back into its {n} parts?", { name: item.title, n: item.parts!.length }))) return;
      if (await run(() => api.post(`/dump/audiobooks/${item.id}/split`), t("Split back into parts"))) onDone();
    };
    return (
      <div className="row gap-s wrap center-v small" data-testid="audiobook-merged">
        <span className="chip">{tn(item.parts.length, "Merged from {n} part", "Merged from {n} parts")}</span>
        <button className="btn btn-small btn-ghost" onClick={split}>
          <Scissors size={14} /> {t("Split back into parts")}
        </button>
      </div>
    );
  }
  if (!item.suggest) return null;
  if (!hintLead(item)) {
    return <div className="small muted">{t("Looks like a part of one audiobook (see the first part of {folder})", { folder: item.suggest.parent })}</div>;
  }
  return (
    <div className="dump-audiobook-hint row gap-s wrap center-v small" data-testid="audiobook-merge-hint">
      <span>
        {t("These look like parts of one audiobook: {n} folders in {folder}", { n: item.suggest.ids.length, folder: item.suggest.parent })}
      </span>
      <button className="btn btn-small" onClick={() => onMerge(item.suggest!.ids)}>
        <Combine size={14} /> {t("Merge them")}
      </button>
    </div>
  );
}
