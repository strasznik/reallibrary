// "Corrections" (Admin -> Tools): values stored by an older rule of the app that today's rules read differently (backend
// services/corrections.py). One section per kind of correction, its rows folded; nothing changes until they are applied,
// every run can be undone, "Leave it" keeps a row away for good. Texts and ticks: ../corrections.ts.
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, EyeOff, Lock, RefreshCw, RotateCcw, Wrench } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { Link, useLocation } from "react-router";
import { api, serverText, type Format } from "../api";
import {
  ALL, applied, AS_PROPOSED, changes, dropped, fieldLabel, isTicked, NONE, onNewList, PAGE_OF, selection, ticked, toggle,
  type CorrectionKind, type CorrectionRow, type CorrectionRun, type Overview, type Ticks, type Words,
} from "../corrections";
import { t } from "../i18n";
import { refreshLikeJob } from "../jobRefresh";
import { CREATOR_LABELS, cx, dateTime, formatLabel, languageLabel } from "../util";
import FoldedList from "./FoldedList";
import SelectAll from "./SelectAll";
import { useRun, useToast } from "./Toast";
import { useLog } from "./useLog";

const URL = "/admin/corrections";
const PAGE = 50;
const NOTES_SHOWN = 20;
const WORDS: Words = {
  t: (text) => t(text),
  role: (key) => t(CREATOR_LABELS[key] ?? key),
  format: (key) => formatLabel(key as Format),
  language: languageLabel,
};

interface Page { total: number; items: CorrectionRow[] }
type Result = { run_id: number; done: number; skipped: { label: string; reason: string }[] } | { job_id: number; queued: number };

const when = (at: string) => dateTime(at.endsWith("Z") ? at : `${at}Z`);

/** What was changed besides this panel, and what the toast says about it. */
function useAfter() {
  const qc = useQueryClient();
  const toast = useToast();
  return {
    refresh: () => {
      refreshLikeJob(qc, "corrections_apply");
      qc.invalidateQueries({ queryKey: ["auth"] }); // the notice above the pages counts them
    },
    say: (res: Result, done: (n: number) => string) => {
      if ("job_id" in res) return toast(t("Runs as a job: progress in the jobs panel"), "info");
      const left = res.skipped.length
        ? ` ${t("Left out: {n} ({reason})", { n: res.skipped.length, reason: serverText(res.skipped[0].reason) })}` : "";
      toast(done(res.done) + left, !left ? "success" : res.done ? "info" : "error");
    },
  };
}

function Rows({ url, name, children }: { url: string; name: string; children: (row: CorrectionRow) => ReactNode }) {
  const query = useInfiniteQuery({
    queryKey: ["corrections", "rows", name],
    queryFn: ({ pageParam }) => api.get<Page>(`${url}${url.includes("?") ? "&" : "?"}offset=${pageParam}&limit=${PAGE}`),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const n = pages.reduce((sum, p) => sum + p.items.length, 0);
      return last.items.length && n < last.total ? n : undefined;
    },
  });
  const rows = query.data?.pages.flatMap((p) => p.items) ?? [];
  if (query.isLoading) return <div className="page-loading" />;
  if (query.error) return <div className="alert alert-error small">{query.error.message}</div>;
  return (
    <>
      <ul className="correction-rows">{rows.map(children)}</ul>
      {query.hasNextPage && (
        <button className="btn btn-small" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
          {t("Show more ({n} of {total})", { n: rows.length, total: query.data!.pages[0].total })}
        </button>
      )}
    </>
  );
}

