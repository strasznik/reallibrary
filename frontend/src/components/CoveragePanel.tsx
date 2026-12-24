import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, LoaderCircle, Pencil, RefreshCw, Sparkles, X } from "lucide-react";
import { useRef, useState } from "react";
import { Link } from "react-router";
import {
  api,
  ApiError,
  type Coverage,
  type CoverageFile,
  type CoverageOverlap,
  type CoverageRecalc,
  type CoverageRecalcPlan,
} from "../api";
import { changedCoverage, coverageLists } from "../coverageLists";
import { getLang, locale, t } from "../i18n";
import { useCapability } from "./useCapability";
import { cx } from "../util";
import { useAiProvider } from "./AiProviderChooser";
import Modal from "./Modal";
import { useRun, useToast } from "./Toast";
import WebSources from "./WebSources";

/** "#5", or "2011 #5" as it is in a creative run or a magazine that counts from 1 every year (the backend's label). */
const hash = (n: string) => (n.includes("#") ? n : `#${n}`);

type NumberEntry = Coverage["numbers"][number];
type Edition = Coverage["editions"][number];
type Mark = CoverageFile["mark"];

const STATUS: Record<NumberEntry["status"], string> = {
  issue: "Single issue",
  collected: "Only in a collected edition",
  both: "Single issue and in a collected edition",
  missing: "Missing",
};

const MARKS: Mark[] = ["issue", "tpb", "omnibus"];
/** 0.46: one letter per kind of copy; Polish says Z (zeszyt) for a single issue */
const MARK_LETTER: Record<Mark, string> = { issue: "I", tpb: "T", omnibus: "O" };
const MARK_NAME: Record<Mark, string> = {
  issue: "Single issue",
  tpb: "TPB",
  omnibus: "Omnibus",
};
const KIND_NAME: Record<CoverageFile["kind"], string> = {
  issue: "Single issue",
  tpb: "TPB",
  omnibus: "Omnibus",
  story_arc: "Story arc",
};

/** 0.46: where an edition's list came from */
const SOURCE_NAME: Record<string, string> = {
  ocr: "OCR",
  pdf_text: "OCR",
  ai: "AI",
  ai_web: "AI",
  comicvine: "ComicVine",
  manual: "entered by you",
  txt: "story arc list",
};

/** "N editions got a list: OCR a, AI b, ComicVine c; still unknown d" */
function recalcSummary(r: CoverageRecalc): string {
  let text = t(
    "{n} editions got a list: OCR {ocr}, AI {ai}, ComicVine {cv}; still unknown {unknown}.",
    {
      n: r.ocr + r.ai + r.comicvine,
      ocr: r.ocr,
      ai: r.ai,
      cv: r.comicvine,
      unknown: r.unknown,
    },
  );
  if (r.kept) text += " " + t("{n} kept their list.", { n: r.kept });
  if (r.dropped)
    text +=
      " " + t("{n} AI ranges were unusable and dropped.", { n: r.dropped });
  if (r.other)
    text +=
      " " +
      t(
        "{n} AI ranges are of other series: \"Series and their runs\" tells whether the book belongs there.",
        { n: r.other },
      );
  if (!r.comicvine_on)
    text += " " + t("ComicVine was not asked (automatic ComicVine is off).");
  if (r.ai_running)
    text +=
      " " +
      t("AI step still running ({n} editions).", { n: r.ai_pending ?? 0 });
  else if (r.ai_stopped)
    text +=
      " " +
      t("The AI step stopped before the end ({n} editions); press Recalculate again.", {
        n: r.ai_pending ?? 0,
      });
  return text;
}

/** "1-6" -> "#1–6" */
const shown = (ranges: string[]) =>
  ranges.map((r) => `#${r.replace("-", "–")}`).join(", ");

/** Which issue numbers of a series you have — as single issues, inside TPBs/omnibuses, both, or not at all;
 *  0.46: how many copies of each kind (I/T/O markers, the files on a tap) and which editions overlap. */
