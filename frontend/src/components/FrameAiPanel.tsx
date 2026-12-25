import { useQueryClient } from "@tanstack/react-query";
import { Check, Pencil, Sparkles, TriangleAlert, Undo2, X } from "lucide-react";
import { useState } from "react";
import { api, ApiError, serverText, type DumpItem, type Format, type SeriesBrief, type WebSourcesInfo } from "../api";
import { dumpEdited } from "../dumpShown";
import { t } from "../i18n";
import { formatLabel, formatsFor } from "../util";
import SelectAll from "./SelectAll";
import { SeriesMeta } from "./SeriesRef";
import { useToast } from "./Toast";
import WebSources from "./WebSources";

/** 0.37: the AI's answer for a whole Dump frame (services/ai_frames.py), stored until the frame changes. */
export interface FrameAiSuggestion {
  id: number;
  frame_key: string;
  item_ids: number[];
  status: "pending" | "ready" | "failed";
  error: string | null;
  job_id: number | null;
  payload: {
    series: string | null;
    publisher: string | null;
    library_series: { id: number; name: string } | null;
    notes: string | null;
    /** 0.43: frame-level fields found with a web search (the model did not know them) and the pages cited */
    web?: WebSourcesInfo | null;
    files: Record<string, { number?: string; year?: number; format?: string; run?: number; other_series?: string; book_type?: string }>;
    /** 0.44: the frame split into series runs (services/ai_frames.clean_runs) */
    runs?: FrameAiRun[] | null;
    /** 0.50 item A: the split came from the background run check (services/run_check.py), not a full question */
    run_check?: boolean;
    /** 0.51: applied by itself after the user's "AI" click (api.manage.apply_frame_answer(auto=True)) */
    _auto?: {
      at: string;
      by: string | null;
      planned: Record<string, Record<string, unknown>>;
      skipped: { item_id: number; file: string; reason: string }[];
      /** typed values the answer left alone; no file: the names of the frame ("Apply" still takes the AI's) */
      kept?: { item_id: number | null; file: string | null; fields: ("series" | "publisher" | FileField)[] }[];
      pending: boolean;
      undone?: boolean;
    };
  } | null;
}

/** 0.44: one run of an AI split: its own series, or (with evidence) the library series that holds its issues. */
export interface FrameAiRun {
  name: string;
  start_year: number | null;
  file_ids: number[];
  collects: string | null;
  evidence_url: string | null;
  /** 0.50: the run's main writers (run check) */
  writers?: string[];
  /** 0.45: with "#id · N comics", main authors and marks (SeriesBrief) */
  join: SeriesBrief | null;
  joined_by: "comicvine" | "web" | null;
  refused: string | null;
  claimed: SeriesBrief | null;
  /** 0.66: the series name the split writes (the frame's own, or a joined library series'), never the AI's run name */
  series?: string | null;
  /** 0.66: the AI's own run name when it says more than the series and a year ("Thor (Journey Into Mystery #83 ...)") */
  note?: string | null;
  /** 0.66: the start year the split gives (a run of collected editions: its first edition's year) */
  start?: number | null;
  /** 0.66: when the issues it collects came out (the AI's start year, information only) */
  issues_from?: number | null;
}

