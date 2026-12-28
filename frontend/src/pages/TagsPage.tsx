import { keepPreviousData, useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import UniverseCleanup from "../components/UniverseCleanup";
import { Check, Pencil, Plus, RotateCcw, Search, Sparkles, SquareCheck, Tag, Trash2, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import { aliasNote, api, type ComicSummary, type SeriesSummary, type Tag as TagRow } from "../api";
import { useUser } from "../App";
import { useBulkSelection } from "../components/BulkSelect";
import { ComicCard, Empty, Grid, hideBrokenImage } from "../components/Cards";
import FoldedList from "../components/FoldedList";
import { LoadError } from "../components/LoadError";
import Modal, { Confirm } from "../components/Modal";
import { useConfirmTagDelete } from "../components/TagGroups";
import { useRun, useToast } from "../components/Toast";
import ReadingOrderLink from "../components/ReadingOrderLink";
import { t, tn } from "../i18n";
import { comicTitle, cx, TAG_KIND_LABELS } from "../util";

/** 1.3: a tag (kind "tag") of that name is listed: the Tags page renames, deletes and picks only those (a ComicVine
 *  character, team or arc of a name is a detail and stays as it is). */
const isTag = (tg: TagRow) => (tg.kinds ?? [tg.kind]).includes("tag");

interface SuggestionGroup {
  key: string;
  name: string;
  kind: string;
  comics: { id: number; series_name: string; number: string | null; title: string | null; cover_url: string; found_in: string }[];
}

export function useTagSuggestions() {
  const user = useUser();
  return useQuery({
    queryKey: ["tag-suggestions"],
    queryFn: () => api.get<SuggestionGroup[]>("/tags/suggestions"),
    enabled: user.is_admin,
    refetchInterval: 60_000,
  });
}

function Suggestions() {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const { data: groups } = useTagSuggestions();
  const [open, setOpen] = useState<string | null>(null);
  const [unticked, setUnticked] = useState<Record<string, Set<number>>>({});
  const [busy, setBusy] = useState(false);
  // 0.68: tick several groups and decide them at once (each keeps its own unticked comics)
  const [picked, setPicked] = useState<Set<string>>(new Set());
  if (!groups?.length) return null;
  const shownKeys = new Set(groups.map((g) => g.key));
  const pickedGroups = groups.filter((g) => picked.has(g.key));
  const ticked = (g: SuggestionGroup) => {
    const skip = unticked[g.key] ?? new Set<number>();
    return g.comics.map((c) => c.id).filter((id) => !skip.has(id));
  };
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["tag-suggestions"] });
    qc.invalidateQueries({ queryKey: ["badges"] });
    qc.invalidateQueries({ queryKey: ["tags"] });
  };
  const decideMany = async (action: "accept" | "dismiss") => {
    const chosen = action === "accept" ? pickedGroups.filter((g) => ticked(g).length) : pickedGroups;
    if (!chosen.length) return;
    const body = {
      groups: chosen.map((g) => ({ key: g.key, comic_ids: action === "accept" ? ticked(g) : null })),
    };
    setBusy(true);
    type Answer = { groups: number; comics?: number; tag_aliases?: unknown };
    let res = null as Answer | null; // assigned in the closure: keep the type wide for the control-flow analysis
    const ok = await run(async () => {
      res = await api.post<Answer>(`/tags/suggestions/${action}-many`, body);
    });
    setBusy(false);
    const r = res;
    if (!ok || !r) return;
    toast(
      action === "accept"
        ? t("{g} suggestion(s) accepted: {n} comic(s) tagged", { g: r.groups, n: r.comics ?? 0 })
        : t("{g} suggestion(s) dismissed", { g: r.groups }),
      "success",
    );
    const note = aliasNote(r);
    if (note) toast(note);
    setPicked(new Set());
    refresh();
  };
  const togglePicked = (key: string) =>
    setPicked((prev) => {
      const next = new Set([...prev].filter((k) => shownKeys.has(k)));
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  const allPicked = pickedGroups.length === groups.length;

  const decide = async (g: SuggestionGroup, action: "accept" | "dismiss") => {
    const skip = unticked[g.key] ?? new Set<number>();
    const ids = g.comics.map((c) => c.id).filter((id) => !skip.has(id));
    setBusy(true);
    let note: string | null = null;
    const ok = await run(
      async () => {
        note = aliasNote(await api.post(`/tags/suggestions/${action}`, { key: g.key, comic_ids: action === "accept" ? ids : null }));
      },
      action === "accept" ? t("Tag “{tag}” added to {n} comic(s)", { tag: g.name, n: ids.length }) : t("Suggestion dismissed"),
    );
    if (ok && note) toast(note);
    setBusy(false);
    if (ok) refresh();
  };
  const toggle = (key: string, id: number) => {
    const s = new Set(unticked[key] ?? []);
    if (s.has(id)) s.delete(id);
    else s.add(id);
    setUnticked({ ...unticked, [key]: s });
  };

  return (
    <section className="panel">
      <div className="panel-title">
        <Sparkles size={16} /> {t("Tag suggestions")} <span className="muted small">({groups.length})</span>
      </div>
      <p className="muted small">
        {t("Universes and your own tags found in series names and titles — e.g. “Spider-Man/Deadpool” and “Deadpool & Cable” for the tag Deadpool. Nothing is tagged until you accept.")}
      </p>
      <div className="row gap-s wrap center-v mb suggestion-bulk">
        <label className="row gap-s center-v">
          <input
            type="checkbox"
            checked={allPicked}
            onChange={() => setPicked(allPicked ? new Set() : new Set(groups.map((g) => g.key)))}
          />
          {t("Select all")}
        </label>
        {pickedGroups.length > 0 && (
          <>
            <button className="btn btn-small btn-primary" onClick={() => decideMany("accept")} disabled={busy || !pickedGroups.some((g) => ticked(g).length)}>
              <Check size={14} /> {t("Accept selected ({n})", { n: pickedGroups.length })}
            </button>
            <button className="btn btn-small" onClick={() => decideMany("dismiss")} disabled={busy}>
              <X size={14} /> {t("Dismiss selected ({n})", { n: pickedGroups.length })}
            </button>
          </>
        )}
      </div>
      <FoldedList id="tag-suggestions" count={groups.length}>
        <div className="suggestion-list">
          {groups.map((g) => {
            const skip = unticked[g.key] ?? new Set<number>();
            return (
              <div key={g.key} className={cx("suggestion", picked.has(g.key) && "picked")}>
                <div className="row gap-s wrap center-v">
                  <input
                    type="checkbox"
                    checked={picked.has(g.key)}
                    onChange={() => togglePicked(g.key)}
                    aria-label={t("Select suggestion “{tag}”", { tag: g.name })}
                  />
                  <span className="strong">{g.name}</span>
                  <span className="fmt">{t(TAG_KIND_LABELS[g.kind] ?? g.kind)}</span>
                  <button className="btn btn-ghost btn-small" onClick={() => setOpen(open === g.key ? null : g.key)}>
                    {t("{n} comic(s)", { n: g.comics.length })}
                  </button>
                  <div className="grow" />
                  <button className="btn btn-small btn-primary" onClick={() => decide(g, "accept")} disabled={busy || skip.size === g.comics.length}>
                    <Check size={14} /> {t("Accept ({n})", { n: g.comics.length - skip.size })}
                  </button>
                  <button className="btn btn-small" onClick={() => decide(g, "dismiss")} disabled={busy}>
                    <X size={14} /> {t("Dismiss")}
                  </button>
                </div>
                {open === g.key && (
                  <div className="suggestion-comics">
                    {g.comics.map((c) => (
                      <label key={c.id} className={cx("suggestion-comic", skip.has(c.id) && "off")}>
                        <input type="checkbox" checked={!skip.has(c.id)} onChange={() => toggle(g.key, c.id)} />
                        <img src={c.cover_url} alt="" loading="lazy" onError={hideBrokenImage} />
                        <span className="small">
                          {c.series_name}
                          {c.number ? ` #${c.number}` : ""}
                          {c.title ? ` — ${c.title}` : ""}
                        </span>
                      </label>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </FoldedList>
    </section>
  );
}

interface TagUsage {
  name: string;
  kinds: string[];
  comics: number;
  series: number;
  hidden: number;
  missing: number;
}

/** Tags an admin deleted: scans, ComicVine and suggestions skip them until "Allow again". */
function IgnoredTags() {
  const qc = useQueryClient();
  const run = useRun();
  const { data } = useQuery({ queryKey: ["tags-ignored"], queryFn: () => api.get<{ name: string }[]>("/tags/ignored") });
  if (!data?.length) return null;
  const allow = async (name: string) => {
    if (await run(() => api.del(`/tags/ignored?name=${encodeURIComponent(name)}`), t("Tag “{tag}” allowed again", { tag: name })))
      qc.invalidateQueries({ queryKey: ["tags-ignored"] });
  };
  return (
    <details className="panel mt">
      <summary className="panel-title">
        {t("Deleted tags")} <span className="muted small">({data.length})</span>
      </summary>
      <p className="muted small">
        {t("Scans, ComicVine, default tags and suggestions do not add these tags again. You can still add them by hand.")}
      </p>
      <div className="tag-cloud">
        {data.map((tg) => (
          <span key={tg.name} className="chip">
            {tg.name}
            <button
              className="tag-delete"
              onClick={() => allow(tg.name)}
              aria-label={t("Allow “{tag}” again", { tag: tg.name })}
              title={t("Allow again")}
            >
              <RotateCcw size={13} />
            </button>
          </span>
        ))}
      </div>
    </details>
  );
}

/** tags per request (most used first); "Show more" asks for the next ones. */
const TAG_PAGE = 1000;
/** The cloud shows the most used tags open; the long tail behind them is folded (components/FoldedList.tsx), so a
 *  phone opens on the tags that matter instead of a wall of a thousand chips. A filter shows every match open. */
const CLOUD_OPEN = 40;

export default function TagsPage() {
  const [q, setQ] = useState("");
  // the filter runs on the server over every tag (case and diacritics ignored), not over the first 1,000
  const [search, setSearch] = useState("");
  useEffect(() => {
    const id = window.setTimeout(() => setSearch(q.trim()), 300);
    return () => window.clearTimeout(id);
  }, [q]);
  // 1.3: tags are universes (kind "tag"); characters, teams and the other details of ComicVine and ComicInfo.xml
  // only on request
  const [details, setDetails] = useState(false);
  const tagsQuery = useInfiniteQuery({
    queryKey: ["tags", "page", search, details],
    queryFn: ({ pageParam }) =>
      api.get<{ items: TagRow[]; total: number; offset: number }>(
        `/tags?with_total=true&limit=${TAG_PAGE}&offset=${pageParam}${details ? "" : "&kind=tag"}${search ? `&q=${encodeURIComponent(search)}` : ""}`,
      ),
    initialPageParam: 0,
    getNextPageParam: (last) => (last.offset + last.items.length < last.total ? last.offset + last.items.length : undefined),
    placeholderData: keepPreviousData,
  });
  const tags = tagsQuery.data?.pages.flatMap((p) => p.items);
  const totalTags = tagsQuery.data?.pages[0]?.total ?? 0;
  const isLoading = tagsQuery.isLoading;
  const { data: inDump } = useQuery({ queryKey: ["tags-in-dump"], queryFn: () => api.get<{ comics: number }>("/tags/in-dump") });
  const user = useUser();
  const qc = useQueryClient();
  const run = useRun();
  const [removing, setRemoving] = useState<TagUsage | null>(null);
  const ask = useConfirmTagDelete();
  const askDelete = async (name: string) => {
    // 0.35: without "Ask before deleting a tag" (the default) the tag goes at once
    if (!ask) {
      await run(() => remove({ name, kinds: [], comics: 0, series: 0, hidden: 0, missing: 0 }), t("Tag “{tag}” deleted", { tag: name }));
      return;
    }
    let usage: TagUsage | undefined;
    if (await run(async () => { usage = await api.get<TagUsage>(`/tags/usage?name=${encodeURIComponent(name)}`); }) && usage)
      setRemoving(usage);
  };
  const remove = async (usage: TagUsage) => {
    await api.del(`/tags?name=${encodeURIComponent(usage.name)}`);
    qc.invalidateQueries({ queryKey: ["tags"] });
    qc.invalidateQueries({ queryKey: ["tags-ignored"] });
    qc.invalidateQueries({ queryKey: ["tag-suggestions"] });
    qc.invalidateQueries({ queryKey: ["badges"] });
    qc.invalidateQueries({ queryKey: ["comics"] });
    qc.invalidateQueries({ queryKey: ["comic"] });
  };
  // 0.62: fix a typo (rename = the logged merge into the new name, with Undo) and delete ticked tags at once
  const toast = useToast();
  const [renaming, setRenaming] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [picking, setPicking] = useState(false);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [bulkDeleting, setBulkDeleting] = useState(false);
  const refreshTags = () => {
    for (const k of ["tags", "tags-ignored", "tag-merges", "tag-suggestions", "badges", "comics", "comic"]) qc.invalidateQueries({ queryKey: [k] });
  };
  const startRename = (name: string) => {
    setNewName(name);
    setRenaming(name);
  };
  const saveRename = async () => {
    const from = renaming;
    const to = newName.trim().replace(/\s+/g, " ");
    if (!from || !to || to === from) return setRenaming(null);
    const ok = await run(async () => {
      await api.post("/tags/merge", { target: to, members: [from], kind: "tag" });
    }, t("Tag “{from}” is now “{to}” (undo under Duplicate tags → Recent merges)", { from, to }));
    if (ok) {
      setRenaming(null);
      refreshTags();
    }
  };
  const togglePick = (name: string) =>
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  const deletePicked = async () => {
    const res = await api.post<{ items: number }>("/tags/delete-many", { names: [...picked] });
    toast(t("Deleting {n} tags — progress in the jobs panel", { n: res.items }), "success");
    setPicked(new Set());
    setPicking(false);
    refreshTags();
  };
  const max = Math.max(1, ...(tags ?? []).map((tg) => tg.count));
  const visible = tags ?? [];
  const tickable = visible.filter(isTag); // a character, team or arc has no box to tick and cannot be deleted here
  // the most used tags open, the rest folded; a filter's matches all open
  const head = search ? visible : visible.slice(0, CLOUD_OPEN);
  const rest = search ? [] : visible.slice(CLOUD_OPEN);
  const chip = (tg: TagRow) => (
    <span key={tg.name} className="tag-item" style={{ fontSize: `${0.8 + 0.5 * Math.sqrt(tg.count / max)}rem` }}>
      {picking && isTag(tg) && (
        <input
          type="checkbox"
          className="tag-pick"
          checked={picked.has(tg.name)}
          onChange={() => togglePick(tg.name)}
          aria-label={t("Select tag “{tag}”", { tag: tg.name })}
        />
      )}
      <Link
        to={`/tags/${encodeURIComponent(tg.name)}${isTag(tg) ? "" : "?details=1"}`}
        className="chip"
        title={t(TAG_KIND_LABELS[tg.kind] ?? tg.kind)}
      >
        {tg.name} <span className="muted small">{tg.count}</span>
      </Link>
      {user.is_admin && !picking && isTag(tg) && (
        <button
          className="tag-delete"
          onClick={() => startRename(tg.name)}
          aria-label={t("Rename tag “{tag}”", { tag: tg.name })}
          title={t("Rename (fix a typo)")}
        >
          <Pencil size={13} />
        </button>
      )}
      {user.is_admin && !picking && isTag(tg) && (
        <button
          className="tag-delete danger"
          onClick={() => askDelete(tg.name)}
          aria-label={t("Delete tag “{tag}”", { tag: tg.name })}
          title={t("Delete tag")}
        >
          <Trash2 size={13} />
        </button>
      )}
    </span>
  );
  const cloud = (list: TagRow[]) => <div className="tag-cloud">{list.map(chip)}</div>;
  const more = tagsQuery.hasNextPage && (
    <div className="row mt">
      <button className="btn" onClick={() => tagsQuery.fetchNextPage()} disabled={tagsQuery.isFetchingNextPage}>
        {tagsQuery.isFetchingNextPage ? t("Loading…") : t("Show more tags")}
      </button>
    </div>
  );

  return (
    <div className="page">
      <h1>{t("Tags")}</h1>
      <Suggestions />
      {user.is_admin && <UniverseCleanup />}
      {!!inDump?.comics && (
        <p className="muted small">
          {t("{n} comics in the Dump already have tags. They appear here once you accept them into a library; until then the tags are on each comic's page.", { n: inDump.comics })}{" "}
          <Link to="/dump">{t("Open the Dump")}</Link>
        </p>
      )}
      <div className="toolbar">
        <div className="search">
          <Search size={16} />
          <input placeholder={t("Filter tags…")} value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        <label className="check" title={t("Characters, teams, places, story arcs and genres from ComicVine and ComicInfo.xml")}>
          <input type="checkbox" checked={details} onChange={() => setDetails(!details)} />
          {t("Show details too")}
        </label>
        {user.is_admin && !!visible.length && (
          <button
            className={cx("btn", picking && "active")}
            onClick={() => {
              setPicking(!picking);
              setPicked(new Set());
            }}
            title={t("Tick several tags to delete them at once")}
          >
            <SquareCheck size={16} /> {picking ? t("Done selecting") : t("Select")}
          </button>
        )}
        {picking && (
          <button className="btn btn-ghost" onClick={() => setPicked(new Set(tickable.map((tg) => tg.name)))}>
            {t("Select all shown ({n})", { n: tickable.length })}
          </button>
        )}
      </div>
      {picking && (
        <div className="bulk-bar" role="toolbar" aria-label={t("Selected tags")}>
          <span className="strong">{t("{n} selected", { n: picked.size })}</span>
          <button className="btn btn-small btn-danger-ghost" disabled={!picked.size} onClick={() => setBulkDeleting(true)}>
            <Trash2 size={14} /> {t("Delete selected ({n})", { n: picked.size })}
          </button>
          <button className="btn btn-small btn-ghost" onClick={() => setPicked(new Set())} disabled={!picked.size}>
            {t("Clear selection")}
          </button>
        </div>
      )}
      {!!totalTags && (
        <div className="muted small mb" aria-live="polite">
          {t("Showing {n} of {total} tags", { n: visible.length, total: totalTags })}
        </div>
      )}
      {isLoading ? (
        <div className="page-loading" />
      ) : tagsQuery.error && !tagsQuery.data ? (
        <LoadError error={tagsQuery.error} onRetry={tagsQuery.refetch} busy={tagsQuery.isFetching} />
      ) : !visible.length && search ? (
        <Empty>{t("No tag matches “{q}”.", { q: search })}</Empty>
      ) : !visible.length ? (
        <Empty>{t("No tags yet — they come from ComicVine, ComicInfo.xml, your edits and accepted suggestions.")}</Empty>
      ) : (
        <>
          {cloud(head)}
          {rest.length > 0 ? (
            <FoldedList id="tags-rest" count={totalTags - head.length} summary={t("Show the other tags ({n})", { n: totalTags - head.length })}>
              {cloud(rest)}
              {more}
            </FoldedList>
          ) : (
            more
          )}
        </>
      )}
      {user.is_admin && <IgnoredTags />}
      {renaming && (
        <Modal
          title={t("Rename tag “{tag}”", { tag: renaming })}
          onClose={() => setRenaming(null)}
          footer={
            <>
              <button className="btn btn-ghost" onClick={() => setRenaming(null)}>
                {t("Cancel")}
              </button>
              <button className="btn btn-primary" disabled={!newName.trim() || newName.trim() === renaming} onClick={saveRename}>
                {t("Save")}
              </button>
            </>
          }
        >
          <form
            onSubmit={(e) => {
              e.preventDefault();
              saveRename();
            }}
          >
            <label className="field">
              <span>{t("New name")}</span>
              <input autoFocus value={newName} onChange={(e) => setNewName(e.target.value)} />
            </label>
          </form>
          <p className="muted small">
            {t("Every comic with this tag gets the new name. If a tag with that name exists already, the two become one. You can undo it under Duplicate tags → Recent merges.")}
          </p>
        </Modal>
      )}
      {bulkDeleting && (
        <Confirm
          title={t("Delete {n} tags?", { n: picked.size })}
          text={
            <>
              <p className="break">{[...picked].slice(0, 30).join(", ")}{picked.size > 30 ? " …" : ""}</p>
              <p className="muted small">
                {t("Each is removed from every comic and its sidecar file, like a single delete, and goes to Deleted tags below, so scans, ComicVine and suggestions do not add it again.")}
              </p>
            </>
          }
          confirmLabel={t("Delete tags")}
          danger
          onConfirm={deletePicked}
          onClose={() => setBulkDeleting(false)}
        />
      )}
      {removing && (
        <Confirm
          title={t("Delete tag “{tag}”?", { tag: removing.name })}
          text={
            <>
              <p>
                {t("It is on {n} comic(s) in {s} series.", { n: removing.comics, s: removing.series })}
                {removing.hidden > 0 && " " + t("{n} of them wait in the Dump or a switched-off library.", { n: removing.hidden })}
              </p>
              <p className="muted small">
                {t("The tag is removed from every comic and its sidecar file; comic files are not changed or moved. Scans, ComicVine and suggestions will not add it again (Deleted tags below).")}
              </p>
            </>
          }
          confirmLabel="Delete tag"
          danger
          onConfirm={() => remove(removing)}
          onClose={() => setRemoving(null)}
        />
      )}
    </div>
  );
}

/** All comics with one tag, across every library. 0.68: admins remove the tag from ticked comics and add it
 *  to comics or whole series found by a search; the tag itself stays (never deleted, never ignored). */
export function TagPage() {
  const { name = "" } = useParams();
  const user = useUser();
  const qc = useQueryClient();
  const toast = useToast();
  const select = useBulkSelection();
  const [confirming, setConfirming] = useState(false);
  const [adding, setAdding] = useState(false);
  // 1.3: the comics with the tag (kind "tag"); a character, team or arc of the name only with "Show details too"
  // (their chips link here with ?details=1)
  const [params, setParams] = useSearchParams();
  const details = params.get("details") === "1";
  const setDetails = (on: boolean) => setParams(on ? { details: "1" } : {}, { replace: true });
  const query = useInfiniteQuery({
    queryKey: ["comics", "tag", name, details],
    queryFn: ({ pageParam }) =>
      api.get<{ total: number; items: ComicSummary[] }>(
        `/comics?tag=${encodeURIComponent(name)}${details ? "" : "&tag_kind=tag"}&sort=series&offset=${pageParam}&limit=60`,
      ),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0);
      return loaded < last.total ? loaded : undefined;
    },
  });
  const sentinel = useRef<HTMLDivElement>(null);
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = query;
  useEffect(() => {
    const el = sentinel.current;
    if (!el) return;
    const io = new IntersectionObserver((e) => {
      if (e[0].isIntersecting && hasNextPage && !isFetchingNextPage) fetchNextPage();
    }, { rootMargin: "800px" });
    io.observe(el);
    return () => io.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);
  const comics = query.data?.pages.flatMap((p) => p.items) ?? [];
  const n = select.ids.size;
  const refresh = () => {
    for (const k of ["comics", "comic", "tags", "tag-suggestions", "badges"]) qc.invalidateQueries({ queryKey: [k] });
  };
  const removeSelected = async () => {
    const res = await api.post<{ name: string; removed: number; skipped: number }>("/tags/remove-from", {
      name,
      comic_ids: [...select.ids],
      kind: details ? null : "tag",
    });
    toast(
      res.skipped
        ? t("Tag “{tag}” removed from {n} comic(s); {m} did not carry it (shown for the series name)", { tag: res.name, n: res.removed, m: res.skipped })
        : t("Tag “{tag}” removed from {n} comic(s)", { tag: res.name, n: res.removed }),
      "success",
    );
    select.stop();
    refresh();
  };

  return (
    <div className="page">
      <div className="crumbs">
        <Link to="/tags">{t("Tags")}</Link> / {name}
      </div>
      <h1>{name}</h1>
      <div className="muted mb">{query.data ? tn(query.data.pages[0]?.total ?? 0, "{n} comic in all libraries", "{n} comics in all libraries") : "\u00a0"}</div>
      <label className="check mb" title={t("Characters, teams, places, story arcs and genres from ComicVine and ComicInfo.xml")}>
        <input type="checkbox" checked={details} onChange={() => setDetails(!details)} />
        {t("Show details too")}
      </label>
      <div className="row gap-s wrap reading-order-offer">
        <ReadingOrderLink name={name} />
      </div>
      {user.is_admin && (
        <div className="toolbar">
          <button className="btn" onClick={() => setAdding(true)} title={t("Search comics and series to give them this tag")}>
            <Plus size={16} /> {t("Add comics")}
          </button>
          {!!comics.length && (
            <button
              className={cx("btn", select.active && "active")}
              onClick={() => (select.active ? select.stop() : select.start())}
              title={t("Tick comics to remove this tag from them")}
            >
              <SquareCheck size={16} /> {select.active ? t("Done selecting") : t("Select")}
            </button>
          )}
          {select.active && (
            <button className="btn btn-ghost" onClick={() => select.selectAll(comics.map((c) => c.id))}>
              {t("Select all shown ({n})", { n: comics.length })}
            </button>
          )}
        </div>
      )}
      {query.isLoading ? (
        <div className="page-loading" />
      ) : query.error && !query.data ? (
        <LoadError error={query.error} onRetry={query.refetch} busy={query.isFetching} />
      ) : comics.length ? (
        <Grid>
          {comics.map((c) => (
            <ComicCard
              key={c.id}
              comic={c}
              select={select.active ? { selected: select.ids.has(c.id), onToggle: () => select.toggle(c.id) } : undefined}
            />
          ))}
        </Grid>
      ) : (
        <Empty>{t("Nothing found.")}</Empty>
      )}
      <div ref={sentinel} style={{ height: 1 }} />
      {select.active && (
        <div className="bulk-bar" role="toolbar" aria-label={t("Selected comics")}>
          <span className="strong">{t("{n} selected", { n })}</span>
          <button className="btn btn-small btn-danger-ghost" disabled={!n} onClick={() => setConfirming(true)}>
            <Tag size={14} /> {t("Remove tag from selected ({n})", { n })}
          </button>
          <button className="btn btn-small btn-ghost" onClick={() => select.selectAll([])} disabled={!n}>
            {t("Clear selection")}
          </button>
        </div>
      )}
      {confirming && (
        <Confirm
          title={t("Remove “{tag}” from {n} comic(s)?", { tag: name, n })}
          text={t("Only these comics lose the tag; their sidecar files are updated, the comic files are not changed. The tag itself stays and is not added to Deleted tags.")}
          confirmLabel="Remove tag"
          danger
          onConfirm={removeSelected}
          onClose={() => setConfirming(false)}
        />
      )}
      {adding && <AddComicsDialog tag={name} onClose={() => setAdding(false)} onDone={refresh} />}
    </div>
  );
}

/** 0.68: find comics or whole series and give them the tag (added by hand: allowed even for a deleted tag). */
function AddComicsDialog({ tag, onClose, onDone }: { tag: string; onClose: () => void; onDone: () => void }) {
  const toast = useToast();
  const run = useRun();
  const [text, setText] = useState("");
  const [q, setQ] = useState("");
  const [comicIds, setComicIds] = useState<Set<number>>(new Set());
  const [seriesIds, setSeriesIds] = useState<Record<number, number[]>>({});
  const [loadingSeries, setLoadingSeries] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    const id = setTimeout(() => setQ(text.trim()), 300);
    return () => clearTimeout(id);
  }, [text]);
  const enabled = q.length >= 2;
  const seriesHits = useQuery({
    queryKey: ["series", "search", q],
    queryFn: () => api.get<SeriesSummary[]>(`/series?q=${encodeURIComponent(q)}&sort=relevance`),
    enabled,
  });
  const comicHits = useQuery({
    queryKey: ["comics", "search", q],
    queryFn: () => api.get<{ total: number; items: ComicSummary[] }>(`/comics?q=${encodeURIComponent(q)}&sort=relevance&limit=48`),
    enabled,
  });
  const chosen = new Set<number>([...comicIds, ...Object.values(seriesIds).flat()]);
  const toggleComic = (id: number) =>
    setComicIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const toggleSeries = async (s: SeriesSummary) => {
    if (seriesIds[s.id]) {
      const rest = { ...seriesIds };
      delete rest[s.id];
      setSeriesIds(rest);
      return;
    }
    setLoadingSeries((prev) => new Set(prev).add(s.id));
    const ids: number[] = [];
    await run(async () => {
      for (let offset = 0; ; ) {
        const page = await api.get<{ total: number; items: ComicSummary[] }>(`/comics?series_id=${s.id}&offset=${offset}&limit=500`);
        ids.push(...page.items.map((c) => c.id));
        offset += page.items.length;
        if (!page.items.length || offset >= page.total) break;
      }
    });
    setLoadingSeries((prev) => {
      const next = new Set(prev);
      next.delete(s.id);
      return next;
    });
    if (ids.length) setSeriesIds((prev) => ({ ...prev, [s.id]: ids }));
  };
  const save = async () => {
    setBusy(true);
    let res = null as { name: string; added: number; skipped: number; tag_aliases?: unknown } | null;
    const ok = await run(async () => {
      res = await api.post("/tags/add-to", { name: tag, comic_ids: [...chosen] });
    });
    setBusy(false);
    const r = res;
    if (!ok || !r) return;
    toast(
      r.skipped
        ? t("Tag “{tag}” added to {n} comic(s); {m} had it already or are not in a library", { tag: r.name, n: r.added, m: r.skipped })
        : t("Tag “{tag}” added to {n} comic(s)", { tag: r.name, n: r.added }),
      "success",
    );
    const note = aliasNote(r);
    if (note) toast(note);
    onDone();
    onClose();
  };
  const series = seriesHits.data ?? [];
  const found = comicHits.data;

  return (
    <Modal
      title={t("Add “{tag}” to comics", { tag })}
      wide
      onClose={onClose}
      footer={
        <>
          <button className="btn btn-ghost" onClick={onClose}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" disabled={!chosen.size || busy || loadingSeries.size > 0} onClick={save}>
            <Plus size={14} /> {t("Add tag to {n} comic(s)", { n: chosen.size })}
          </button>
        </>
      }
    >
      <div className="search">
        <Search size={16} />
        <input
          autoFocus
          placeholder={t("Search comics and series…")}
          value={text}
          onChange={(e) => setText(e.target.value)}
          aria-label={t("Search comics and series…")}
        />
      </div>
      {!enabled ? (
        <p className="muted small">{t("Type at least 2 letters. Tick single comics, or a whole series at once.")}</p>
      ) : (
        <div className="tag-add-results">
          {series.length > 0 && (
            <>
              <h3 className="group-title">{t("Series")}</h3>
              <div className="suggestion-comics">
                {series.map((s) => (
                  <label key={s.id} className="suggestion-comic">
                    <input
                      type="checkbox"
                      checked={!!seriesIds[s.id]}
                      disabled={loadingSeries.has(s.id)}
                      onChange={() => toggleSeries(s)}
                    />
                    <img src={s.cover_url} alt="" loading="lazy" onError={hideBrokenImage} />
                    <span className="small">
                      {s.year ? `${s.name} (${s.year})` : s.name}
                      {s.same_label ? ` · #${s.id}` : ""}{" "}
                      <span className="muted">{t("whole series, {n} comic(s)", { n: s.count })}</span>
                    </span>
                  </label>
                ))}
              </div>
            </>
          )}
          {!!found?.items.length && (
            <>
              <h3 className="group-title">
                {t("Comics")} <span className="muted">{found.total > found.items.length ? t("first {n} of {total}", { n: found.items.length, total: found.total }) : found.total}</span>
              </h3>
              <div className="suggestion-comics">
                {found.items.map((c) => (
                  <label key={c.id} className={cx("suggestion-comic", chosen.has(c.id) && !comicIds.has(c.id) && "off")}>
                    <input
                      type="checkbox"
                      checked={chosen.has(c.id)}
                      disabled={chosen.has(c.id) && !comicIds.has(c.id)}
                      onChange={() => toggleComic(c.id)}
                    />
                    <img src={c.cover_url} alt="" loading="lazy" onError={hideBrokenImage} />
                    <span className="small">
                      {comicTitle(c)}
                      {c.title ? ` — ${c.title}` : ""}
                    </span>
                  </label>
                ))}
              </div>
            </>
          )}
          {!seriesHits.isLoading && !comicHits.isLoading && !series.length && !found?.items.length && (
            <p className="muted small">{t("Nothing found.")}</p>
          )}
        </div>
      )}
    </Modal>
  );
}