function Row({ row, tick, onTick, action }: { row: CorrectionRow; tick?: boolean; onTick?: () => void; action?: ReactNode }) {
  return (
    <li className={cx("correction-row", row.status === "undone" && "muted")} data-testid="correction-row">
      {onTick && <input type="checkbox" checked={!!tick} onChange={onTick} aria-label={t("Apply this correction: {name}", { name: row.label })} />}
      <div className="correction-what">
        <Link className="strong" to={`${PAGE_OF[row.entity]}/${row.entity_id}`}>{row.label || `#${row.entity_id}`}</Link>
        {changes(row, WORDS).map((c) => (
          <div key={c.field} className="correction-change">
            <span className="muted">{fieldLabel(c.field, WORDS.t)}: </span>
            {c.old ? <del>{c.old}</del> : <span className="muted">({t("empty")})</span>}
            {" → "}
            {c.new ? <ins>{c.new}</ins> : <span className="muted">({t("empty")})</span>}
            {c.same > 0 && <span className="muted small"> {t("({n} more stay)", { n: c.same })}</span>}
          </div>
        ))}
        {row.reason && <div className="muted small">{serverText(row.reason)}</div>}
        {!!row.locked.length && (
          <div className="small correction-locked">
            <Lock size={12} aria-hidden /> {t("You set this yourself: {fields}. Tick it only if the new value is right.", { fields: row.locked.map((f) => fieldLabel(f, WORDS.t)).join(", ") })}
          </div>
        )}
      </div>
      {action}
    </li>
  );
}

/** "Select all", "Tick the certain ones", "Select none": of one kind, or of every list. */
function TickButtons({ count, sure, disabled, onPick }: { count: number; sure: number; disabled: boolean; onPick: (ticks: Ticks) => void }) {
  return (
    <SelectAll count={count} disabled={disabled} onAll={() => onPick(ALL)} onNone={() => onPick(NONE)}>
      {sure > 0 && sure < count && (
        <button type="button" className="btn btn-small" disabled={disabled} onClick={() => onPick(AS_PROPOSED)}>
          {t("Tick the certain ones ({n})", { n: sure })}
        </button>
      )}
    </SelectAll>
  );
}

function KindSection({ kind, ticks, setTicks, busy }: {
  kind: CorrectionKind;
  ticks: Ticks;
  setTicks: (change: (x: Ticks) => Ticks) => void;
  busy: boolean;
}) {
  const [sending, setSending] = useState(false);
  const [showLeft, setShowLeft] = useState(false);
  const run = useRun();
  const { refresh, say } = useAfter();
  const off = busy || sending;
  const n = ticked(ticks, kind);
  const send = async (work: () => Promise<unknown>, after?: (x: Ticks) => Ticks) => {
    setSending(true);
    if ((await run(work)) && after) setTicks(after);
    setSending(false);
    refresh();
  };
  const apply = () =>
    send(async () => say(await api.post<Result>(`${URL}/apply`, selection(ticks, kind)), (done) => t("Corrections applied: {n}.", { n: done })), applied);
  const leave = (body: object, after: (x: Ticks) => Ticks) => send(() => api.post(`${URL}/leave`, { kind: kind.key, ...body }), after);
  return (
    <section className="correction-kind" data-testid={`corrections-${kind.key}`}>
      <h3>{t(kind.label)} {kind.count > 0 && <span className="badge-dot">{kind.count}</span>}</h3>
      <p className="muted small">{t(kind.hint)}</p>
      {kind.error && (
        <p className="warn-text small">{t("Looking for these corrections failed; the list below is the last good one: {reason}", { reason: kind.error })}</p>
      )}
      {kind.count > 0 && (
        <>
          <div className="row gap-s wrap correction-actions">
            <button className="btn btn-small btn-primary" disabled={off || !n} onClick={apply} data-testid="corrections-apply">
              <Check size={14} /> {t("Apply selected ({n})", { n })}
            </button>
            <TickButtons count={kind.count} sure={kind.sure} disabled={off} onPick={(x) => setTicks(() => x)} />
            <button
              className="btn btn-small"
              disabled={off}
              onClick={() => {
                if (window.confirm(t("Leave all {n} values of this list as they are? They are not offered again until the app would propose another value.", { n: kind.count })))
                  void leave({ every: true, up_to: kind.newest }, () => AS_PROPOSED);
              }}
            >
              <EyeOff size={14} /> {t("Leave all")}
            </button>
          </div>
          {ticks.base === "all" && kind.locked > 0 && (
            <p className="small correction-locked">
              <Lock size={12} aria-hidden /> {t("Also selected: values you set yourself ({n}).", { n: kind.locked })}
            </p>
          )}
          <FoldedList id={`corrections-${kind.key}`} count={kind.count}>
            <Rows url={`${URL}/items?kind=${encodeURIComponent(kind.key)}`} name={`${kind.key}-open`}>
              {(row) => (
                <Row
                  key={row.id}
                  row={row}
                  tick={isTicked(ticks, row)}
                  onTick={() => setTicks((x) => toggle(x, row))}
                  action={
                    <button className="btn btn-small btn-ghost" disabled={off} onClick={() => leave({ ids: [row.id] }, (x) => dropped(x, row.id))} data-testid="corrections-leave">
                      {t("Leave it")}
                    </button>
                  }
                />
              )}
            </Rows>
          </FoldedList>
        </>
      )}
      {kind.left > 0 && (
        <button className="btn btn-small btn-ghost" aria-expanded={showLeft} onClick={() => setShowLeft(!showLeft)}>
          <EyeOff size={14} /> {t("Left as they are: {n}", { n: kind.left })}
        </button>
      )}
      {showLeft && kind.left > 0 && (
        <FoldedList count={kind.left} defaultOpen>
          <Rows url={`${URL}/items?kind=${encodeURIComponent(kind.key)}&state=left`} name={`${kind.key}-left`}>
            {(row) => (
              <Row
                key={row.id}
                row={row}
                action={
                  <button className="btn btn-small btn-ghost" disabled={off} onClick={() => send(() => api.post(`${URL}/offer-again`, { ids: [row.id] }))}>
                    {t("Offer again")}
                  </button>
                }
              />
            )}
          </Rows>
        </FoldedList>
      )}
    </section>
  );
}