/** The split's groups with names, years, what they collect and the join decision; one click applies it. */
function RunSplit({ s, members, busy, onSplit }: { s: FrameAiSuggestion; members: DumpItem[]; busy: boolean; onSplit: () => void }) {
  const runs = s.payload?.runs ?? [];
  if (!runs.length) return null;
  const fileName = (id: number) => members.find((m) => m.id === id)?.comic.file_name ?? `#${id}`;
  const label = (name: string, year: number | null) => (year ? `${name} (${year})` : name);
  return (
    <div className="frame-ai-runs">
      <p className="small strong">{t("The AI thinks these files are {n} different series:", { n: runs.length })}</p>
      <ul className="frame-ai-files run-list">
        {runs.map((r, i) => (
          <li key={i} className="small">
            <span className="strong">{label(r.series ?? r.name, r.start ?? r.start_year)}</span>
            {r.issues_from != null && <span className="muted"> · {t("collects issues from {year}–…", { year: r.issues_from })}</span>}
            {r.note && <span className="muted"> · {t("the AI calls it {name}", { name: r.note })}</span>}
            {!!r.writers?.length && <span className="muted"> · {r.writers.join(", ")}</span>}
            {r.collects && <span className="muted"> — {t("collects {what}", { what: r.collects })}</span>}
            <div>
              {r.join ? (
                <span>
                  {t("Joins the library series {name}", { name: label(r.join.name, r.join.year) })}
                  <SeriesMeta s={r.join} /> ·{" "}
                  {r.joined_by === "comicvine" ? t("ComicVine gives the same start year") : t("a web page says so")}
                  {r.evidence_url && (
                    <>
                      {" "}
                      <a href={r.evidence_url} target="_blank" rel="noreferrer noopener">
                        {t("Source")}
                      </a>
                    </>
                  )}
                </span>
              ) : r.claimed ? (
                <span className="warn-text">
                  {t("Its own series: nothing confirms it is the same run as {name} (no ComicVine start year, no web source)", {
                    name: label(r.claimed.name, r.claimed.year),
                  })}
                  <SeriesMeta s={r.claimed} />
                </span>
              ) : (
                <span className="muted">{t("Its own series")}</span>
              )}
            </div>
            <div className="muted">{r.file_ids.map(fileName).join("; ")}</div>
          </li>
        ))}
      </ul>
      <button className="btn btn-small btn-primary" disabled={busy} onClick={onSplit}>
        {t("Split into {n} series", { n: runs.length })}
      </button>
    </div>
  );
}

type FileField = "number" | "year" | "format";
const FILE_FIELDS: FileField[] = ["number", "year", "format"];
const FIELD_LABEL: Record<"series" | "publisher" | FileField, () => string> = {
  series: () => t("Series name"),
  publisher: () => t("Publisher"),
  number: () => t("Number / volume"),
  year: () => t("Year"),
  format: () => t("Format"),
};

/** What the AI proposes for one file that differs from its Dump proposal now. */
function fileChanges(s: FrameAiSuggestion, m: DumpItem): FileField[] {
  const f = s.payload?.files[String(m.id)];
  if (!f) return [];
  return FILE_FIELDS.filter((k) => f[k] != null && f[k] !== m[k]);
}

/**
 * The proposal on its frame: the frame's series and publisher, and per file number, year and format, each
 * shown next to what the Dump proposes now. "Accept" takes the frame's names and the ticked files' values (all
 * files with a change are ticked at first); every file gets its own edit on the server, with the usual checks.
 */
