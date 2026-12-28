import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ListOrdered, LoaderCircle, Lock, LockOpen, Map as MapIcon, Plus, RefreshCw, Search, Sparkles, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, Navigate, useNavigate, useParams, useSearchParams } from "react-router";
import { api, serverText, type ComicSummary, type PlanTieIns, type Job, type PlanCandidates, type PlanUniverse, type ReadingPlanBrief, type ReadingPlanDetail } from "../api";

/** "added 2, removed 1, moved 3" of the last recalculation */
const diffText = (p: ReadingPlanBrief) =>
  p.updated_at && p.last_diff
    ? t("Recalculated {date}: added {added}, removed {removed}, moved {moved}", {
        date: dateTime(p.updated_at),
        added: p.last_diff.added,
        removed: p.last_diff.removed,
        moved: p.last_diff.moved,
      })
    : null;
import { useUser } from "../App";
import { useAiProvider } from "../components/AiProviderChooser";
import { Cover, Empty, Grid, LoadFailed } from "../components/Cards";
import { LoadError } from "../components/LoadError";
import Modal, { Confirm } from "../components/Modal";
import PlanMap from "../components/PlanMap";
import SelectAll from "../components/SelectAll";
import { useRun, useToast } from "../components/Toast";
import { getLang, t, tn } from "../i18n";
import { orderLink } from "../readingOrder";
import { cx, dateTime } from "../util";
import WebSources from "../components/WebSources";

const universeLink = (u: { universe: string; kind: string }) =>
  `/plans/universe?${new URLSearchParams({ name: u.universe, kind: u.kind })}`;

/** The AI's work on plans, running and waiting: the buttons that would start it again say so meanwhile. */
const usePlanJobs = () =>
  useQuery({
    queryKey: ["jobs-active", "plans"],
    queryFn: () => api.get<Job[]>("/jobs/active?type=reading_plan&type=reading_plan_recalc"),
    refetchInterval: (q) => (q.state.data?.length ? 2000 : 15000),
  }).data;