export default function CoveragePanel({
  coverage,
  labels,
  canEdit,
  seriesId,
  lastRecalc,
  magazine = false,
}: {
  coverage: Coverage;
  labels: Record<string, string>;
  canEdit?: boolean;
  /** 0.46: "Recalculate coverage" (admins) */
  seriesId?: number;
  lastRecalc?: CoverageRecalc | null;
  /** 0.77: a magazine: one compact line (owned / missing issues), the issue map folded until asked for */
  magazine?: boolean;
}) {
  const [open, setOpen] = useState(!magazine);
  const [editing, setEditing] = useState(false);
  const [recalc, setRecalc] = useState(false);
  const [picked, setPicked] = useState<string | null>(null);
  const { stats } = coverage;
  const editable = canEdit && coverage.editions.length > 0;
  if (
    !editable &&
    (!coverage.numbers.length || (!coverage.has_collected && !stats.missing))
  )
    return null;

  // languages are named only when the series holds more than one
  const languages = new Set(
    coverage.numbers.flatMap((e) =>
      (e.files ?? []).map((f) => f.language).filter(Boolean),
    ),
  );
  const lang = (code: string | null | undefined) =>
    languages.size > 1 && code ? ` [${code.toUpperCase()}]` : "";

  const counts = (e: NumberEntry) =>
    MARKS.filter((m) => e.marks?.[m])
      .map((m) => `${t(MARK_NAME[m])} ×${e.marks![m]}`)
      .join(", ");
  const describe = (e: NumberEntry) => {
    const head = `${hash(e.n)} — ${e.marks ? counts(e) || t(STATUS[e.status]) : t(STATUS[e.status])}`;
    const files = e.files
      ? e.files.map(
          (f) =>
            `${t(MARK_LETTER[f.mark])}: ${f.label}${f.label !== f.file ? ` (${f.file})` : ""}${lang(f.language)}`,
        )
      : e.collected_in.map((id) => labels[String(id)]).filter(Boolean);
    return [
      head + (e.repeat ? ` — ${t("owned more than once")}` : ""),
      ...files,
    ].join("\n");
  };
  const current = coverage.numbers.find((e) => e.n === picked) ?? null;

  return (
    <section className="panel coverage">
      <div className="row gap wrap center-v mb">
        <div
          className="panel-title grow"
          style={{ margin: 0, flex: "1 0 auto" }}
        >
          {t("Coverage")}
        </div>
        {editable && seriesId != null && (
          <button
            type="button"
            className="btn btn-small"
            onClick={() => setRecalc(true)}
          >
            <RefreshCw size={14} /> {t("Recalculate coverage")}
          </button>
        )}
        {editable && (
          <button
            type="button"
            className="btn btn-small"
            onClick={() => setEditing(true)}
          >
            <Pencil size={14} /> {t("Edit coverage")}
          </button>
        )}
      </div>
      {editable && lastRecalc && (
        <div className="small muted mb cov-recalc-last">
          {t("Last recalculation ({date}):", {
            date: new Date(lastRecalc.at).toLocaleString(locale()),
          })}{" "}
          {recalcSummary(lastRecalc)}
        </div>
      )}
      {recalc && seriesId != null && (
        <RecalcDialog seriesId={seriesId} onClose={() => setRecalc(false)} />
      )}
      {editing && (
        <CoverageEditor
          editions={coverage.editions}
          labels={labels}
          onClose={() => setEditing(false)}
        />
      )}
      {coverage.numbers.length > 0 && magazine && (
        <div className="row gap-s wrap center-v small muted mb cov-magazine">
          <span>
            {t("Issues {from}–{to}: {owned} owned, {missing} missing.", {
              from: hash(coverage.min ?? "1"),
              to: hash(coverage.max ?? "?"),
              owned: stats.issue + stats.both + stats.collected,
              missing: stats.missing,
            })}
          </span>
          <button type="button" className="btn btn-small" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? t("Hide the issue map") : t("Show the issue map")}
          </button>
        </div>
      )}
      {coverage.numbers.length > 0 && open && (
        <>
          {!magazine && <div className="small muted mb">
            {t(
              "#{min}–{max}: {issue} only as single issues, {collected} only in TPB/omnibus, {both} both, {missing} missing.",
              {
                min: coverage.min ?? "1",
                max: coverage.max ?? "?",
                issue: stats.issue,
                collected: stats.collected,
                both: stats.both,
                missing: stats.missing,
              },
            )}
            {(stats.repeated ?? 0) > 0 && (
              <>
                {" "}
                <span className="overlap-text">
                  {t("Owned more than once: {n}.", { n: stats.repeated! })}
                </span>
              </>
            )}
            {(stats.contained ?? 0) > 0 && (
              <>
                {" "}
                <span className="overlap-text">
                  {t("Editions fully contained in another: {n}.", {
                    n: stats.contained!,
                  })}
                </span>
              </>
            )}
          </div>}
          <div className="cov-grid" role="list">
            {coverage.numbers.map((e) => (
              <button
                key={e.n}
                type="button"
                role="listitem"
                className={cx(
                  "cov-cell",
                  `cov-${e.status}`,
                  (e.count ?? 1) > 1 && "cov-gap",
                  e.repeat && "cov-repeat",
                  picked === e.n && "cov-picked",
                )}
                title={describe(e)}
                aria-label={describe(e)}
                aria-expanded={picked === e.n}
                onClick={() => setPicked(picked === e.n ? null : e.n)}
                disabled={e.status === "missing"}
              >
                <span className="cov-n">{e.n}</span>
                {e.marks ? (
                  <span className="cov-marks">
                    {MARKS.filter((m) => e.marks![m] > 0).map((m) => (
                      <span key={m} className={`cov-mark mark-${m}`}>
                        {t(MARK_LETTER[m])}
                        {e.marks![m] > 1 && (
                          <span className="cov-count">{e.marks![m]}</span>
                        )}
                      </span>
                    ))}
                  </span>
                ) : (
                  <span className="cov-bars">
                    {(e.status === "issue" || e.status === "both") && (
                      <span className="bar-issue" />
                    )}
                    {(e.status === "collected" || e.status === "both") && (
                      <span className="bar-collected" />
                    )}
                  </span>
                )}
              </button>
            ))}
          </div>
          {current && (
            <NumberFiles
              entry={current}
              labels={labels}
              lang={lang}
              counts={counts(current)}
              onClose={() => setPicked(null)}
            />
          )}
          {!magazine && <div className="cov-legend small">
            {MARKS.map((m) => (
              <span key={m}>
                <span className={`cov-mark mark-${m}`}>
                  {t(MARK_LETTER[m])}
                </span>{" "}
                {m === "tpb" ? t("TPB or story arc") : t(MARK_NAME[m])}
              </span>
            ))}
            <span>
              <span className="key key-repeat" /> {t("Owned more than once")}
            </span>
            <span>
              <span className="key key-missing" /> {t("Missing")}
            </span>
          </div>}
        </>
      )}

      {coverage.editions.length > 0 && (
        <ul className="cov-editions">
          {coverage.editions.map((e) => (
            <EditionLine key={e.comic_id} e={e} labels={labels} lang={lang} />
          ))}
        </ul>
      )}
    </section>
  );
}