export default function FrameAiPanel({ suggestion: s, members, kind }: { suggestion: FrameAiSuggestion; members: DumpItem[]; kind?: string | null }) {
  const qc = useQueryClient();
  const toast = useToast();
  const changed = members.filter((m) => fileChanges(s, m).length > 0);
  // every AI change is ticked by default, also one that arrives after the panel opened; only what the
  // user unticks stays out ("off"), and files they ticked or edited by hand are in ("on")
  const [choice, setChoice] = useState<{ on: Set<number>; off: Set<number> }>(() => ({ on: new Set(), off: new Set() }));
  const ticked = new Set(
    [...changed.map((m) => m.id), ...choice.on].filter((id) => !choice.off.has(id) || choice.on.has(id)),
  );
  const setTicked = (update: (prev: Set<number>) => Set<number>) => {
    const next = update(ticked);
    const on = new Set<number>(), off = new Set<number>();
    for (const m of members) {
      const isChanged = changed.some((c) => c.id === m.id);
      if (next.has(m.id) && !isChanged) on.add(m.id);
      if (!next.has(m.id) && isChanged) off.add(m.id);
    }
    setChoice({ on, off });
  };
  const [busy, setBusy] = useState(false);
  // 0.38: the user's own values typed over the AI's before accepting ("Edit"); only what differs is sent
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<{ series: string; publisher: string; files: Record<string, Partial<Record<FileField, string>>> }>({
    series: "",
    publisher: "",
    files: {},
  });
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["dump-ai-frames"] });
    dumpEdited(qc);
  };

  const reject = async () => {
    setBusy(true);
    try {
      await api.post(`/dump/ai-frames/${s.id}/reject`);
    } catch (err) {
      toast(err instanceof ApiError ? serverText(err.message) : t("Error"), "error");
    }
    setBusy(false);
    refresh();
  };

  if (s.status === "pending") {
    return (
      <div className="frame-ai pending small">
        <Sparkles size={14} /> {t("The AI is looking at this frame — progress in the jobs panel")}
        <button className="btn btn-small btn-ghost" disabled={busy} onClick={reject}>
          {t("Cancel")}
        </button>
      </div>
    );
  }
  if (s.status === "failed" || !s.payload) {
    return (
      <div className="frame-ai failed small">
        <TriangleAlert size={14} className="warn-text" /> {t("The AI could not answer for this frame")}: {serverText(s.error ?? "")}
        <button className="btn btn-small btn-ghost" disabled={busy} onClick={reject}>
          {t("Close")}
        </button>
      </div>
    );
  }
  const p = s.payload;
  const first = members[0];
  const seriesChange = !!p.series && members.some((m) => m.series !== p.series);
  const publisherChange = !!p.publisher && members.some((m) => m.publisher !== p.publisher);
  const others = members.filter((m) => p.files[String(m.id)]?.other_series);
  const nothing = !seriesChange && !publisherChange && !changed.length;
  const auto = p._auto && !p._auto.undone ? p._auto : null;

  // the value shown in an editor: the user's draft, else the AI's, else the current proposal
  const aiValue = (m: DumpItem, k: FileField) => p.files[String(m.id)]?.[k] ?? m[k];
  const draftValue = (m: DumpItem, k: FileField): string => draft.files[String(m.id)]?.[k] ?? String(aiValue(m, k) ?? "");
  const setFile = (m: DumpItem, k: FileField, v: string) => {
    setDraft((d) => ({ ...d, files: { ...d.files, [String(m.id)]: { ...d.files[String(m.id)], [k]: v } } }));
    setTicked((prev) => new Set(prev).add(m.id)); // an edited file is taken
  };
  const startEditing = () => {
    setDraft({ series: p.series ?? first.series ?? "", publisher: p.publisher ?? first.publisher ?? "", files: {} });
    setTicked(() => new Set(members.map((m) => m.id))); // every file ticked in the editor (untick to leave one out)
    setEditing(true);
  };
  const edits = () => {
    if (!editing) return undefined;
    const files: Record<string, Partial<Record<FileField, string | number | null>>> = {};
    for (const [id, values] of Object.entries(draft.files)) {
      const m = members.find((x) => String(x.id) === id);
      if (!m) continue;
      for (const [k, v] of Object.entries(values) as [FileField, string][]) {
        if (v === String(aiValue(m, k) ?? "")) continue; // unchanged: the AI's value
        files[id] = { ...files[id], [k]: k === "year" ? (v.trim() ? Number(v) : null) : v.trim() || null };
      }
    }
    return {
      ...(draft.series.trim() && draft.series.trim() !== (p.series ?? first.series) ? { series: draft.series.trim() } : {}),
      ...(draft.publisher.trim() && draft.publisher.trim() !== (p.publisher ?? first.publisher) ? { publisher: draft.publisher.trim() } : {}),
      files,
    };
  };
  const formats = formatsFor(kind, null).filter(
    (f) => f !== "story_arc" && f !== "unknown" && f !== "attachment" && (f !== "book" || kind === "book" || kind === "artbook"),
  );

  const accept = async (frame: boolean, ids: number[]) => {
    setBusy(true);
    try {
      const res = await api.post<{ applied: boolean; edited: number; errors: string[] }>(`/dump/ai-frames/${s.id}/apply`, {
        frame,
        item_ids: ids,
        edits: edits(),
      });
      if (res.errors?.length) toast(serverText(res.errors[0]), "error");
      else if (!res.applied) toast(t("Saved — applied when the Dump is free"), "success");
      // nothing differed (the Dump already had the AI's values): say so instead of "accepted for 0 files"
      else if (!res.edited) toast(t("Nothing to change: the Dump already matches the AI"), "success");
      else toast(t("AI proposal accepted for {n} files", { n: res.edited }), "success");
    } catch (err) {
      toast(err instanceof ApiError ? serverText(err.message) : t("Save failed"), "error");
    }
    setBusy(false);
    refresh();
  };

  // 0.51: "Undo" of an answer applied by itself after the user's click
  const undoAuto = async () => {
    setBusy(true);
    try {
      const res = await api.post<{ applied: boolean; restored: number; errors: string[] }>(`/dump/ai-frames/${s.id}/undo-apply`);
      if (res.errors?.length) toast(serverText(res.errors[0]), "error");
      else toast(res.applied ? t("Undone for {n} files", { n: res.restored }) : t("Saved — applied when the Dump is free"), "success");
    } catch (err) {
      toast(err instanceof ApiError ? serverText(err.message) : t("Save failed"), "error");
    }
    setBusy(false);
    refresh();
  };

  const split = async () => {
    setBusy(true);
    try {
      const res = await api.post<{ applied: boolean; edited: number; runs: number; errors: string[] }>(`/dump/ai-frames/${s.id}/split`);
      if (res.errors?.length) toast(serverText(res.errors[0]), "error");
      else toast(res.applied ? t("Split into {n} series — undo it below the list", { n: res.runs }) : t("Saved — applied when the Dump is free"), "success");
    } catch (err) {
      toast(err instanceof ApiError ? serverText(err.message) : t("Save failed"), "error");
    }
    setBusy(false);
    refresh();
    qc.invalidateQueries({ queryKey: ["dump-ai-splits"] });
  };

  const show = (k: FileField, v: string | number | null | undefined) => (v == null || v === "" ? "—" : k === "format" ? formatLabel(v as Format, kind) || String(v) : String(v));

  return (
    <div className="frame-ai">
      <div className="frame-ai-head">
        <Sparkles size={15} />
        <span className="strong">{p.run_check ? t("AI run check: split proposal") : t("AI proposal for the whole frame")}</span>
        {p.notes && <span className="muted small">— {p.notes}</span>}
        {p.web && <WebSources web={p.web} />}
      </div>
      {auto && (
        <div className="frame-ai-auto small">
          <div>
            <Check size={13} className="ok-text" /> {t("Applied to the proposals after your click: {n} file(s)", { n: Object.keys(auto.planned).length })}
            <button className="btn btn-small btn-ghost" disabled={busy} onClick={undoAuto} title={t("Put back the values from before the AI's answer")}>
              <Undo2 size={13} /> {t("Undo")}
            </button>
          </div>
          {!!auto.kept?.length && (
            <ul className="muted">
              {auto.kept.map((x) => (
                <li key={x.item_id ?? 0}>
                  {t("Kept, you typed this")}: {x.file && <span className="break">{x.file} — </span>}
                  {x.fields.map((k) => FIELD_LABEL[k]()).join(", ")}
                </li>
              ))}
            </ul>
          )}
          {auto.skipped.length > 0 && (
            <ul className="warn-text">
              {auto.skipped.map((x) => (
                <li key={x.item_id}>
                  {t("Skipped")}: <span className="break">{x.file}</span> — {serverText(x.reason)}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      {editing ? (
        <div className="frame-ai-edit">
          <div className="frame-ai-edit-names">
            <label className="field">
              <span>{t("Series name")}</span>
              <input value={draft.series} onChange={(e) => setDraft({ ...draft, series: e.target.value })} />
            </label>
            <label className="field">
              <span>{t("Publisher")}</span>
              <input value={draft.publisher} onChange={(e) => setDraft({ ...draft, publisher: e.target.value })} />
            </label>
          </div>
          {members.length > 1 && (
            <div className="row gap-s wrap">
              <SelectAll count={members.length} onAll={() => setTicked(() => new Set(members.map((m) => m.id)))} onNone={() => setTicked(() => new Set())} />
            </div>
          )}
          <ul className="frame-ai-files">
            {members.map((m) => (
              <li key={m.id} className="frame-ai-edit-file">
                <label className="check small">
                  <input
                    type="checkbox"
                    checked={ticked.has(m.id)}
                    onChange={(e) =>
                      setTicked((prev) => {
                        const next = new Set(prev);
                        if (e.target.checked) next.add(m.id);
                        else next.delete(m.id);
                        return next;
                      })
                    }
                  />
                  <span className="break">{m.comic.file_name}</span>
                </label>
                <div className="frame-ai-edit-fields">
                  <label className="field">
                    <span>{t("Number / volume")}</span>
                    <input value={draftValue(m, "number")} onChange={(e) => setFile(m, "number", e.target.value)} />
                  </label>
                  <label className="field">
                    <span>{t("Year")}</span>
                    <input inputMode="numeric" value={draftValue(m, "year")} onChange={(e) => setFile(m, "year", e.target.value.replace(/\D/g, "").slice(0, 4))} />
                  </label>
                  <label className="field">
                    <span>{t("Format")}</span>
                    <select value={draftValue(m, "format")} onChange={(e) => setFile(m, "format", e.target.value)}>
                      {!formats.includes(draftValue(m, "format") as Format) && <option value={draftValue(m, "format")}>{show("format", draftValue(m, "format"))}</option>}
                      {formats.map((f) => (
                        <option key={f} value={f}>
                          {formatLabel(f, kind)}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
              </li>
            ))}
          </ul>
        </div>
      ) : nothing ? (
        p.runs?.length || auto ? null : <p className="muted small">{t("The AI agrees with the current proposal.")}</p>
      ) : (
        <>
          {(seriesChange || publisherChange) && (
            <div className="frame-ai-names small">
              {seriesChange && (
                <span>
                  {t("Series name")}: <s className="muted">{first.series ?? "—"}</s> → <span className="strong">{p.series}</span>
                  {p.library_series && <span className="muted"> ({t("already in the library")})</span>}
                </span>
              )}
              {publisherChange && (
                <span>
                  {t("Publisher")}: <s className="muted">{first.publisher ?? "—"}</s> → <span className="strong">{p.publisher}</span>
                </span>
              )}
            </div>
          )}
          {changed.length > 1 && (
            <div className="row gap-s wrap">
              <SelectAll count={changed.length} onAll={() => setTicked(() => new Set(changed.map((m) => m.id)))} onNone={() => setTicked(() => new Set())} />
            </div>
          )}
          {changed.length > 0 && (
            <ul className="frame-ai-files">
              {changed.map((m) => (
                <li key={m.id}>
                  <label className="check small">
                    <input
                      type="checkbox"
                      checked={ticked.has(m.id)}
                      onChange={(e) =>
                        setTicked((prev) => {
                          const next = new Set(prev);
                          if (e.target.checked) next.add(m.id);
                          else next.delete(m.id);
                          return next;
                        })
                      }
                    />
                    <span className="break">{m.comic.file_name}</span>
                  </label>
                  <span className="small">
                    {fileChanges(s, m).map((k) => (
                      <span key={k} className="frame-ai-change">
                        {FIELD_LABEL[k]()}: <s className="muted">{show(k, m[k])}</s> →{" "}
                        <span className="strong">{show(k, p.files[String(m.id)]?.[k])}</span>
                      </span>
                    ))}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      <RunSplit s={s} members={members} busy={busy} onSplit={split} />
      {others.length > 0 && !p.runs?.length && (
        <p className="warn-text small">
          <TriangleAlert size={13} /> {t("The AI thinks these files belong to another series (not applied; split the frame to move them)")}:{" "}
          {others.map((m) => `${m.comic.file_name} → ${p.files[String(m.id)]?.other_series}`).join("; ")}
        </p>
      )}
      <div className="row gap-s wrap">
        {(!nothing || editing) && (
          <button className="btn btn-small btn-primary" disabled={busy} onClick={() => accept(true, [...ticked])}>
            <Check size={14} />{" "}
            {editing
              ? t("Accept with my changes")
              : ticked.size === changed.length
                ? t("Accept for the whole frame")
                : t("Accept ({n} files ticked)", { n: ticked.size })}
          </button>
        )}
        {editing && (
          <button className="btn btn-small" disabled={busy} onClick={() => setEditing(false)}>
            {t("Cancel")}
          </button>
        )}
        {!editing && !p.run_check && (
          <button className="btn btn-small" disabled={busy} onClick={startEditing} title={t("Change the proposed values before accepting them")}>
            <Pencil size={14} /> {t("Edit")}
          </button>
        )}
        {!editing && !nothing && (seriesChange || publisherChange) && changed.length > 0 && (
          <button className="btn btn-small" disabled={busy || !ticked.size} onClick={() => accept(false, [...ticked])} title={t("Take the numbers, years and formats only, keep the series name and publisher")}>
            {t("Ticked files only")}
          </button>
        )}
        <button className="btn btn-small btn-ghost" disabled={busy} onClick={reject}>
          <X size={14} /> {nothing ? t("Close") : t("Reject")}
        </button>
      </div>
    </div>
  );
}