/** Reading plans: every universe of the comic and manga libraries; the AI proposes what to read in which order. */
export default function PlansPage() {
  const { data, isLoading, error, refetch, isFetching } = useQuery({ queryKey: ["plan-universes"], queryFn: () => api.get<PlanUniverse[]>("/plans/universes") });
  const [showAll, setShowAll] = useState(false);
  const shared = (data ?? []).filter((u) => u.series_count > 1 || u.plan_count > 0);
  const single = (data ?? []).filter((u) => !(u.series_count > 1 || u.plan_count > 0));
  const user = useUser();
  const navigate = useNavigate();
  const [choosing, setChoosing] = useState(false);
  // 0.50 item B: the plans of a character or an event
  const { data: scoped } = useQuery({ queryKey: ["plans", "scoped"], queryFn: () => api.get<ReadingPlanBrief[]>("/plans?scope=scoped") });
  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>{t("Reading plans")}</h1>
          <div className="muted">{t("What to read in which order, per universe: a map the AI draws from what your library holds.")}</div>
        </div>
        <div className="row gap-s wrap">
          <Link className="btn" to="/plans/order" title={t("All comics of a character or a team, in the order their stories were first published, writer by writer")}>
            <ListOrdered size={16} /> {t("By first publication")}
          </Link>
          {user.is_admin && (
            <button className="btn btn-primary" onClick={() => setChoosing(true)}>
              <Plus size={16} /> {t("New plan")}
            </button>
          )}
        </div>
      </div>
      {choosing && (
        <Modal title={t("New plan")} onClose={() => setChoosing(false)}>
          <div className="plan-scope-choice">
            <button
              className="btn"
              onClick={() => {
                setChoosing(false);
                document.getElementById("plan-universes")?.scrollIntoView({ behavior: "smooth" });
              }}
            >
              <span className="strong">{t("Universe")}</span>
              <span className="muted small">{t("Pick a universe below: the whole of what the library holds of it")}</span>
            </button>
            <button className="btn" onClick={() => navigate("/plans/new?scope=character")}>
              <span className="strong">{t("Character")}</span>
              <span className="muted small">{t("All of one hero, e.g. Deadpool: comics tagged with the character and series named after it")}</span>
            </button>
            <button className="btn" onClick={() => navigate("/plans/new?scope=event")}>
              <span className="strong">{t("Event")}</span>
              <span className="muted small">{t("A crossover and its tie-ins, e.g. Venomverse: series, titles and story arcs of that name")}</span>
            </button>
            <button className="btn" onClick={() => navigate("/plans/order")}>
              <span className="strong">{t("New: by publication date")}</span>
              <span className="muted small">{t("All comics of a character or a team as they first came out, writer by writer. No AI needed, new comics fall into place by themselves")}</span>
            </button>
          </div>
        </Modal>
      )}
      {!!scoped?.length && (
        <section className="group">
          <h2 className="group-title">
            {t("Characters and events")} <span className="muted">{scoped.length}</span>
          </h2>
          <div className="plan-list">
            {scoped.map((p) => (
              <PlanBriefLink key={p.id} p={p} />
            ))}
          </div>
        </section>
      )}
      <div id="plan-universes" />
      {isLoading ? (
        <div className="page-loading" />
      ) : error && !data ? (
        <LoadError error={error} onRetry={refetch} busy={isFetching} />
      ) : !data?.length ? (
        <Empty>{t("No comics or manga yet.")}</Empty>
      ) : (
        <>
          {shared.length > 0 && (
            <Grid>
              {shared.map((u) => (
                <UniverseCard key={`${u.kind}:${u.universe}`} u={u} />
              ))}
            </Grid>
          )}
          {single.length > 0 && (
            <section className="group">
              <h2 className="group-title">
                {t("Single series")} <span className="muted">{single.length}</span>
              </h2>
              {showAll || single.length <= 12 ? (
                <Grid>
                  {single.map((u) => (
                    <UniverseCard key={`${u.kind}:${u.universe}`} u={u} />
                  ))}
                </Grid>
              ) : (
                <button className="btn" onClick={() => setShowAll(true)}>
                  {t("Show all {n}", { n: single.length })}
                </button>
              )}
            </section>
          )}
        </>
      )}
    </div>
  );
}

/** 0.50 item B: the scope of a character's or an event's plan */
const scopeLabel = (p: ReadingPlanBrief) => (p.scope_kind === "character" ? t("Character") : p.scope_kind === "event" ? t("Event") : t("Universe"));

/** 0.50 item B: "N new matching comics" of a character's or an event's plan (Recalculate takes them in) */
const newMatching = (p: ReadingPlanBrief) =>
  p.new_matching ? tn(p.new_matching, "1 new matching comic", "{n} new matching comics") : null;

const LockedMark = () => (
  <span role="img" aria-label={t("Locked")} title={t("Locked")}>
    <Lock size={13} aria-hidden />
  </span>
);

function PlanBriefLink({ p }: { p: ReadingPlanBrief }) {
  if (p.mode === "published")
    return (
      <Link to={orderLink(p.scope_name ?? p.title, p.kind)} className="panel plan-brief">
        <div className="strong">
          <ListOrdered size={15} /> {p.title} {p.locked && <LockedMark />}
        </div>
        <div className="muted small">
          {[t("By first publication"), p.kind === "manga" ? t("Manga") : null, tn(p.comic_count, "{n} comic", "{n} comics")].filter(Boolean).join(" · ")}
        </div>
        {!!p.new_matching && <div className="small warn-text">{tn(p.new_matching, "1 new comic", "{n} new comics")}</div>}
      </Link>
    );
  return (
    <Link to={`/plans/${p.id}`} className="panel plan-brief">
      <div className="strong">
        <MapIcon size={15} /> {p.title} {p.locked && <LockedMark />}
      </div>
      <div className="muted small">
        {[`${scopeLabel(p)}: ${p.scope_name ?? p.universe}`, dateTime(p.created_at), tn(p.steps, "{n} step", "{n} steps"), t("{n} items", { n: p.comic_count })].join(" · ")}
      </div>
      {newMatching(p) && <div className="small warn-text">{newMatching(p)}</div>}
      {p.focus && <div className="small">“{p.focus}”</div>}
    </Link>
  );
}

