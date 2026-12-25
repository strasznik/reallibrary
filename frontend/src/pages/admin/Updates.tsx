// Admin -> Updates (moved out of pages/AdminPage.tsx in 0.90, a chunk loaded on first use): the gaps left by updates
// with their proposal review, and the folded Version history ("#history", the old /admin/history).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Sparkles } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router";
import { api, ApiError, serverText, type AuthStatus, type WebSourcesInfo } from "../../api";
import { useAiProvider } from "../../components/AiProviderChooser";
import FoldedList from "../../components/FoldedList";
import Modal, { Confirm } from "../../components/Modal";
import { useRun, useToast } from "../../components/Toast";
import { CreatorFacts } from "../../components/TagGroups";
import { inlineMarkdown } from "../../components/InlineMarkdown";
import { askAgain, DOCK_KEY } from "../../dockJobs";
import { getLang, t, useLang } from "../../i18n";
import { CREATOR_LABELS, cx } from "../../util";
import WebSources from "../../components/WebSources";
import { ISBN_CATALOGUES } from "../../isbnLookup";
import { afterSent, newWork, ticked, toggled, type Refused, type ReviewWork } from "../../proposalReview";
import type { UpdateTask } from "./shared";

/** 0.48: Version history as a folded section of Updates; opened by "#history" (the old /admin/history). Its list is
 *  asked for only when opened. */
function HistorySection() {
  const { hash } = useLocation();
  const [open, setOpen] = useState(hash === "#history");
  useEffect(() => {
    if (hash === "#history") setOpen(true);
  }, [hash]);
  return (
    <details id="history" className="panel admin-section admin-history" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="panel-title">{t("Version history")}</summary>
      {open && <VersionHistory folded />}
    </details>
  );
}

// --- version history ------------------------------------------------------------------

interface HistoryEntry {
  text: string;
  points: string[];
}

interface HistoryVersion {
  version: string;
  date: string | null;
  features: HistoryEntry[];
  fixes: HistoryEntry[];
  /** the Polish UI asked, but this version (or one of its sections) has no Polish text: shown in English */
  in_english?: boolean;
}