function RunRow({ run: r, busy }: { run: CorrectionRun; busy: boolean }) {
  const [open, setOpen] = useState(false);
  const [sending, setSending] = useState(false);
  const run = useRun();
  const { refresh, say } = useAfter();
  const off = busy || sending;
  const undo = async (url: string) => {
    setSending(true);
    await run(async () => say(await api.post<Result>(url), (done) => t("Corrections undone: {n}.", { n: done })));
    setSending(false);
    refresh();
  };
  const n = r.applied + r.undone;
  return (
    <li data-testid="corrections-run">
      <div className="row gap-s wrap center-v">
        <span className="strong">{t(r.label)}</span>
        <span className="muted small">
          {[t("applied: {n}", { n: r.applied }), r.undone && t("undone: {n}", { n: r.undone }), r.notes.length && t("left out: {n}", { n: r.notes.length }), when(r.at), r.by].filter(Boolean).join(" · ")}
        </span>
        <button className="btn btn-small btn-ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? t("Hide") : t("Show")}
        </button>
        {r.applied > 0 && (
          <button className="btn btn-small btn-ghost" disabled={off} onClick={() => undo(`${URL}/runs/${r.id}/undo`)} data-testid="corrections-undo-run">
            <RotateCcw size={14} /> {t("Undo")}
          </button>
        )}
      </div>
      {open && n > 0 && (
        <FoldedList count={n} defaultOpen>
          <Rows url={`${URL}/runs/${r.id}`} name={`run-${r.id}`}>
            {(row) => (
              <Row
                key={row.id}
                row={row}
                action={row.status === "applied"
                  ? (
                    <button className="btn btn-small btn-ghost" disabled={off} onClick={() => undo(`${URL}/${row.id}/undo`)}>
                      <RotateCcw size={14} /> {t("Undo")}
                    </button>
                  ) : <span className="muted small">{t("undone")}</span>}
              />
            )}
          </Rows>
        </FoldedList>
      )}
      {open && r.notes.length > 0 && (
        <ul className="correction-notes small">
          {r.notes.slice(-NOTES_SHOWN).map((x, i) => (
            <li key={i}>{x.label ? `${x.label}: ` : ""}{serverText(x.reason)}{x.undo ? ` (${t("Undo")})` : ""}</li>
          ))}
          {r.notes.length > NOTES_SHOWN && <li className="muted">{t("and {n} more", { n: r.notes.length - NOTES_SHOWN })}</li>}
        </ul>
      )}
    </li>
  );
}