/** The files of one tapped number (phones have no hover): kind, label, file name, language, a link each. */
function NumberFiles({
  entry,
  labels,
  lang,
  counts,
  onClose,
}: {
  entry: NumberEntry;
  labels: Record<string, string>;
  lang: (code: string | null | undefined) => string;
  counts: string;
  onClose: () => void;
}) {
  const files: CoverageFile[] =
    entry.files ??
    [...entry.issue_ids, ...entry.collected_in].map((id) => ({
      id,
      kind: entry.issue_ids.includes(id) ? "issue" : "tpb",
      mark: entry.issue_ids.includes(id) ? "issue" : "tpb",
      label: labels[String(id)] ?? hash(entry.n),
      file: labels[String(id)] ?? hash(entry.n),
      language: null,
    }));
  return (
    <div className="cov-files" role="region" aria-label={hash(entry.n)}>
      <div className="row gap center-v">
        <strong className="grow">
          {hash(entry.n)}
          {counts && <span className="muted"> — {counts}</span>}
          {entry.repeat && (
            <span className="overlap-text"> — {t("owned more than once")}</span>
          )}
        </strong>
        <button
          type="button"
          className="btn btn-small"
          onClick={onClose}
          aria-label={t("Close")}
        >
          <X size={14} />
        </button>
      </div>
      <ul>
        {files.map((f) => (
          <li key={f.id}>
            <span className={`cov-mark mark-${f.mark}`}>
              {t(MARK_LETTER[f.mark])}
            </span>{" "}
            <Link to={`/comic/${f.id}`} className="break">
              {f.label}
            </Link>
            <span className="muted">
              {" "}
              {t(KIND_NAME[f.kind])}
              {f.label !== f.file && <span className="break"> · {f.file}</span>}
              {lang(f.language)}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** One collected edition: what it collects, which single issues and other editions it shares issues with. */
function EditionLine({
  e,
  labels,
  lang,
}: {
  e: Edition;
  labels: Record<string, string>;
  lang: (code: string | null | undefined) => string;
}) {
  const overlaps: CoverageOverlap[] = e.overlaps ?? [];
  const name = (o: CoverageOverlap) => (
    <Link to={`/comic/${o.comic_id}`}>
      {labels[String(o.comic_id)] || o.label}
    </Link>
  );
  return (
    <li>
      <Link to={`/comic/${e.comic_id}`} className="strong">
        {labels[String(e.comic_id)] || t("Collected edition")}
      </Link>
      {lang(e.language)}{" "}
      {e.covers.length ? (
        <>
          {t("collects")} {e.ranges.join(", ")}
          {e.source && SOURCE_NAME[e.source] && (
            <span className="muted small"> ({t(SOURCE_NAME[e.source])})</span>
          )}
          {e.source === "ai_web" && (
            <>
              {" "}
              <WebSources sources={e.sources ?? []} />
            </>
          )}
          {e.other_ranges.length > 0 && (
            <span className="muted"> (+ {e.other_ranges.join(", ")})</span>
          )}{" "}
          {e.overlap.length > 0 ? (
            <span className="overlap-text">
              —{" "}
              {e.overlap.length === e.covers.length
                ? t("you have all its issues as single issues too")
                : t("you also have #{list} as single issues", {
                    list: e.overlap_ranges
                      ? shown(e.overlap_ranges).slice(1)
                      : e.overlap.join(", #"),
                  })}
            </span>
          ) : (
            <span className="muted">
              {" "}
              — {t("no overlap with your single issues")}
            </span>
          )}
          {overlaps.length > 0 && (
            <ul className="cov-overlaps">
              {overlaps.map((o) => (
                <li
                  key={o.comic_id}
                  className={o.full ? "overlap-text" : undefined}
                >
                  {o.same ? (
                    <>
                      {t("same issues as")} {name(o)}
                    </>
                  ) : o.full ? (
                    <>
                      {t("fully contained in")} {name(o)}
                    </>
                  ) : (
                    <>
                      {t("overlaps with")} {name(o)}: {shown(o.ranges)}
                    </>
                  )}
                </li>
              ))}
            </ul>
          )}
        </>
      ) : (
        <span className="muted">
          —{" "}
          {e.status === "pending"
            ? t("contents not detected yet")
            : t("contents unknown — open it and enter the issues by hand")}
        </span>
      )}
    </li>
  );
}

/** What each TPB/omnibus of the series collects, one line per range ("Saga #1–6"). ComicVine or the AI only
 *  fill the box; "Save" stores the lists you changed (as edits: scans and OCR keep them). */
function CoverageEditor({
  editions: current,
  labels,
  onClose,
}: {
  editions: Coverage["editions"];
  labels: Record<string, string>;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const pickAi = useAiProvider();
  const aiCap = useCapability("ai");
  const cvCap = useCapability("comicvine");
  // as it was when the editor opened: the page behind reads the series again now and then
  const [editions] = useState(current);
  const [opened] = useState(() => coverageLists(editions));
  const [lists, setLists] = useState(opened);
  const typed = useRef(opened); // what the boxes hold right now, for answers that arrive later
  const setList = (comicId: number, text: string) => {
    typed.current = { ...typed.current, [comicId]: text };
    setLists(typed.current);
  };
  const [busy, setBusy] = useState<string | null>(null);

  const ask = async (
    comicId: number,
    source: "comicvine" | "ai",
    providerId?: string,
  ) => {
    const before = typed.current[comicId] ?? "";
    const provider = providerId
      ? `&provider=${encodeURIComponent(providerId)}`
      : "";
    const r = await api.post<{ labels: string[] }>(
      `/comics/${comicId}/collected/suggest?source=${source}&lang=${getLang()}${provider}`,
    );
    // written in meanwhile: the user's text stays
    if ((typed.current[comicId] ?? "") === before)
      setList(comicId, r.labels.join("\n"));
  };
  const propose = async (comicId: number, source: "comicvine" | "ai") => {
    let providerId: string | undefined;
    if (source === "ai") {
      providerId = (await pickAi()) ?? undefined;
      if (!providerId) return;
    }
    setBusy(`${comicId}:${source}`);
    try {
      await ask(comicId, source, providerId);
    } catch (err) {
      toast(
        err instanceof ApiError ? t(err.message) : t("Something went wrong"),
        "error",
      );
    } finally {
      setBusy(null);
    }
  };
  /** every edition whose box is empty, one after another (ComicVine first is cheaper; AI on request) */
  const fillEmpty = async (source: "comicvine" | "ai") => {
    let providerId: string | undefined;
    if (source === "ai") {
      providerId = (await pickAi()) ?? undefined;
      if (!providerId) return;
    }
    const isEmpty = (e: { comic_id: number }) =>
      !(typed.current[e.comic_id] ?? "").trim();
    let missed = 0;
    for (const e of editions.filter(isEmpty)) {
      if (!isEmpty(e)) continue; // filled by hand while the others were asked for
      setBusy(`${e.comic_id}:${source}`);
      try {
        await ask(e.comic_id, source, providerId);
      } catch {
        missed += 1;
      }
    }
    setBusy(null);
    if (missed)
      toast(
        t("{n} edition(s) got no proposal — fill them in by hand", {
          n: missed,
        }),
      );
  };
  const emptyCount = editions.filter(
    (e) => !(lists[e.comic_id] ?? "").trim(),
  ).length;
  const save = async () => {
    const changed = changedCoverage(opened, lists);
    if (!changed.length) return onClose();
    setBusy("save");
    const ok = await run(async () => {
      for (const c of changed)
        await api.patch(`/comics/${c.comic_id}`, { collected: c.collected });
      await qc.invalidateQueries({ queryKey: ["series-detail"] });
    }, t("Coverage saved"));
    setBusy(null);
    if (ok) onClose();
  };

  return (
    <Modal
      title={t("Edit coverage")}
      onClose={onClose}
      wide
      footer={
        <>
          <button className="btn" onClick={onClose} disabled={busy === "save"}>
            {t("Cancel")}
          </button>
          <button
            className="btn btn-primary"
            onClick={save}
            disabled={busy !== null}
          >
            {t("Save")}
          </button>
        </>
      }
    >
      <p className="muted small">
        {t(
          "Which issues each collected edition contains, one range per line (e.g. Saga #1–6). ComicVine and the AI only fill the box; nothing is saved until you press Save.",
        )}
      </p>
      {emptyCount > 1 && (
        <div className="row gap-s wrap center-v">
          <span className="small muted">
            {t("{n} empty", { n: emptyCount })}:
          </span>
          <button
            type="button"
            className="btn btn-small"
            disabled={busy !== null}
            onClick={() => fillEmpty("comicvine")}
          >
            <Download size={14} /> {t("Fill empty from ComicVine")}
          </button>
          <button
            type="button"
            className="btn btn-small"
            disabled={busy !== null}
            onClick={() => fillEmpty("ai")}
          >
            <Sparkles size={14} /> {t("Fill empty with AI")}
          </button>
        </div>
      )}
      <div className="coverage-editor">
        {editions.map((e) => (
          <div key={e.comic_id} className="field">
            <span className="field-label">
              <strong>
                {labels[String(e.comic_id)] || t("Collected edition")}
              </strong>
              {e.title && <span className="muted"> — {e.title}</span>}
            </span>
            <textarea
              rows={3}
              value={lists[e.comic_id] ?? ""}
              onChange={(ev) => setList(e.comic_id, ev.target.value)}
              placeholder={"Saga #1–6"}
            />
            <div className="row gap-s wrap">
              {cvCap.show && <button
                type="button"
                className="btn btn-small"
                disabled={busy !== null || cvCap.disabled}
                title={cvCap.hint || undefined}
                onClick={() => propose(e.comic_id, "comicvine")}
              >
                <Download size={14} />{" "}
                {busy === `${e.comic_id}:comicvine`
                  ? t("Fetching…")
                  : t("From ComicVine")}
              </button>}
              {aiCap.show && <button
                type="button"
                className="btn btn-small"
                disabled={busy !== null || aiCap.disabled}
                title={aiCap.hint || undefined}
                onClick={() => propose(e.comic_id, "ai")}
              >
                <Sparkles size={14} />{" "}
                {busy === `${e.comic_id}:ai` ? t("Writing…") : t("AI assist")}
              </button>}
            </div>
          </div>
        ))}
      </div>
    </Modal>
  );
}

/** 0.46: "Recalculate coverage": what it would read, the "redo" option, then the job (its progress in the jobs
 *  dock; the panel refreshes when it ends and shows its summary). */
function RecalcDialog({
  seriesId,
  onClose,
}: {
  seriesId: number;
  onClose: () => void;
}) {
  const run = useRun();
  const toast = useToast();
  const [redo, setRedo] = useState(false);
  const [busy, setBusy] = useState(false);
  const { data: plan } = useQuery({
    queryKey: ["coverage-recalc", seriesId],
    queryFn: () =>
      api.get<CoverageRecalcPlan>(`/series/${seriesId}/coverage/recalculate`),
  });
  const count = plan ? plan.without + (redo ? plan.with : 0) : 0;
  const start = async () => {
    setBusy(true);
    let editions = 0;
    let running = false;
    const ok = await run(async () => {
      const r = await api.post<{
        job_id: number | null;
        editions: number;
        running?: boolean;
      }>(`/series/${seriesId}/coverage/recalculate`, {
        redo,
        lang: getLang(),
      });
      editions = r.editions;
      running = !!r.running;
    });
    setBusy(false);
    if (!ok) return;
    toast(
      running
        ? t("The coverage of this series is already being recalculated.")
        : editions
          ? t("Recalculating the coverage of {n} editions…", { n: editions })
          : t("Nothing to recalculate: every edition has a list."),
    );
    onClose();
  };
  return (
    <Modal
      title={t("Recalculate coverage")}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose} disabled={busy}>
            {t("Cancel")}
          </button>
          <button
            className="btn btn-primary"
            onClick={start}
            disabled={busy || !plan || count === 0}
          >
            {busy && <LoaderCircle size={16} className="spin" />}{" "}
            {t("Recalculate")}
          </button>
        </>
      }
    >
      <div className="prose">
        <p>
          {t(
            "Reads which issues each collected edition contains: first the indicia page (OCR), then the AI with a web search, ComicVine last (only when automatic ComicVine is on). It runs in the background.",
          )}
        </p>
        {plan ? (
          <ul className="small">
            <li>
              {t("Without a list: {n}", { n: plan.without })}
            </li>
            <li>{t("With a list: {n}", { n: plan.with })}</li>
            <li>
              {t("Entered by you (never changed): {n}", { n: plan.owner })}
            </li>
          </ul>
        ) : (
          <p className="muted small">{t("Loading…")}</p>
        )}
        <label className="check">
          <input
            type="checkbox"
            checked={redo}
            onChange={(e) => setRedo(e.target.checked)}
            disabled={!plan || plan.with === 0}
          />{" "}
          {t("Also redo existing lists (never the ones you entered)")}
        </label>
        {plan && (
          <p className="small muted">
            {count
              ? t("{n} editions will be read.", { n: count })
              : t("Nothing to recalculate: every edition has a list.")}
          </p>
        )}
      </div>
    </Modal>
  );
}