function HistoryList({ title, entries }: { title: string; entries: HistoryEntry[] }) {
  return (
    <div>
      <div className="strong">
        {title} <span className="muted">{entries.length}</span>
      </div>
      {entries.length ? (
        <ul className="small">
          {entries.map((e, i) => (
            <li key={i}>
              {inlineMarkdown(e.text)}
              {e.points.length > 0 && (
                <ul>
                  {e.points.map((pt, j) => (
                    <li key={j}>{inlineMarkdown(pt)}</li>
                  ))}
                </ul>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <div className="muted small">—</div>
      )}
    </div>
  );
}

/** What changed in each version (HISTORY.md), new features and fixes apart. */
function VersionHistory({ folded = false }: { folded?: boolean }) {
  const [lang] = useLang();
  // the Polish UI gets the Polish notes (HISTORY.pl.md) where a version has them
  const { data, isLoading } = useQuery({
    queryKey: ["admin-history", lang],
    queryFn: () => api.get<{ current: string; versions: HistoryVersion[] }>(`/admin/history?lang=${lang}`),
    staleTime: Infinity,
  });
  if (isLoading || !data) return <div className="page-loading" />;
  const Box = folded ? "div" : "section";
  return (
    <Box className={folded ? undefined : "panel"}>
      {folded ? (
        <p className="muted small">{t("installed: {v}", { v: data.current })}</p>
      ) : (
        <div className="panel-title">
          {t("Version history")} <span className="muted small">· {t("installed: {v}", { v: data.current })}</span>
        </div>
      )}
      {data.versions.map((v) => (
        <div key={v.version} className="history-version">
          <h3>
            {v.version === "Unreleased" ? t("Not released yet") : v.version}
            {v.date && <span className="muted small"> · {v.date}</span>}
            {v.version === data.current && <span className="fmt">{t("installed")}</span>}
            {v.in_english && <span className="muted small"> {t("(in English)")}</span>}
          </h3>
          <div className="history-cols">
            <HistoryList title={t("Features")} entries={v.features} />
            <HistoryList title={t("Fixes")} entries={v.fixes} />
          </div>
        </div>
      ))}
    </Box>
  );
}

type ProposalKind = "creators" | "description";

/** Data a new version can fill in for comics imported earlier: nothing runs until the admin asks, and what the
 * jobs find waits for review before it reaches the comics. */
function UpdateTasks() {
  const qc = useQueryClient();
  const run = useRun();
  const pickAi = useAiProvider();
  const [review, setReview] = useState<ProposalKind | null>(null);
  // kept here, so closing the review does not lose a text or a choice
  const [work, setWork] = useState<Record<ProposalKind, ReviewWork<ProposalDraft>>>({ creators: newWork(), description: newWork() });
  const { data: tasks } = useQuery({
    queryKey: ["upgrades"],
    queryFn: () => api.get<UpdateTask[]>("/admin/upgrades"),
    refetchInterval: (q) => askAgain(qc.getQueryData(DOCK_KEY), ["apply_proposals", ...(q.state.data ?? []).map((x) => x.job)], 10_000),
  });
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["upgrades"] });
    qc.invalidateQueries({ queryKey: ["descriptions"] });
    qc.invalidateQueries({ queryKey: ["auth"] });
  };
  if (!tasks) return <div className="page-loading" />;
  const open = tasks.filter((x) => x.count > 0 || x.proposals > 0 || !!x.ai_count);
  return (
    <div className="settings">
      <section className="panel">
        <div className="panel-title">{t("Gaps after an update")}</div>
        <p className="muted small">
          {t("A new version can use data that comics imported earlier do not have yet. Fill it in here when you like; nothing else about the comics changes.")}
        </p>
        {!open.length && <p className="strong">{t("Nothing to fill in.")}</p>}
        <FoldedList id="update-tasks" count={open.length}>
          {open.map((task) => (
            <div key={task.key} className={cx("update-task", task.dismissed && !task.proposals && "dismissed")}>
              <div className="grow">
                <div className="strong">
                  {t(task.title)} {task.count > 0 && <span className="badge-dot">{task.count}</span>}
                </div>
                <p className="muted small">{t(task.why)}</p>
                {task.blocked && task.count > 0 && <p className="warn-text small">{t(task.blocked)}</p>}
                {task.proposals > 0 && <ProposalsWaiting n={task.proposals} onReview={() => setReview(task.key as ProposalKind)} />}
              </div>
              {(task.count > 0 || !!task.ai_count) && (
                <div className="row gap-s wrap">
                  {task.review && (
                    <Link className="btn btn-small btn-primary" to={task.review}>
                      {t("Review")}
                    </Link>
                  )}
                  {task.count > 0 && !task.review && (
                    <button
                      className="btn btn-small"
                      disabled={!!task.blocked}
                      onClick={() => run(() => api.post(`/admin/upgrades/${task.key}/run`), t("Looking up — progress in the jobs panel")).then(() => setTimeout(refresh, 3000))}
                    >
                      {t("Fill in")}
                    </button>
                  )}
                  {!!task.ai_count && (
                    <button
                      className="btn btn-primary btn-small"
                      title={t("One AI call per comic; also for comics ComicVine could not help with. You review the results.")}
                      onClick={async () => {
                        const provider = await pickAi();
                        if (!provider) return;
                        await run(
                          () => api.post(`/admin/upgrades/${task.key}/run?source=ai&provider=${encodeURIComponent(provider)}`),
                          t("The AI is looking — progress in the jobs panel"),
                        );
                        setTimeout(refresh, 3000);
                      }}
                    >
                      <Sparkles size={14} /> {t("Fill in with AI ({n})", { n: task.ai_count })}
                    </button>
                  )}
                  {!task.dismissed && (
                    <button className="btn btn-small" onClick={() => run(() => api.post(`/admin/upgrades/${task.key}/dismiss`)).then(refresh)} title={t("Stop the notice; the task stays here")}>
                      {t("Hide notice")}
                    </button>
                  )}
                </div>
              )}
            </div>
          ))}
        </FoldedList>
      </section>
      <DescriptionsPanel onReview={() => setReview("description")} />
      {/* 0.74: "Duplicate tags" (AI) is in Tools -> Tidying up */}
      {review && (
        <ProposalReview
          kind={review}
          work={work[review]}
          onWork={(change) => setWork((all) => ({ ...all, [review]: change(all[review]) }))}
          onClose={() => setReview(null)}
          onChanged={refresh}
        />
      )}
    </div>
  );
}

function ProposalsWaiting({ n, onReview }: { n: number; onReview: () => void }) {
  return (
    <div className="row gap-s wrap center-v proposals-waiting">
      <span className="strong small">{t("{n} proposals waiting for review", { n })}</span>
      <button className="btn btn-small btn-primary" onClick={onReview}>
        {t("Review")}
      </button>
    </div>
  );
}

interface DescriptionsReport {
  empty: number;
  short: number;
  locked: number;
  dump_skipped: number;
  comicvine_possible: number;
  comicvine_empty: number;
  comicvine_short: number;
  total_candidates: number;
  min_words: number;
  proposals: number;
}

/** "Fill in all empty and one-line descriptions": an explicit admin action; what is found waits for review. */
function DescriptionsPanel({ onReview }: { onReview: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const pickAi = useAiProvider();
  const [minWords, setMinWords] = useState(7);
  const [include, setInclude] = useState({ empty: true, short: true });
  const [asking, setAsking] = useState<{ source: "comicvine" | "ai"; provider?: string; n: number } | null>(null);
  const { data } = useQuery({
    queryKey: ["descriptions", minWords],
    queryFn: () => api.get<DescriptionsReport>(`/admin/descriptions?min_words=${minWords}`),
    refetchInterval: () => askAgain(qc.getQueryData(DOCK_KEY), ["apply_proposals", "fill_descriptions"], 15_000),
  });
  if (!data) return null;
  const chosen = (["empty", "short"] as const).filter((k) => include[k]);
  const forAi = chosen.reduce((n, k) => n + data[k], 0);
  const forCv = chosen.reduce((n, k) => n + data[k === "empty" ? "comicvine_empty" : "comicvine_short"], 0);
  const start = async (source: "comicvine" | "ai") => {
    if (source === "comicvine") return setAsking({ source, n: forCv });
    const provider = await pickAi(); // several providers: ask which one first
    if (provider) setAsking({ source, provider, n: forAi });
  };
  const fill = async () => {
    if (!asking) return;
    await api.post("/admin/descriptions/fill", { source: asking.source, provider: asking.provider, min_words: minWords, include: chosen, lang: getLang() });
    toast(t("Looking up — progress in the jobs panel"), "success");
    setTimeout(() => qc.invalidateQueries({ queryKey: ["descriptions"] }), 4000);
  };
  return (
    <section className="panel">
      <div className="panel-title">{t("Comic descriptions")}</div>
      <p className="small">
        {t("{empty} comics have no description, {short} have one shorter than a line (under {n} words).", {
          empty: data.empty,
          short: data.short,
          n: data.min_words,
        })}
      </p>
      <p className="muted small">
        {data.locked > 0 && <>{t("{locked} written by hand are left alone.", { locked: data.locked })} </>}
        {t("Only library comics: the Dump gets descriptions when you accept its files. What is found waits here for your review; nothing is saved before you apply it.")}
      </p>
      <div className="row wrap center-v descriptions-options">
        <label className="row gap-s center-v small">
          <input type="checkbox" checked={include.empty} onChange={(e) => setInclude({ ...include, empty: e.target.checked })} /> {t("empty")}
        </label>
        <label className="row gap-s center-v small">
          <input type="checkbox" checked={include.short} onChange={(e) => setInclude({ ...include, short: e.target.checked })} /> {t("shorter than a line")}
        </label>
        <label className="row gap-s center-v small">
          {t("under")}
          <input
            className="num-input"
            inputMode="numeric"
            defaultValue={minWords}
            aria-label={t("Words in one line")}
            onBlur={(e) => {
              const n = Math.trunc(Number(e.target.value));
              if (Number.isFinite(n) && n >= 1 && n <= 100) setMinWords(n);
              else e.target.value = String(minWords);
            }}
          />
          {t("words")}
        </label>
      </div>
      <div className="descriptions-actions">
        <div>
          <button className="btn btn-primary btn-small" disabled={!forCv} onClick={() => start("comicvine")}>
            <Download size={14} /> {t("Fill in from ComicVine")} ({forCv})
          </button>
          <p className="muted small">{t("Only comics matched to a ComicVine issue; series without issue text stay empty.")}</p>
        </div>
        <div>
          <button className="btn btn-small" disabled={!forAi} onClick={() => start("ai")}>
            <Sparkles size={14} /> {t("Fill in with AI")} ({forAi})
          </button>
          <p className="muted small">{t("One AI call per comic; when several AI providers are set up, you choose which one.")}</p>
        </div>
      </div>
      {data.proposals > 0 && <ProposalsWaiting n={data.proposals} onReview={onReview} />}
      {asking && (
        <Confirm
          title={asking.source === "ai" ? t("Fill in descriptions with AI?") : t("Fill in descriptions from ComicVine?")}
          text={
            asking.source === "ai"
              ? t("The AI writes a description for {n} comics, one call per comic (API usage is billed by the provider). The texts wait for your review in this tab.", { n: asking.n })
              : t("Descriptions of {n} comics are looked up on their ComicVine issues (about 200 requests per hour). The texts wait for your review in this tab.", { n: asking.n })
          }
          confirmLabel="Look up"
          onConfirm={fill}
          onClose={() => setAsking(null)}
        />
      )}
    </section>
  );
}

interface ProposalRow {
  id: number;
  kind: ProposalKind;
  comic_id: number;
  file_name: string;
  series: string;
  number: string | null;
  source: string;
  payload: { text?: string } & Record<string, unknown>;
  current: string | Record<string, string[]> | null;
  /** the admin already saved their own version of it */
  edited?: boolean;
  created_at: string;
}

const REVIEW_STEP = 50;
const proposalName = (r: ProposalRow) => `${r.series || r.file_name}${r.number ? ` #${r.number}` : ""}`;

/** A proposal being edited: the description text, or the names per role as typed ("A, B"). */
type ProposalDraft = string | Record<string, string>;

function toDraft(kind: ProposalKind, payload: Record<string, unknown>): ProposalDraft {
  if (kind === "description") return String(payload.text ?? "");
  return Object.fromEntries(Object.entries(payload).map(([role, names]) => [role, (names as string[]).join(", ")]));
}

function toPayload(kind: ProposalKind, draft: ProposalDraft): Record<string, unknown> {
  if (kind === "description") return { text: draft as string };
  return Object.fromEntries(
    Object.entries(draft as Record<string, string>).map(([role, v]) => [role, v.split(",").map((x) => x.trim()).filter(Boolean)]),
  );
}

/** Edit a proposal before applying it, or ask the AI to correct it (with an optional instruction). */
function ProposalEditor({
  row,
  draft,
  waiting,
  onChange,
}: {
  row: ProposalRow;
  draft: ProposalDraft;
  /** the AI writes this one now: its answer would replace what is typed meanwhile */
  waiting: boolean;
  onChange: (d: ProposalDraft) => void;
}) {
  if (row.kind === "description") {
    return <textarea rows={5} value={draft as string} readOnly={waiting} onChange={(e) => onChange(e.target.value)} />;
  }
  const names = draft as Record<string, string>;
  const roles = Object.keys(CREATOR_LABELS).filter((r) => r in names || r === "writer" || r === "artist");
  return (
    <div className="proposal-creators">
      {roles.map((role) => (
        <label key={role} className="field">
          <span>{t(CREATOR_LABELS[role])}</span>
          <NamesField value={names[role] ?? ""} readOnly={waiting} onChange={(v) => onChange({ ...names, [role]: v })} />
        </label>
      ))}
    </div>
  );
}

/** A comma-separated list of names that grows to show every name (a long run lists a dozen writers). */
function NamesField({ value, readOnly, onChange }: { value: string; readOnly: boolean; onChange: (v: string) => void }) {
  const ref = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight + el.offsetHeight - el.clientHeight}px`;
  }, [value]);
  return (
    <textarea
      ref={ref}
      rows={1}
      className="names-field"
      value={value}
      readOnly={readOnly}
      onChange={(e) => onChange(e.target.value.replace(/\n/g, " "))}
      onKeyDown={(e) => e.key === "Enter" && e.preventDefault()}
      placeholder={t("Names, comma separated")}
    />
  );
}

/** Everything a bulk job found, one row per comic, all ticked: apply the ticked rows or reject them. */
function ProposalReview({
  kind,
  work,
  onWork,
  onClose,
  onChanged,
}: {
  kind: ProposalKind;
  work: ReviewWork<ProposalDraft>;
  onWork: (change: (work: ReviewWork<ProposalDraft>) => ReviewWork<ProposalDraft>) => void;
  onClose: () => void;
  onChanged: () => void;
}) {
  const run = useRun();
  const toast = useToast();
  const qc = useQueryClient();
  const { data: rows } = useQuery({ queryKey: ["proposals", kind], queryFn: () => api.get<ProposalRow[]>(`/admin/proposals?kind=${kind}`) });
  const { unticked, drafts, instructions } = work;
  const setDraft = (id: number, d: ProposalDraft) => onWork((w) => ({ ...w, drafts: { ...w.drafts, [id]: d } }));
  const [shown, setShown] = useState(REVIEW_STEP);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState<{ name: string; reason: string }[]>([]);
  const [aiBusy, setAiBusy] = useState<number | null>(null);
  const pickAi = useAiProvider();
  const askAi = async (r: ProposalRow) => {
    const provider = await pickAi();
    if (!provider) return;
    setAiBusy(r.id);
    await run(async () => {
      const draft = drafts[r.id] ?? toDraft(r.kind, r.payload);
      const res = await api.post<{ payload: Record<string, unknown> }>(`/admin/proposals/${r.id}/ai`, {
        instruction: instructions[r.id] || null,
        draft: toPayload(r.kind, draft),
        provider,
        lang: getLang(),
      });
      setDraft(r.id, toDraft(r.kind, res.payload));
    });
    setAiBusy(null);
  };
  const selected = ticked(rows ?? [], work);
  const act = async (action: "apply" | "reject") => {
    setBusy(true);
    let left = 0;
    let queued = false;
    const notWritten: Refused[] = [];
    const ok = await run(async () => {
      if (action === "apply") {
        // your versions first: they are applied as hand edits
        for (const r of (rows ?? []).filter((r) => selected.includes(r.id) && r.id in drafts)) {
          try {
            await api.patch(`/admin/proposals/${r.id}`, { payload: toPayload(r.kind, drafts[r.id]) });
          } catch (err) {
            if (!(err instanceof ApiError && err.status === 404)) throw err;
            notWritten.push({ id: r.id, reason: err.message }); // decided elsewhere: no reason to stop the others
          }
        }
      }
      const res = await api.post<{ applied?: number; skipped?: number; refused?: Refused[]; rejected?: number; job_id?: number; queued?: number }>(
        `/admin/proposals/${action}`,
        { ids: selected.filter((id) => !notWritten.some((x) => x.id === id)) },
      );
      notWritten.push(...(res.refused ?? []));
      left = (rows?.length ?? 0) - selected.length;
      if (res.job_id) {
        // many rows: the server writes them in a job (one sidecar per comic on the library disk)
        queued = true;
        toast(t("Applying {n} proposals — progress in the jobs panel", { n: res.queued ?? selected.length }), "success");
      } else if (action === "apply")
        toast(
          notWritten.length ? t("Applied {n}; {m} not written", { n: res.applied ?? 0, m: notWritten.length }) : t("Applied {n}", { n: res.applied ?? 0 }),
          "success",
        );
      else toast(t("Rejected {n}", { n: res.rejected ?? 0 }), "success");
    });
    setBusy(false);
    if (!ok) return; // nothing is lost: the ticks and the texts stay for another try
    onWork((w) => afterSent(w, selected));
    const names = new Map(rows?.map((r) => [r.id, proposalName(r)]));
    setRefused(notWritten.map((x) => ({ name: names.get(x.id) ?? String(x.id), reason: serverText(x.reason) })));
    if (queued) {
      // the Updates panel polls its counts too, so they follow the job when it takes longer
      setTimeout(() => {
        qc.invalidateQueries({ queryKey: ["proposals", kind] });
        onChanged();
      }, 3000);
      if (!notWritten.length) onClose();
      return;
    }
    qc.invalidateQueries({ queryKey: ["proposals", kind] });
    onChanged();
    if (!left && !notWritten.length) onClose();
  };
  const title = kind === "description" ? t("Review descriptions") : t("Review writers and artists");
  return (
    <Modal
      title={title}
      onClose={onClose}
      wide
      footer={
        <>
          <button className="btn btn-danger-ghost" disabled={busy || !selected.length} onClick={() => act("reject")}>
            {t("Reject selected")}
          </button>
          <button className="btn btn-primary" disabled={busy || !selected.length} onClick={() => act("apply")}>
            {t("Apply {n}", { n: selected.length })}
          </button>
        </>
      }
    >
      {refused.length > 0 && (
        <div className="alert alert-warn small" role="status">
          <div className="strong">{t("Not written:")}</div>
          <ul>
            {refused.map((x, i) => (
              <li key={i}>
                {x.name}: {x.reason}
              </li>
            ))}
          </ul>
        </div>
      )}
      {!rows ? (
        <div className="page-loading" />
      ) : !rows.length ? (
        <p className="muted">{t("Nothing waits for review.")}</p>
      ) : (
        <>
          <div className="row gap-s wrap center-v mb">
            <span className="small muted">{t("{n} of {total} selected", { n: selected.length, total: rows.length })}</span>
            <button className="btn btn-small" onClick={() => onWork((w) => ({ ...w, unticked: [] }))}>
              {t("Select all")}
            </button>
            <button className="btn btn-small" onClick={() => onWork((w) => ({ ...w, unticked: rows.map((r) => r.id) }))}>
              {t("Select none")}
            </button>
          </div>
          <ul className="proposal-list">
            {rows.slice(0, shown).map((r) => (
              <li key={r.id}>
                <label className="proposal-row">
                  <input type="checkbox" checked={!unticked.includes(r.id)} onChange={() => onWork((w) => toggled(w, r.id))} />
                  <div className="grow">
                    <div className="strong">{proposalName(r)}</div>
                    <div className="muted small break">
                      {r.file_name} · {r.source === "comicvine" ? "ComicVine" : r.source.startsWith("isbn:") ? ISBN_CATALOGUES[r.source.slice(5)] ?? "ISBN" : t("AI")}
                      {(r.edited || r.id in drafts) && <span className="fmt">{t("your version")}</span>}
                    </div>
                    {r.id in drafts ? null : r.kind === "description" ? (
                      <>
                        <p className="proposal-text">{r.payload.text}</p>
                        {!!r.payload._web && <WebSources web={r.payload._web as WebSourcesInfo} />}
                        {typeof r.current === "string" && r.current.trim() && (
                          <p className="muted small">
                            {t("Now")}: {r.current}
                          </p>
                        )}
                      </>
                    ) : (
                      <CreatorFacts creators={r.payload as Record<string, string[]>} />
                    )}
                  </div>
                </label>
                <div className="proposal-edit">
                  {r.id in drafts && (
                    <ProposalEditor row={r} draft={drafts[r.id]} waiting={aiBusy === r.id} onChange={(d) => setDraft(r.id, d)} />
                  )}
                  <div className="row gap-s wrap center-v">
                    {!(r.id in drafts) && (
                      <button type="button" className="btn btn-small" onClick={() => setDraft(r.id, toDraft(r.kind, r.payload))}>
                        {t("Edit")}
                      </button>
                    )}
                    <input
                      className="grow"
                      value={instructions[r.id] ?? ""}
                      onChange={(e) => onWork((w) => ({ ...w, instructions: { ...w.instructions, [r.id]: e.target.value } }))}
                      placeholder={r.kind === "description" ? t("For the AI, e.g. longer, mention the artist") : t("For the AI, e.g. only the main writer and artist")}
                    />
                    <button type="button" className="btn btn-small" disabled={aiBusy !== null} onClick={() => askAi(r)}>
                      <Sparkles size={14} /> {aiBusy === r.id ? t("Writing…") : t("Ask the AI")}
                    </button>
                    {r.id in drafts && (
                      <button
                        type="button"
                        className="btn btn-small btn-ghost"
                        onClick={() =>
                          onWork((w) => {
                            const { [r.id]: _, ...rest } = w.drafts;
                            return { ...w, drafts: rest };
                          })
                        }
                      >
                        {t("Undo changes")}
                      </button>
                    )}
                  </div>
                </div>
              </li>
            ))}
          </ul>
          {rows.length > shown && (
            <button className="btn btn-small" onClick={() => setShown(shown + REVIEW_STEP)}>
              {t("Show {n} more", { n: Math.min(REVIEW_STEP, rows.length - shown) })}
            </button>
          )}
        </>
      )}
    </Modal>
  );
}

/** /admin/updates: the gaps left by updates, then the folded Version history ("#history"). */
/** 1.3: the newer release the daily check found (setting update_check), with its release notes. */
function NewVersion() {
  const { data } = useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status"), staleTime: 60_000 });
  const nv = data?.new_version;
  if (!nv) return null;
  return (
    <section className="panel admin-section">
      <div className="panel-title">{t("A new version is available")}</div>
      <p>
        {t("RealLibrary {v} is available (this is {current}).", { v: nv.version, current: data.version })}{" "}
        <a href={nv.url} target="_blank" rel="noreferrer">{t("Release notes")}</a>
      </p>
    </section>
  );
}

export default function UpdatesSection() {
  return (
    <>
      <NewVersion />
      <UpdateTasks />
      <HistorySection />
    </>
  );
}