export default function Corrections() {
  const { hash } = useLocation();
  const [open, setOpen] = useState(false);
  const run = useRun();
  const qc = useQueryClient();
  const { data, error } = useQuery({
    queryKey: ["corrections"],
    queryFn: () => api.get<Overview>(URL),
    refetchInterval: (q) => (q.state.data?.scanning || q.state.data?.writing ? 3000 : false),
  });
  useEffect(() => {
    if (hash === "#corrections") setOpen(true); // the notice after an update and the settings search lead here
  }, [hash]);
  const runs = useLog<CorrectionRun>({ queryKey: ["corrections", "runs"], url: `${URL}/runs` });
  const total = data?.kinds.reduce((sum, k) => sum + k.count, 0) ?? 0;
  const shown = data?.kinds.filter((k) => k.count || k.left || k.error) ?? [];
  const waiting = shown.filter((k) => k.count > 0);
  const locked = !!data && (data.writing || data.scanning);
  // the ticks of every kind (one missing here is as proposed)
  const [ticks, setTicks] = useState<Record<string, Ticks>>({});
  const at = data?.at ?? null;
  useEffect(() => setTicks((all) => Object.fromEntries(Object.entries(all).map(([key, x]) => [key, onNewList(x)]))), [at]);
  return (
    <details id="corrections" className="panel admin-section" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="panel-title">
        <Wrench size={16} /> {t("Corrections")} {total > 0 && <span className="badge-dot">{total}</span>}
      </summary>
      <p className="muted small">
        {t("When the app learns to read something better, what it stored earlier keeps the old value. Here is what today's version would store instead. Nothing changes until you apply it, no file is touched, and every correction can be undone.")}
      </p>
      {error && <div className="alert alert-error small">{error.message}</div>}
      <div className="row gap-s wrap center-v">
        <button
          className="btn btn-small"
          disabled={!data || data.scanning}
          onClick={() => run(() => api.post(`${URL}/run`)).then(() => qc.invalidateQueries({ queryKey: ["corrections"] }))}
        >
          <RefreshCw size={14} /> {data?.at ? t("Look again") : t("Look for corrections")}
        </button>
        {(data?.scanning || data?.writing) && <span className="muted small">{t("Working…")}</span>}
        {data?.at && <span className="muted small">{t("List made: {when}", { when: when(data.at) })}</span>}
      </div>
      {data?.at && !total && !data.scanning && <p className="strong">{t("Nothing to correct.")}</p>}
      {waiting.length > 1 && (
        <div className="row gap-s wrap center-v mt correction-actions" data-testid="corrections-every-list">
          <span className="small strong">{t("In every list:")}</span>
          <TickButtons
            count={total}
            sure={waiting.reduce((sum, k) => sum + k.sure, 0)}
            disabled={locked}
            onPick={(x) => setTicks(Object.fromEntries(waiting.map((k) => [k.key, x])))}
          />
        </div>
      )}
      {shown.map((k) => (
        <KindSection
          key={k.key}
          kind={k}
          ticks={ticks[k.key] ?? AS_PROPOSED}
          setTicks={(change) => setTicks((all) => ({ ...all, [k.key]: change(all[k.key] ?? AS_PROPOSED) }))}
          busy={locked}
        />
      ))}
      {runs.total > 0 && (
        <>
          <div className="panel-subtitle small strong">{t("Last runs")}</div>
          <FoldedList id="corrections-runs" count={runs.total}>
            <ul className="correction-runs">
              {runs.rows.map((r) => <RunRow key={r.id} run={r} busy={!!data?.writing} />)}
            </ul>
            {runs.foot}
          </FoldedList>
        </>
      )}
    </details>
  );
}