/**
 * 0.50 item B: a new plan for a character or an event. The candidates come from the library (tags, series names,
 * titles, story arcs); the user unticks what does not belong and adds comics by search, then the AI draws the plan
 * from that set (optionally after a web search for the tie-ins and the reading order).
 */
export function NewScopedPlan() {
  const [params] = useSearchParams();
  const scope = params.get("scope") === "event" ? "event" : "character";
  const navigate = useNavigate();
  const run = useRun();
  const toast = useToast();
  const pickAi = useAiProvider();
  const [name, setName] = useState("");
  const [kind, setKind] = useState<"comic" | "manga">("comic");
  const [found, setFound] = useState<PlanCandidates | null>(null);
  const [off, setOff] = useState<Set<number>>(new Set());
  const [added, setAdded] = useState<ComicSummary[]>([]);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<ComicSummary[] | null>(null);
  const [focus, setFocus] = useState("");
  const qc = useQueryClient();
  // 0.50 (shown already in the preview): the AI + web tie-ins, a job of its own shown here before generating
  const [tieId, setTieId] = useState<number | null>(null);
  const [offMissing, setOffMissing] = useState<Set<string>>(new Set());
  const { data: tieIns } = useQuery({
    queryKey: ["plan-tie-ins", tieId],
    queryFn: () => api.get<PlanTieIns>(`/plans/tie-ins/${tieId}`),
    enabled: tieId != null,
    refetchInterval: (q) => (q.state.data?.status === "pending" ? 3000 : false),
  });
  const aiComics = tieIns?.status === "ready" ? tieIns.books.flatMap((b) => b.comics) : [];
  const missingBooks = tieIns?.status === "ready" ? tieIns.books.filter((b) => b.missing) : [];
  const askTieIns = async () => {
    const provider = await pickAi();
    if (!provider) return;
    await run(async () => {
      const res = await api.post<PlanTieIns>("/plans/tie-ins", { scope, name, kind, provider, lang: getLang() });
      qc.setQueryData(["plan-tie-ins", res.id], res); // "pending" at once; polled until the job is done
      setTieId(res.id);
      setOffMissing(new Set());
    });
  };
  const [busy, setBusy] = useState(false);

  const look = async () => {
    if (!name.trim()) return;
    setBusy(true);
    await run(async () => {
      setFound(await api.post<PlanCandidates>("/plans/candidates", { scope, name, kind }));
      setOff(new Set());
      // the AI's tie-ins belong to the name they were asked for: another one starts without them
      if (tieIns && (tieIns.name !== name.trim().replace(/\s+/g, " ") || tieIns.scope !== scope || tieIns.kind !== kind)) {
        setTieId(null);
        setOffMissing(new Set());
      }
    });
    setBusy(false);
  };
  const search = async () => {
    if (!query.trim()) return;
    await run(async () => {
      const res = await api.get<{ items: ComicSummary[] }>(`/comics?${new URLSearchParams({ q: query.trim(), sort: "relevance", limit: "20" })}`);
      setHits(res.items);
    });
  };
  const listed = new Set([
    ...(found?.series.flatMap((g) => g.comics.map((c) => c.id)) ?? []),
    ...added.map((c) => c.id),
    ...aiComics.map((c) => c.id),
  ]);
  const chosen = [...listed].filter((id) => !off.has(id));
  const toggle = (ids: number[], on: boolean) =>
    setOff((prev) => {
      const next = new Set(prev);
      for (const id of ids) {
        if (on) next.delete(id);
        else next.add(id);
      }
      return next;
    });
  const create = async () => {
    const provider = await pickAi();
    if (!provider) return;
    const excluded = [...off].filter((id) => listed.has(id));
    const ok = await run(() =>
      api.post("/plans/scoped", {
        scope,
        name,
        kind,
        item_ids: chosen,
        excluded,
        focus: focus.trim() || null,
        tie_ins_id: tieIns?.status === "ready" ? tieIns.id : null,
        missing: missingBooks.map((b) => b.label).filter((l) => !offMissing.has(l)),
        provider,
        lang: getLang(),
      }),
    );
    if (ok) {
      toast(t("The AI is drawing the plan — it appears here when it is ready (usually under a minute)."));
      navigate("/plans");
    }
  };
  const label = (c: { number: string | null; title: string | null; year: number | null }) =>
    [c.number ? `#${c.number}` : null, c.title, c.year ? `(${c.year})` : null].filter(Boolean).join(" ");

  return (
    <div className="page">
      <div className="crumbs muted small">
        <Link to="/plans">{t("Reading plans")}</Link> /
      </div>
      <div className="page-head">
        <div>
          <h1>{scope === "character" ? t("New plan for a character") : t("New plan for an event")}</h1>
          <div className="muted">
            {scope === "character"
              ? t("Comics tagged with the character and series named after it. Untick what does not belong, add what is missing, then let the AI draw the order.")
              : t("Series, titles and story arcs with the event's name. Untick what does not belong, add what is missing, then let the AI draw the order.")}
          </div>
        </div>
      </div>
      <section className="panel">
        <form
          className="row gap-s wrap"
          onSubmit={(e) => {
            e.preventDefault();
            void look();
          }}
        >
          <input
            className="grow plan-name-input"
            value={name}
            maxLength={120}
            onChange={(e) => setName(e.target.value)}
            placeholder={scope === "character" ? t("Character, e.g. Deadpool") : t("Event, e.g. Venomverse")}
            aria-label={scope === "character" ? t("Character") : t("Event")}
          />
          <select value={kind} onChange={(e) => setKind(e.target.value as "comic" | "manga")} aria-label={t("Library")}>
            <option value="comic">{t("Comics")}</option>
            <option value="manga">{t("Manga")}</option>
          </select>
          <button className="btn btn-primary" type="submit" disabled={busy || !name.trim()}>
            {busy ? <LoaderCircle size={16} className="spin" /> : <Search size={16} />} {t("Find comics")}
          </button>
        </form>
      </section>
      {found && (
        <>
          <section className="panel">
            <div className="panel-title">
              {t("Chosen: {n} of {total}", { n: chosen.length, total: listed.size })}
              {found.too_many && <span className="warn-text small"> {t("Many comics: long runs go to the AI as number ranges.")}</span>}
            </div>
            {!found.series.length && !added.length && <p className="muted">{t("Nothing found in the library. Add comics by search, or let the AI's web search name the books.")}</p>}
            {listed.size > 1 && (
              <div className="row gap-s wrap mb">
                <SelectAll count={listed.size} onAll={() => toggle([...listed], true)} onNone={() => toggle([...listed], false)} />
              </div>
            )}
            <div className="plan-candidates">
              {found.series.map((g) => {
                const ids = g.comics.map((c) => c.id);
                const allOn = ids.every((id) => !off.has(id));
                return (
                  <details key={`${g.series_id}`} className="plan-candidate-series">
                    <summary>
                      <label className="check" onClick={(e) => e.stopPropagation()}>
                        <input type="checkbox" checked={allOn} onChange={(e) => toggle(ids, e.target.checked)} />
                        <span className="strong">
                          {g.name}
                          {g.year ? ` (${g.year})` : ""}
                        </span>
                      </label>{" "}
                      <span className="muted small">{t("{n} of {total}", { n: ids.filter((id) => !off.has(id)).length, total: ids.length })}</span>
                    </summary>
                    <ul>
                      {g.comics.map((c) => (
                        <li key={c.id}>
                          <label className="check small">
                            <input type="checkbox" checked={!off.has(c.id)} onChange={(e) => toggle([c.id], e.target.checked)} />
                            <span>{label(c)}</span>
                            <span className="muted"> · {t(WHY[c.why] ?? c.why)}</span>
                          </label>
                        </li>
                      ))}
                    </ul>
                  </details>
                );
              })}
              {added.length > 0 && (
                <div className="plan-candidate-series">
                  <div className="strong">{t("Added by you")}</div>
                  <ul>
                    {added.map((c) => (
                      <li key={c.id}>
                        <label className="check small">
                          <input type="checkbox" checked={!off.has(c.id)} onChange={(e) => toggle([c.id], e.target.checked)} />
                          <span>
                            {c.series_name} {label(c)}
                          </span>
                        </label>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
            <form
              className="row gap-s wrap"
              onSubmit={(e) => {
                e.preventDefault();
                void search();
              }}
            >
              <input className="grow" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t("Search the library to add a comic")} aria-label={t("Search the library to add a comic")} />
              <button className="btn" type="submit">
                <Search size={16} /> {t("Search")}
              </button>
            </form>
            {hits && (
              <ul className="small plan-search-hits">
                {!hits.length && <li className="muted">{t("Nothing found")}</li>}
                {hits.map((c) => (
                  <li key={c.id} className="row gap-s">
                    <span className="grow">
                      {c.series_name} {label(c)}
                    </span>
                    <button
                      className="btn btn-small"
                      disabled={listed.has(c.id)}
                      onClick={() => {
                        setAdded((a) => [...a, c]);
                        toggle([c.id], true);
                      }}
                    >
                      <Plus size={14} /> {listed.has(c.id) ? t("In the list") : t("Add")}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>
          <section className="panel">
            <div className="row gap-s wrap">
              <button className="btn plan-tie-ins-ask" onClick={askTieIns} disabled={tieIns?.status === "pending"}>
                {tieIns?.status === "pending" ? <LoaderCircle size={16} className="spin" /> : <Sparkles size={16} />}{" "}
                {tieIns?.status === "pending" ? t("The AI is looking for the tie-ins…") : t("AI: find the tie-ins and the reading order (web)")}
              </button>
              {tieIns?.status === "failed" && <span className="warn-text small">{serverText(tieIns.error ?? "")}</span>}
            </div>
            {tieIns?.status === "ready" && (
              <div className="plan-tie-ins">
                <div className="strong small">
                  {t("From the AI")} {tieIns.sources.length > 0 && <WebSources sources={tieIns.sources} />}
                </div>
                <ul className="small">
                  {tieIns.books.map((b, i) => (
                    <li key={i}>
                      {b.missing ? (
                        <label className="check">
                          <input
                            type="checkbox"
                            checked={!offMissing.has(b.label)}
                            onChange={(e) =>
                              setOffMissing((prev) => {
                                const next = new Set(prev);
                                if (e.target.checked) next.delete(b.label);
                                else next.add(b.label);
                                return next;
                              })
                            }
                          />
                          <span>{b.label}</span> <span className="warn-text">· {t("missing in the library")}</span>
                        </label>
                      ) : (
                        <>
                          <span className="strong">{b.label}</span> <span className="muted">· {t("from the AI")}</span>
                          <ul>
                            {b.comics.map((c) => (
                              <li key={c.id}>
                                <label className="check">
                                  <input type="checkbox" checked={!off.has(c.id)} onChange={(e) => toggle([c.id], e.target.checked)} />
                                  <span>
                                    {c.series_name} {label(c)}
                                  </span>
                                </label>
                              </li>
                            ))}
                          </ul>
                        </>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <div className="row gap-s wrap">
              <input
                className="grow"
                value={focus}
                maxLength={300}
                onChange={(e) => setFocus(e.target.value)}
                placeholder={t("Optional wish, e.g. “a start for a newcomer”, “only Spider-Man”, “publication order”")}
              />
              <button className="btn btn-primary" onClick={create} disabled={!chosen.length || tieIns?.status === "pending"}>
                <Sparkles size={16} /> {t("Create the plan")}
              </button>
            </div>
          </section>
        </>
      )}
    </div>
  );
}

/** 0.50 item B: why a comic is a candidate (services/reading_plans.WHY_*) */
const WHY: Record<string, string> = {
  tag: "tagged with the character",
  name: "series name",
  arc: "story arc",
  title: "title",
  owner: "added by you",
  web: "named by the web search",
};

function UniverseCard({ u }: { u: PlanUniverse }) {
  return (
    <Link to={universeLink(u)} className="card">
      <div className="card-cover stack">
        <Cover src={u.covers[0] ?? null} alt={u.universe} />
        <span className="count-pill">{u.comic_count}</span>
        <div className="card-badges">
          <span className="fmt">{u.kind === "manga" ? t("Manga") : t("Comics")}</span>
          {u.plan_count > 0 && (
            <span className="fmt">
              <MapIcon size={11} /> {u.plan_count}
            </span>
          )}
        </div>
      </div>
      <div className="card-text">
        <div className="card-title">{u.universe}</div>
        <div className="card-sub" title={u.series.join(", ")}>
          {t("{n} series", { n: u.series_count })} · {u.series.slice(0, 3).join(", ")}
        </div>
      </div>
    </Link>
  );
}

/** One universe: its plans and "Suggest a plan with AI". */
export function UniversePlans() {
  const [params] = useSearchParams();
  const universe = params.get("name") ?? "";
  const kind = params.get("kind") ?? "comic";
  const user = useUser();
  const run = useRun();
  const toast = useToast();
  const pickAi = useAiProvider();
  const [focus, setFocus] = useState("");
  const qs = new URLSearchParams({ universe, kind });
  const { data: plans, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: ["plans", universe, kind],
    queryFn: () => api.get<ReadingPlanBrief[]>(`/plans?${qs}`),
  });
  // is the AI working on this universe right now?
  const active = usePlanJobs();
  const working = (active ?? []).some((j) => j.type === "reading_plan" && (j.message === universe || j.status === "queued"));
  const recalculating = (active ?? []).some((j) => j.type === "reading_plan_recalc");
  const [confirmAll, setConfirmAll] = useState(false);
  const unlocked = (plans ?? []).filter((p) => !p.locked).length;
  const recalcAll = async () => {
    const provider = await pickAi();
    if (!provider) return false;
    const ok = await run(() => api.post("/plans/recalculate-all", { universe, kind, provider, lang: getLang() }));
    if (ok) toast(t("The AI is recalculating the plans one by one — each changes only when its answer is good."));
    return ok;
  };

  const ask = async () => {
    const provider = await pickAi();
    if (!provider) return;
    const ok = await run(() =>
      api.post("/plans", { universe, kind, focus: focus.trim() || null, provider, lang: getLang() }),
    );
    if (ok) toast(t("The AI is drawing the plan — it appears here when it is ready (usually under a minute)."));
  };

  return (
    <div className="page">
      <div className="crumbs muted small">
        <Link to="/plans">{t("Reading plans")}</Link> /
      </div>
      <div className="page-head">
        <div>
          <h1>{universe}</h1>
          <div className="muted">{kind === "manga" ? t("Manga") : t("Comics")}</div>
        </div>
      </div>
      {user.is_admin && (
        <section className="panel">
          <div className="panel-title">
            <Sparkles size={16} /> {t("Suggest a reading plan with AI")}
          </div>
          <p className="muted small">
            {t("The AI reads the list of what you have in this universe (titles, numbers, years, collected issues) and draws the order. Books you lack can appear as steps worth getting. Nothing in the library changes.")}
          </p>
          <div className="row gap-s wrap">
            <input
              className="grow"
              value={focus}
              maxLength={300}
              onChange={(e) => setFocus(e.target.value)}
              placeholder={t("Optional wish, e.g. “a start for a newcomer”, “only Spider-Man”, “publication order”")}
            />
            <button className="btn btn-primary" onClick={ask} disabled={working}>
              {working ? <LoaderCircle size={16} className="spin" /> : <Sparkles size={16} />}{" "}
              {working ? t("The AI is working…") : t("Suggest a plan")}
            </button>
          </div>
        </section>
      )}
      {isLoading ? (
        <div className="page-loading" />
      ) : error && !plans ? (
        <LoadError error={error} onRetry={refetch} busy={isFetching} />
      ) : !plans?.length ? (
        <Empty>{user.is_admin ? t("No plan yet. Ask the AI for one above.") : t("No plan yet. An administrator can ask the AI for one.")}</Empty>
      ) : (
        <div className="plan-list">
          {user.is_admin && plans.length > 1 && (
            <div className="row gap-s wrap">
              <button className="btn" onClick={() => setConfirmAll(true)} disabled={recalculating || !unlocked}>
                {recalculating ? <LoaderCircle size={16} className="spin" /> : <RefreshCw size={16} />}{" "}
                {recalculating ? t("The AI is working…") : t("Recalculate all ({n})", { n: unlocked })}
              </button>
            </div>
          )}
          {plans.map((p, i) => (
            <Link key={p.id} to={`/plans/${p.id}`} className={cx("panel plan-brief", i === 0 && "is-latest")}>
              <div className="strong">
                <MapIcon size={15} /> {p.title} {p.locked && <LockedMark />}
              </div>
              <div className="muted small">
                {[dateTime(p.created_at), tn(p.steps, "{n} step", "{n} steps"), t("{n} items", { n: p.comic_count })].join(" · ")}
              </div>
              {p.focus && <div className="small">“{p.focus}”</div>}
              {p.summary && <div className="small muted plan-summary">{p.summary}</div>}
              {diffText(p) && <div className="small muted">{diffText(p)}</div>}
            </Link>
          ))}
        </div>
      )}
      {confirmAll && (
        <Confirm
          title={t("Recalculate all plans?")}
          text={t("The AI draws every plan of this universe again from what your library holds now. Reading progress stays. A plan changes only when the AI answers well; otherwise it stays as it is.") + (unlocked < (plans?.length ?? 0) ? " " + t("Locked plans are left alone.") : "")}
          confirmLabel="Recalculate"
          onConfirm={recalcAll}
          onClose={() => setConfirmAll(false)}
        />
      )}
    </div>
  );
}

/** One plan as a map. */
export function PlanView() {
  const { id } = useParams();
  const user = useUser();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [deleting, setDeleting] = useState(false);
  const [recalc, setRecalc] = useState(false);
  const [locking, setLocking] = useState(false);
  const run = useRun();
  const toast = useToast();
  const pickAi = useAiProvider();
  const active = usePlanJobs();
  // the plan is declared before the check that reads it: reading it earlier threw while a recalculation ran
  const { data: plan, isLoading, error } = useQuery({
    queryKey: ["plan", id],
    queryFn: () => api.get<ReadingPlanDetail>(`/plans/${id}`),
  });
  const recalculating = (active ?? []).some(
    (j) => j.type === "reading_plan_recalc" && (j.status === "queued" || j.message === plan?.universe),
  );
  if (!plan && !isLoading && error) return <LoadFailed error={error} />;
  if (isLoading || !plan) return <div className="page-loading" />;
  if (plan.mode === "published") return <Navigate to={orderLink(plan.scope_name ?? plan.title, plan.kind)} replace />;
  const toggleLock = async () => {
    setLocking(true);
    try {
      const ok = await run(() => api.put(`/plans/${plan.id}/lock`, { locked: !plan.locked }));
      if (ok) toast(plan.locked ? t("Plan unlocked") : t("Plan locked"));
      // also after a refusal: another administrator may have changed the lock meanwhile
      await Promise.all([qc.invalidateQueries({ queryKey: ["plan", id] }), qc.invalidateQueries({ queryKey: ["plans"] })]);
    } finally {
      setLocking(false);
    }
  };
  const owned = plan.nodes.filter((n) => n.comics.length);
  const read = owned.filter((n) => n.comics.every((c) => c.progress?.completed)).length;
  return (
    <div className="page">
      <div className="crumbs muted small">
        <Link to="/plans">{t("Reading plans")}</Link> /{" "}
        {plan.scope_kind === "character" || plan.scope_kind === "event" ? (
          <span>
            {scopeLabel(plan)}: {plan.scope_name}
          </span>
        ) : (
          <Link to={universeLink(plan)}>{plan.universe}</Link>
        )}{" "}
        /
      </div>
      <div className="page-head">
        <div>
          <h1>{plan.title}</h1>
          <div className="muted">
            {[tn(plan.nodes.length, "{n} step", "{n} steps"), t("{n} of {total} read", { n: read, total: owned.length }), dateTime(plan.created_at)].join(" · ")}
          </div>
        </div>
        {user.is_admin && (
          <div className="row gap-s wrap">
            <button className="btn" onClick={toggleLock} disabled={locking}>
              {plan.locked ? <LockOpen size={16} /> : <Lock size={16} />} {plan.locked ? t("Unlock plan") : t("Lock plan")}
            </button>
            <button className="btn" onClick={() => setRecalc(true)} disabled={recalculating || plan.locked}>
              {recalculating ? <LoaderCircle size={16} className="spin" /> : <RefreshCw size={16} />}{" "}
              {recalculating ? t("The AI is working…") : t("Recalculate")}
            </button>
            <button className="btn btn-danger-ghost" onClick={() => setDeleting(true)} disabled={plan.locked}>
              <Trash2 size={16} /> {t("Delete plan")}
            </button>
          </div>
        )}
      </div>
      {plan.locked && (
        <p className="notice small">
          <Lock size={13} aria-hidden /> {t("This plan is locked: it cannot be recalculated or deleted until an administrator unlocks it.")}
        </p>
      )}
      {diffText(plan) && <p className="small muted">{diffText(plan)}</p>}
      {newMatching(plan) && !plan.locked && (
        <p className="notice small">
          {newMatching(plan)} — {user.is_admin ? t("press Recalculate to take them into the plan (reading progress stays)") : t("an administrator can recalculate the plan")}
        </p>
      )}
      {plan.focus && <p className="small">“{plan.focus}”</p>}
      {plan.summary && <p className="muted">{plan.summary}</p>}
      <p className="muted small">
        {t("Arrows point to what comes next; dashed arrows are optional side paths. A step with several books opens its list.")}
      </p>
      <PlanMap plan={plan} />
      {recalc && (
        <Confirm
          title={t("Recalculate this plan?")}
          text={t("The AI draws this plan again from what your library holds now (new comics in, removed ones out), starting from the current order. Reading progress stays. The plan changes only when the AI answers well; otherwise it stays as it is.")}
          confirmLabel="Recalculate"
          onConfirm={async () => {
            const provider = await pickAi();
            if (!provider) return false;
            const ok = await run(() => api.post(`/plans/${plan.id}/recalculate`, { provider, lang: getLang() }));
            if (!ok) return false;
            toast(t("The AI is recalculating the plan — it changes here when the answer is ready."));
            qc.invalidateQueries({ queryKey: ["jobs-active"] });
          }}
          onClose={() => setRecalc(false)}
        />
      )}
      {deleting && (
        <Confirm
          title={t("Delete this plan?")}
          text={t("Only the plan goes; the comics stay as they are.")}
          confirmLabel="Delete plan"
          danger
          onConfirm={async () => {
            await api.del(`/plans/${plan.id}`);
            qc.invalidateQueries({ queryKey: ["plans"] });
            qc.invalidateQueries({ queryKey: ["plan-universes"] });
            navigate(universeLink(plan));
          }}
          onClose={() => setDeleting(false)}
        />
      )}
    </div>
  );
}
