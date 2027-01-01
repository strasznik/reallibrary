import { useQuery, useQueryClient } from "@tanstack/react-query";
import RunInfoLine from "../components/RunInfo";
import { BookOpen, CircleCheck, Circle, Combine, Download, LayoutGrid, Pencil, RotateCcw, Sparkles, SquareCheck, Star, Table, Undo2 } from "lucide-react";
import { Fragment, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";
import { aliasNote, api, type Format, type MissingVolume, type SeriesDetail, type WebSourcesInfo } from "../api";
import { useUser } from "../App";
import { useAiProvider } from "../components/AiProviderChooser";
import { BulkBar, useBulkSelection } from "../components/BulkSelect";
import { ListButtons } from "../components/Lists";
import { ComicCard, Cover, Grid, issueCounts, LoadFailed, MissingCard } from "../components/Cards";
import BookCyclePanel from "../components/BookCyclePanel";
import ComboInput, { useSuggestions } from "../components/ComboInput";
import CoveragePanel from "../components/CoveragePanel";
import DescriptionPanel from "../components/DescriptionPanel";
import { BookDropDialog, BOOK_FORMAT_TYPES, extOf, PageDrop, PickFiles, SeriesDropDialog, SPECIAL_TYPES, VARIANT_TYPES } from "../components/DropFiles";
import VariantCovers from "../components/VariantCovers";
import { OwnPanel } from "../components/OwnNotes";
import { ATTACHMENT_ONLY } from "../components/BookFiles";
import PageGallery from "../components/PageGallery";
import { CreatorFacts, FrontLine, TagGroups } from "../components/TagGroups";
import { UniverseProposal } from "../components/BookUniverse";
import { AuthorLinks } from "../components/AuthorLinks";
import { SeriesPlugin } from "../components/SeriesPlugin";
import { mainSearchLink, ReleasesPanel, SearchLinks, searchUrl, useSearchLinks } from "../components/ExternalSearch";
import Modal, { Confirm } from "../components/Modal";
import { joinedAs } from "../components/MagazinesToJoin";
import MergeSeriesDialog, { useAfterMerge } from "../components/MergeSeriesDialog";
import RunSplitDialog from "../components/RunSplitDialog";
import RunCheckPanel from "../components/RunCheckPanel";
import SeriesTable from "../components/SeriesTable";
import { readView, writeView, type SeriesView } from "../seriesTable";
import SeriesRef, { SeriesMeta } from "../components/SeriesRef";
import WrapInput from "../components/WrapInput";
import { useRun, useToast } from "../components/Toast";
import { fileUrl } from "../fileAddress";
import { bytes, cx, languageLabel, numberLabel, yearSpan } from "../util";
import { getLang, t } from "../i18n";
import { useCapability } from "../components/useCapability";
import WebSources from "../components/WebSources";
import ReadingOrderLink from "../components/ReadingOrderLink";
import { coverBody, headerCover, isCoverTile } from "../seriesCover";
import { byYear, coverageOpenByDefault, issueNumber, missingInGroup } from "../magazine";
import { MANAGED } from "../libraryMode";
import { canGoBackToDump } from "../backToDump";

const SECTION_ORDER: Format[] = ["issue", "one_shot", "unknown", "annual", "manga", "tpb", "omnibus", "story_arc", "artbook", "book"];
/** A manga: its volumes first, then the chapters that came out after the last volume (same order as the server). */
const MANGA_SECTION_ORDER: Format[] = ["manga", "tpb", "omnibus", "story_arc", "issue", "unknown", "one_shot", "annual", "artbook", "book"];

function sectionTitle(format: Format, kind: string): string {
  // a magazine's issues are one section, PDFs and EPUBs (format "book") alike
  if (kind === "magazine") return t("Magazine issues");
  if (format === "issue" || format === "unknown") return kind === "manga" ? t("Chapters") : t("Issues");
  if (format === "one_shot") return t("One-shots");
  if (format === "annual") return t("Annuals");
  if (format === "manga") return t("Volumes");
  if (format === "tpb") return t("Collected editions (TPB)");
  if (format === "story_arc") return t("Story arcs");
  if (format === "artbook" || (format === "book" && kind === "artbook")) return t("Artbooks");
  if (format === "book") return t("Books");
  return t("Omnibuses");
}

const MISSING_KEY = "rc-show-missing";

type Entry = { comic: SeriesDetail["comics"][number] } | { missing: MissingVolume };

const family = (format: string, magazine = false) => (format === "unknown" || magazine ? "issue" : format);

/** The section's covers with the missing volumes between them: each placeholder goes before the first owned book
 *  of the same format (and run, for single issues) with a higher number, else after the last one. */
function withMissing(items: SeriesDetail["comics"], missing: MissingVolume[], magazine: boolean): Entry[] {
  const out: Entry[] = items.map((comic) => ({ comic }));
  const num = (c: SeriesDetail["comics"][number]) => {
    const v = parseFloat(c.number ?? "");
    return Number.isFinite(v) ? v : Infinity;
  };
  const same = (c: SeriesDetail["comics"][number], m: MissingVolume) =>
    family(c.format, magazine) === m.format && ((m.format !== "issue" && m.format !== "annual") || (c.run ?? "None") === m.run);
  for (const m of [...missing].sort((a, b) => a.number_value - b.number_value)) {
    let at = out.findIndex((e) => "comic" in e && same(e.comic, m) && num(e.comic) > m.number_value);
    if (at < 0) {
      let last = -1;
      out.forEach((e, i) => {
        if (("comic" in e && same(e.comic, m)) || ("missing" in e && e.missing.format === m.format && e.missing.run === m.run)) last = i;
      });
      at = last + 1;
    }
    out.splice(at, 0, { missing: m });
  }
  return out;
}

export default function SeriesPage() {
  const { id } = useParams();
  const aiCap = useCapability("ai");
  const qc = useQueryClient();
  const run = useRun();
  const user = useUser();
  const select = useBulkSelection();
  const [editing, setEditing] = useState(false);
  const [merging, setMerging] = useState(false);
  /** 0.45: "Join runs" opens the merge dialog filled in */
  const [joining, setJoining] = useState(false);
  const [splitting, setSplitting] = useState(false);
  /** 0.46: the year hint of a merged series / the user's year, asked for with "Check the start year" */
  const [checkYear, setCheckYear] = useState(false);
  const navigate = useNavigate();
  const location = useLocation();
  const afterMerge = useAfterMerge();
  /** 0.42: just merged into this series (state of the navigation): "Undo" brings the other series back;
   *  0.45: several at once, one Undo each (``failed``: the ones that could not be merged) */
  type MergedEntry = { mergeId: number; source: string; moved: number };
  type MergedState = { merged?: MergedEntry; mergedMany?: MergedEntry[]; mergeFailed?: string[] };
  const navState = (location.state as MergedState | null) ?? {};
  const mergedList: MergedEntry[] = navState.mergedMany ?? (navState.merged ? [navState.merged] : []);
  const mergeFailed = navState.mergeFailed ?? [];
  const [undoing, setUndoing] = useState(false); // 0.45: one undo at a time (a double tap undid twice)
  const undoMerge = async (entry: MergedEntry) => {
    if (undoing) return;
    let back: { source_id: number; moved: number } | null = null;
    setUndoing(true);
    const ok = await run(async () => {
      back = await api.post<{ source_id: number; moved: number }>(`/series-merges/${entry.mergeId}/undo`);
    }).finally(() => setUndoing(false));
    if (!ok || !back) return;
    toast(t("Merge undone: {n} comics", { n: (back as { moved: number }).moved }), "success");
    qc.invalidateQueries();
    const rest = mergedList.filter((m) => m.mergeId !== entry.mergeId);
    if (rest.length) navigate(location.pathname, { replace: true, state: { mergedMany: rest, mergeFailed } });
    else navigate(`/series/${(back as { source_id: number }).source_id}`, { replace: true });
  };
  const [askIssueTexts, setAskIssueTexts] = useState(false);
  /** after an AI text for the series: also let the AI describe each volume (provider id, or null = not asked) */
  const [askVolumeTexts, setAskVolumeTexts] = useState<string | null>(null);
  const [issueTexts, setIssueTexts] = useState<IssueTexts | null>(null);
  /** 0.29: files dropped onto the page (or picked) waiting for the "Special / Variant cover" choice */
  const [dropped, setDropped] = useState<File[] | null>(null);
  /** a series can hold one volume in several languages: show only one of them ("" = all, "?" = unknown) */
  const [chosenLanguage, setLanguage] = useState("");
  // grey placeholders for missing volumes (remembered on this device)
  const [showMissing, setShowMissingState] = useState(() => localStorage.getItem(MISSING_KEY) !== "0");
  const setShowMissing = (on: boolean) => {
    setShowMissingState(on);
    try {
      localStorage.setItem(MISSING_KEY, on ? "1" : "0");
    } catch {
      /* storage unavailable */
    }
  };
  // 0.71: covers or a table (title, file type, size, pages) to compare the items (remembered on this device)
  const [view, setViewState] = useState<SeriesView>(() => readView(typeof localStorage === "undefined" ? undefined : localStorage));
  const setView = (v: SeriesView) => {
    setViewState(v);
    writeView(typeof localStorage === "undefined" ? undefined : localStorage, v);
  };
  const { data: links } = useSearchLinks();
  const toast = useToast();
  const { data: s, isLoading, error } = useQuery({
    queryKey: ["series-detail", id],
    queryFn: () => api.get<SeriesDetail>(`/series/${id}`),
  });

  if (!s && !isLoading && error) return <LoadFailed error={error} />; // e.g. 404: merged away, an old link
  if (isLoading || !s) return <div className="page-loading" />;

  // 0.76: an item's cover as the series cover (null: the automatic one again); admins only
  const setSeriesCover = async (comicId: number | null) => {
    const body = coverBody(comicId);
    const done = comicId === null ? t("Automatic series cover restored") : t("Series cover set");
    if (await run(() => api.put(`/series/${s.id}/cover`, body), done)) qc.invalidateQueries();
  };
  const read = s.comics.filter((c) => c.progress?.completed).length;
  const next = s.comics.find((c) => c.id === s.next_comic_id);
  const started = next?.progress && next.progress.page > 0;

  const mainLink = mainSearchLink(links, s.library_kind);
  // 1.3: issues an owned collected edition reprints are shown, not counted as missing
  const missingCount = (s.missing ?? []).filter((m) => m.source !== "collected").reduce((n, m) => n + (m.count ?? 1), 0);
  // languages of the items ("?" = unknown), when the series has the same volume in more than one
  const languages = Array.from(new Set(s.comics.map((c) => c.language ?? "?"))).sort();
  // the last item of the chosen language can leave the series while it is chosen: everything again, not an empty page
  const language = languages.includes(chosenLanguage) ? chosenLanguage : "";
  const sections = new Map<string, SeriesDetail["comics"]>();
  for (const f of s.library_kind === "manga" ? MANGA_SECTION_ORDER : SECTION_ORDER) {
    const title = sectionTitle(f, s.library_kind);
    const items = s.comics.filter((c) => c.format === f && (!language || (c.language ?? "?") === language));
    if (items.length) sections.set(title, [...(sections.get(title) ?? []), ...items]);
  }
  if (s.library_kind === "magazine") {
    // 0.77: a magazine's issues by cover year (one section per year, unknown year last), in the server's reading order
    const kept = new Set([...sections.values()].flat());
    sections.clear();
    for (const g of byYear(s.comics.filter((c) => kept.has(c)))) sections.set(g.year != null ? String(g.year) : t("Year unknown"), g.items);
  }

  // the tags above count the specials too: a tag of the whole series reaches them as well
  const everyId = [...s.comics, ...(s.specials ?? [])].map((c) => c.id);
  // what is on the screen: "Select all" must not tick comics that the language filter hides
  const listed = [...sections.values()].flat();

  // single issue -> "also in TPB Vol. 1"; collected edition -> "collects #1–6"
  const editionNote = (c: SeriesDetail["comics"][number]): string | undefined => {
    if (c.also_in.length) return t("also in {list}", { list: c.also_in.join(", ") });
    const edition = s.coverage.editions.find((e) => e.comic_id === c.id);
    if (edition?.ranges.length) return t("collects {list}", { list: edition.ranges.join(", ") });
    return undefined;
  };

  const markAll = async (completed: boolean) => {
    const ok = await run(
      () => api.post(`/comics/series/${s.id}/read`, { completed }),
      completed ? t("Series marked as read") : t("Series marked as unread"),
    );
    if (ok) qc.invalidateQueries();
  };

  const isBooks = s.library_kind === "book";
  // 0.77: a magazine is no comic: no author (its publisher is the publisher), issues by year, no ComicVine,
  // the coverage folded to one line
  const isMagazine = s.library_kind === "magazine";
  const headAuthors = isMagazine ? [] : (s.creators.writer ?? s.creators.author ?? []);
  // 0.77: the tile that is the series cover is marked (a series of one item needs no mark)
  const coverMark = (id: number) => s.comics.length > 1 && !isMagazine && isCoverTile(id, s.cover_comic_id, s.comics[0]?.id);
  // an in-place library takes no new files: only variant covers (kept in the app's data folder)
  const canAdd = (s.capabilities ?? MANAGED).can_add_files;
  const canDrop = user.is_admin && (canAdd ? !!s.extras || (isBooks && s.comics.length > 0) : !!s.extras);
  const specials = s.specials ?? [];
  const issueChoices = [...s.comics, ...specials].map((c) => ({
    id: c.id,
    label: c.number ? `#${isMagazine ? issueNumber(c.number) : c.number}${c.title ? ` – ${c.title}` : ""}` : c.title || c.file_name,
  }));

  const years = s.comics.map((c) => c.year).filter((y): y is number => !!y);
  // a magazine whose name says it is a part of another one ("Example Weekly Extra"): offered, never done alone
  const intoMagazine = async () => {
    let out: { merge_id: number; target_id: number; moved: number } | null = null;
    const ok = await run(async () => {
      out = await api.post<{ merge_id: number; target_id: number; moved: number }>(`/series/${s.id}/into-magazine`);
    });
    const done = out as { merge_id: number; target_id: number; moved: number } | null;
    if (!ok || !done) return;
    qc.invalidateQueries();
    navigate(`/series/${done.target_id}`, { state: { merged: { mergeId: done.merge_id, source: s.name, moved: done.moved } } });
  };
  const span = years.length ? (Math.min(...years) === Math.max(...years) ? `${years[0]}` : `${Math.min(...years)}–${Math.max(...years)}`) : null;

  return (
    <div className="page">
      {mergedList.length > 0 && user.is_admin && (
        <div className="alert alert-info notice-bar merge-summary">
          {mergedList.length > 1 && (
            <div>{t("{n} series merged into this one ({m} comics):", { n: mergedList.length, m: mergedList.reduce((a, m) => a + m.moved, 0) })}</div>
          )}
          {mergedList.map((m) => (
            <div key={m.mergeId} className="row gap wrap center-v">
              <span className="grow">{t("“{name}” was merged into this series ({n} comics).", { name: m.source, n: m.moved })}</span>
              <button className="btn btn-small" onClick={() => undoMerge(m)} disabled={undoing}>
                <Undo2 size={14} /> {t("Undo")}
              </button>
            </div>
          ))}
          {mergeFailed.map((f) => (
            <div key={f} className="small">
              {f}
            </div>
          ))}
        </div>
      )}
      {user.is_admin && s.parent_magazine && (
        <div className="notice small row gap-s wrap parent-magazine" data-testid="parent-magazine">
          <span className="grow">
            {t("By its name this belongs to “{name}”, it is not a magazine of its own.", { name: s.parent_magazine.name })}{" "}
            <strong>{s.parent_magazine.items.slice(0, 3).map(joinedAs).join("; ")}{s.parent_magazine.items.length > 3 ? "…" : ""}</strong>
          </span>
          <button className="btn btn-small" onClick={() => void intoMagazine()}>
            <Combine size={14} aria-hidden /> {t("Join it to “{name}”", { name: s.parent_magazine.name })}
          </button>
          <button
            className="btn btn-small btn-ghost"
            onClick={async () => {
              if (await run(() => api.post(`/series/${s.id}/own-magazine`))) qc.invalidateQueries();
            }}
          >
            {t("Keep separate")}
          </button>
        </div>
      )}
      {user.is_admin && s.join_runs && (
        <div className="notice small row gap-s wrap">
          <span className="grow">
            {t("This run is split into {n} series of this name that the run rule makes one (no volume number repeats):", { n: s.join_runs.series.length })}{" "}
            <span className="join-runs-list">
              {s.join_runs.series.map((j) => (
                <SeriesRef key={j.id} s={j} />
              ))}
            </span>
          </span>
          <button className="btn btn-small" onClick={() => setJoining(true)}>
            {t("Join runs")}
          </button>
        </div>
      )}
      {user.is_admin && s.year_hint && (!s.year_hint.hidden || checkYear) && (
        <div className="notice small row gap-s wrap">
          <span className="grow">
            {t("Start year may be out of date (comics are from {from}–{to})", { from: s.year_hint.from, to: s.year_hint.to })}
          </span>
          <button
            className="btn btn-small"
            onClick={async () => {
              const year = s.year_hint!.year;
              if (await run(() => api.patch(`/series/${s.id}`, { year }), t("Start year set to {year}", { year }))) qc.invalidateQueries();
            }}
          >
            {t("Set start year to {year}", { year: s.year_hint.year })}
          </button>
        </div>
      )}
      {user.is_admin && <RunCheckPanel seriesId={s.id} check={s.run_check} />}
      {user.is_admin && s.mixed_runs && (
        <div className="notice small row gap-s wrap">
          <span className="grow">{t("This series may mix several runs: its numbering starts again or repeats numbers from other years.")}</span>
          <button className="btn btn-small" onClick={() => setSplitting(true)}>
            {t("Split by runs")}
          </button>
        </div>
      )}
      <div className="detail-head">
        <div className="detail-cover-wrap">
          <Cover src={headerCover(s)} alt={s.name} className="detail-cover" />
          {/* 0.76: the user chose this cover (an item's "Set as series cover"): back to the first item's */}
          {user.is_admin && s.cover_comic_id != null && (
            <button className="btn btn-small btn-block" onClick={() => setSeriesCover(null)} data-testid="reset-series-cover">
              <RotateCcw size={14} /> {t("Reset to automatic cover")}
            </button>
          )}
        </div>
        <div className="detail-info">
          <div className="eyebrow">
            <Link to={`/library/${s.library_id}?view=series&publisher=${s.publisher_id}`}>{s.publisher ?? t("Unknown publisher")}</Link>
            {s.titles?.map((x) => (
              <Fragment key={x.key}>
                {" · "}
                <Link to={`/library/${s.library_id}?view=series&title=${encodeURIComponent(x.key)}`} title={t("Every series of this character or title")}>{x.name}</Link>
              </Fragment>
            ))}
          </div>
          <h1>
            {s.name}
            {s.year && <span className="muted"> ({yearSpan(s)})</span>}
            {s.same_label && <span className="muted"> · #{s.id}</span>}
            {s.brief && <SeriesMeta s={{ ...s.brief, authors: [], comics: undefined, count: undefined }} />}
          </h1>
          <div className="muted">
            <AuthorLinks names={headAuthors.slice(0, 2)} />
            {headAuthors.length > 0 ? " · " : ""}
            {[
              span,
              isMagazine ? issueCounts(s.comics.length, specials.length) : t("{n} items", { n: s.comics.length }),
              t("{n} read", { n: read }),
              Array.from(new Set(s.comics.map((c) => c.language).filter(Boolean)))
                .map((l) => languageLabel(l))
                .join(", "),
            ]
              .filter(Boolean)
              .join(" · ")}
          </div>
          {/* 0.66: a run of collected editions: when the issues it collects came out (information) */}
          <RunInfoLine info={s.run_info} className="small muted run-info series-run-info" />
          <div className="meter">
            <div style={{ width: `${(read / Math.max(1, s.comics.length)) * 100}%` }} />
          </div>
          {!!s.new_volumes?.length && !isMagazine && (
            <div className="new-volumes small">
              <strong>{t("New on ComicVine:")}</strong>{" "}
              {s.new_volumes.map((v, i) => (
                <span key={v.id ?? v.number}>
                  {i > 0 && ", "}
                  <a href={v.url ?? undefined} target="_blank" rel="noreferrer">{t("Vol. {n}", { n: v.number })}</a>
                  {v.date && <span className="muted"> ({v.date})</span>}
                  {v.upcoming && <span className="fmt">{t("upcoming")}</span>}
                </span>
              ))}
            </div>
          )}
          <FrontLine front={s.front_line} />
          {user.is_admin && s.universe_ai && <UniverseProposal seriesId={s.id} name={s.universe_ai} />}
          <TagGroups
            fold
            tags={s.tags}
            own={
              user.is_admin
                ? {
                    add: (name) => run(async () => {
                      const res = await api.post("/comics/bulk", { comic_ids: everyId, add_tags: [name] });
                      toast(aliasNote(res) ?? t("Tag added to every comic in the series"), "success");
                      qc.invalidateQueries();
                    }),
                    remove: (name) => run(async () => {
                      await api.post("/comics/bulk", { comic_ids: everyId, remove_tags: [name] });
                      qc.invalidateQueries();
                    }, t("Tag removed from the series")),
                    placeholder: t("Add a tag to the whole series"),
                  }
                : undefined
            }
          />
          {!isMagazine && <CreatorFacts creators={s.creators} />}
          <div className="row gap wrap">
            {next && (
              <Link to={`/read/${next.id}`} className="btn btn-primary">
                <BookOpen size={16} />
                <span className="btn-label">
                  {started ? t("Continue") : read ? t("Read next") : t("Start reading")}: {numberLabel(next) || next.series_name}
                </span>
              </Link>
            )}
            {read < s.comics.length ? (
              <button className="btn" onClick={() => markAll(true)}>
                <CircleCheck size={16} /> {t("Mark whole series as read")}
              </button>
            ) : (
              <button className="btn" onClick={() => markAll(false)}>
                <Circle size={16} /> {t("Mark as unread")}
              </button>
            )}
            <ListButtons kind="series" id={s.id} />
            {(s.library_kind === "comic" || s.library_kind === "manga") && !isMagazine && <ReadingOrderLink name={s.titles?.[0]?.name ?? s.name} />}
            {user.is_admin && (
              <>
                <button className="btn" onClick={() => setEditing(true)}>
                  <Pencil size={16} /> {t("Edit")}
                </button>
                <button className="btn" onClick={() => setMerging(true)} title={t("Move every comic of this series into another series")}>
                  <Combine size={16} /> {t("Merge into…")}
                </button>
                {/* 0.46: a merged or joined series is never offered a split; the user can still ask */}
                {s.name_locked_by === "merge" && !s.mixed_runs && s.library_kind === "comic" && (
                  <button className="btn" onClick={() => setSplitting(true)} title={t("Separate the runs of this merged series again")}>
                    {t("Split by runs…")}
                  </button>
                )}
                {/* 0.50 item A3: the AI with web search says whether this is one run (also a merged series); 0.63:
                    the click decides: a split it answers is applied here by itself, "Edit" on the result shows it and undoes it */}
                {(s.library_kind === "comic" || s.library_kind === "manga") && aiCap.show && (
                  <button
                    className="btn"
                    disabled={aiCap.disabled || s.run_check?.status === "pending"}
                    onClick={() =>
                      run(async () => {
                        await api.post(`/series/${s.id}/run-check`);
                        toast(t("The AI checks whether this series is one run; a split it finds is applied here (Edit → Undo takes it back)"), "success");
                        qc.invalidateQueries({ queryKey: ["series-detail", id] });
                      })
                    }
                    title={aiCap.hint || t("Ask the AI with a web search whether this series is one run or several, and split it when it is several")}
                  >
                    <Sparkles size={16} /> {t("AI Assist")}
                  </button>
                )}
                {s.year_hint?.hidden && !checkYear && (
                  <button className="btn" onClick={() => setCheckYear(true)} title={t("The start year looks out of date for the comics' years")}>
                    {t("Check the start year")}
                  </button>
                )}
                <button
                  className={cx("btn", select.active && "active")}
                  onClick={() => (select.active ? select.stop() : select.start())}
                  title={t("Tick several comics to edit them or mark them as read at once")}
                >
                  <SquareCheck size={16} /> {select.active ? t("Done selecting") : t("Select")}
                </button>
                {canDrop && (
                  <PickFiles
                    label={!canAdd ? t("Add variant covers") : isBooks ? t("Add formats or attachments") : t("Add comics or variant covers")}
                    accept={(!canAdd ? VARIANT_TYPES : isBooks ? [...BOOK_FORMAT_TYPES, ...ATTACHMENT_ONLY] : [...SPECIAL_TYPES, ...VARIANT_TYPES]).join(",")}
                    onFiles={setDropped}
                  />
                )}
                {select.active && (
                  <button className="btn btn-ghost" onClick={() => select.selectAll(listed.map((c) => c.id))}>
                    {t("Select all ({n})", { n: listed.length })}
                  </button>
                )}
              </>
            )}
          </div>
        </div>
      </div>

      <div className="series-tools">
        {/* key: moving to another series reuses this page, so a draft must not carry over */}
        <DescriptionPanel
          key={s.id}
          title={t("About the series")}
          text={s.description}
          note={
            s.description_from_comic
              ? isBooks
                ? t("From the first book's description — save a text for the whole series to replace it.")
                : t("From the first comic's description — save a text for the whole series to replace it.")
              : null
          }
          describeUrl={`/series/${s.id}/describe`}
          noComicVine={s.library_kind === "book" || s.library_kind === "magazine"}
          onSave={async (text, source, provider) => {
            await api.patch(`/series/${s.id}`, { description: text });
            await qc.invalidateQueries();
            if (source === "ai" && provider && user.is_admin && s.comics.length > 1) setAskVolumeTexts(provider);
          }}
          canEdit={user.is_admin}
          onNoText={s.library_kind === "book" ? undefined : () => setAskIssueTexts(true)}
        />
        <PageGallery title={t("Pages")} previews={s.previews ?? []} />
        <CoveragePanel coverage={s.coverage} labels={s.edition_labels} canEdit={user.is_admin} seriesId={s.id} lastRecalc={s.coverage_recalc} magazine={!coverageOpenByDefault(s.library_kind)} />
        {s.library_kind !== "book" && s.library_kind !== "magazine" && <ReleasesPanel seriesId={s.id} />}
        {user.is_admin && s.series_plugins?.map((plugin) => (
          <SeriesPlugin key={`${s.id}:${plugin.id}`} seriesId={s.id} plugin={plugin} kind={s.library_kind} />
        ))}
        <SearchLinks query={s.name} kind={s.library_kind} />
      </div>

      {isBooks && s.cycle?.is_cycle && <BookCyclePanel seriesId={s.id} cycle={s.cycle} canEdit={user.is_admin} />}
      <div className="row gap wrap center-v mb series-view-bar">
        <div className="segmented small" role="radiogroup" aria-label={t("View")}>
          {([["covers", t("Covers"), LayoutGrid], ["table", t("Table"), Table]] as const).map(([v, label, Icon]) => (
            <button key={v} type="button" role="radio" aria-checked={view === v} className={cx(view === v && "active")} onClick={() => setView(v)}>
              <Icon size={14} aria-hidden /> {label}
            </button>
          ))}
        </div>
        {missingCount > 0 && view === "covers" && (
          <label className="check small">
            <input type="checkbox" checked={showMissing} onChange={(e) => setShowMissing(e.target.checked)} />
            {isMagazine ? t("Show missing issues ({n})", { n: missingCount }) : t("Show missing volumes ({n})", { n: missingCount })}
            {mainLink && <span className="muted"> · {t("a click searches on {site}", { site: mainLink.name })}</span>}
          </label>
        )}
      </div>
      {languages.length > 1 && (
        <div className="chips" role="group" aria-label={t("Language")}>
          {[["", t("All languages")] as const, ...languages.map((l) => [l, languageLabel(l === "?" ? null : l)] as const)].map(([code, label]) => (
            <button
              key={code || "all"}
              type="button"
              className={cx("chip", language === code && "active")}
              aria-pressed={language === code}
              onClick={() => {
                if (code !== language) select.stop(); // like the filters of the library page
                setLanguage(code);
              }}
            >
              {label}{" "}
              <span className="muted">{code ? s.comics.filter((c) => (c.language ?? "?") === code).length : s.comics.length}</span>
            </button>
          ))}
        </div>
      )}
      {view === "table" && (
        <SeriesTable
          items={[...listed, ...specials.filter((c) => !language || (c.language ?? "?") === language)]}
          specialIds={new Set(specials.map((c) => c.id))}
          libraryId={s.library_id}
          isAdmin={user.is_admin}
          select={select.active ? { ids: select.ids, toggle: select.toggle } : undefined}
          coverComicId={s.cover_comic_id ?? null}
          onSetCover={(id) => setSeriesCover(id)}
        />
      )}
      {view === "covers" && [...sections.entries()].map(([title, items], groupIndex) => (
        <section key={title} className="group">
          {(sections.size > 1 || (isMagazine && specials.length > 0)) && (
            <h2 className="group-title">
              {title} <span className="muted">{items.length}</span>
            </h2>
          )}
          <Grid>
            {withMissing(
              items,
              !select.active
                ? (s.missing ?? []).filter(
                    (m) =>
                      // 1.3: an issue an owned edition reprints is shown always (it is not missing)
                      (showMissing || m.source === "collected") &&
                      items.some((c) => family(c.format, isMagazine) === m.format) &&
                      // 0.77: a magazine's year groups: each missing issue once, after the owned issue before it
                      (!isMagazine || missingInGroup([...sections.values()], m, groupIndex)),
                  )
                : [],
              isMagazine,
            ).map((e) =>
              "comic" in e ? (
                e.comic.book_formats?.length ? (
                  // 0.29, Books: the file types on the card and one download per format (never a silent pick)
                  <div key={e.comic.id} className="book-card">
                    <ComicCard
                      comic={e.comic}
                      showSeries={false}
                      authors={e.comic.authors}
                      seriesCover={coverMark(e.comic.id)}
                      fileTypes={e.comic.book_formats.map((f) => f.type)}
                      attachments={e.comic.attachments}
                      highlight={e.comic.id === s.next_comic_id ? t("Next") : undefined}
                      select={select.active ? { selected: select.ids.has(e.comic.id), onToggle: () => select.toggle(e.comic.id) } : undefined}
                  onLongPress={user.is_admin ? () => select.startWith(e.comic.id) : undefined}
                    />
                    {!select.active && (
                      <div className="book-downloads">
                        {e.comic.book_formats.map((f) => (
                          <a key={f.comic_id} className="btn btn-small" href={fileUrl({ id: f.comic_id, file_version: f.file_version })} download title={bytes(f.size)}>
                            <Download size={12} /> {t("Download {type}", { type: f.type })}
                          </a>
                        ))}
                      </div>
                    )}
                  </div>
                ) : (
                <ComicCard
                  key={e.comic.id}
                  comic={e.comic}
                  showSeries={false}
                  authors={isMagazine ? undefined : e.comic.authors}
                  highlight={e.comic.id === s.next_comic_id ? t("Next") : undefined}
                  note={editionNote(e.comic)}
                  versions={e.comic}
                  seriesCover={coverMark(e.comic.id)}
                  select={select.active ? { selected: select.ids.has(e.comic.id), onToggle: () => select.toggle(e.comic.id) } : undefined}
                  onLongPress={user.is_admin ? () => select.startWith(e.comic.id) : undefined}
                />
                )
              ) : (
                <MissingCard
                  key={`missing:${e.missing.format}:${e.missing.run}:${e.missing.label}`}
                  missing={e.missing}
                  link={mainLink}
                  url={mainLink ? searchUrl(mainLink, e.missing.query) : null}
                />
              ),
            )}
          </Grid>
        </section>
      ))}
      {view === "covers" && specials.length > 0 && (
        <section className={cx("group", isMagazine && "magazine-specials")} id="specials" aria-label={t("Specials")}>
          <h2 className="group-title">
            {isMagazine && <Star size={18} aria-hidden />}
            {t("Specials")} <span className="muted">{specials.length}</span>
          </h2>
          {isMagazine && <p className="muted small">{t("Special editions and bookazines by topic, outside the issue numbers.")}</p>}
          <Grid>
            {specials.map((c) => (
              <ComicCard
                key={c.id}
                comic={c}
                showSeries={false}
                authors={isMagazine ? undefined : c.authors}
                select={select.active ? { selected: select.ids.has(c.id), onToggle: () => select.toggle(c.id) } : undefined}
                  onLongPress={user.is_admin ? () => select.startWith(c.id) : undefined}
              />
            ))}
          </Grid>
        </section>
      )}
      <VariantCovers variants={s.variants ?? []} issues={issueChoices} isAdmin={user.is_admin} title={t("Variant covers")} />
      {user.is_admin && (
        <OwnPanel key={`own-${s.id}`} target={{ kind: "series", id: s.id }} title={t("My notes and files: this series")}
                  remember="series" testid="own-series" hasNotes={s.has_notes} />
      )}
      <p className="muted small">{t("“Next” is the first unread item after the last one you finished.")}</p>
      <PageDrop
        enabled={canDrop && !dropped}
        hint={!canAdd
          ? t("Drop pictures to add them as variant covers of “{name}” (this library keeps its folder as it is: no new comics)", { name: s.name })
          : isBooks ? t("Drop files to add them to a book of this series") : t("Drop files to add them to “{name}”: comics (issue, TPB, omnibus, special) or variant covers", { name: s.name })}
        onFiles={setDropped}
      />
      {dropped && !isBooks && <SeriesDropDialog series={s} files={dropped} onClose={() => setDropped(null)} />}
      {dropped && isBooks && (
        <BookDropDialog
          books={s.comics.map((c) => ({ id: c.id, title: c.title || c.file_name, file_name: c.file_name, formats: c.book_formats?.map((f) => f.type) ?? [extOf(c.file_name).replace(/^\./, "").toUpperCase()] }))}
          bookId={s.comics[0].id}
          files={dropped}
          onClose={() => setDropped(null)}
        />
      )}
      {select.active && (
        <BulkBar
          hides={!canAdd}
          toDump={canGoBackToDump({ is_dump: false, library_kind: s.library_kind }, (s.capabilities ?? MANAGED).can_move_files)}
          ids={select.ids}
          onDone={select.stop}
          books={isBooks}
          onTrashed={(res, sent) => {
            // every comic of the series went to the trash: the series is gone, back to its library
            const all = s.comics.every((c) => sent.includes(c.id));
            if (all && !res.job_id && !(res.skipped ?? []).length) navigate(`/library/${s.library_id}`, { replace: true });
          }}
        />
      )}
      {editing && <EditSeriesDialog series={s} onClose={() => setEditing(false)} />}
      {splitting && (
        <RunSplitDialog
          seriesId={s.id}
          onClose={() => setSplitting(false)}
          onDone={(n) => {
            setSplitting(false);
            toast(t("Split into {n} more series", { n }), "success");
            qc.invalidateQueries();
          }}
        />
      )}
      {(merging || joining) && (
        <MergeSeriesDialog
          series={s}
          preset={joining && s.join_runs ? { targetId: s.join_runs.target_id, sourceIds: s.join_runs.source_ids } : undefined}
          onClose={() => {
            setMerging(false);
            setJoining(false);
          }}
          onMerged={(r, target) => {
            setMerging(false);
            setJoining(false);
            afterMerge(r, target);
          }}
        />
      )}
      {askIssueTexts && (
        <Confirm
          title={t("Descriptions of the single issues?")}
          text={t("ComicVine has no text for the series as a whole. Fetch the descriptions of its single issues instead? TPBs and omnibuses are left alone, and nothing is saved until you accept.")}
          confirmLabel="Fetch issue descriptions"
          onConfirm={async () => {
            const r = await api.post<IssueTexts>(`/series/${s.id}/describe-issues`);
            if (r.proposals.length) setIssueTexts(r);
            else if (r.remaining) toast(t("No descriptions among the issues fetched so far. {n} more could not be fetched now — run it again later.", { n: r.remaining }));
            else toast(t("ComicVine has no descriptions for these issues either."));
          }}
          onClose={() => setAskIssueTexts(false)}
        />
      )}
      {askVolumeTexts && (
        <Confirm
          title={t("Describe each volume too?")}
          text={t("The AI can also write a description for every comic of this series that has none (or a very short one). It runs in the background; the texts wait in Admin → Gaps after updates for your review, nothing is saved before that.")}
          confirmLabel="Describe each volume"
          onConfirm={async () => {
            const r = await api.post<{ job_id: number | null; candidates: number }>("/admin/descriptions/fill", {
              source: "ai",
              provider: askVolumeTexts,
              series_id: s.id,
              lang: getLang(),
            });
            toast(r.candidates ? t("Writing {n} descriptions — review them in Admin → Gaps after updates.", { n: r.candidates }) : t("Every comic of the series already has a description."));
          }}
          onClose={() => setAskVolumeTexts(null)}
        />
      )}
      {issueTexts && <IssueTextsDialog data={issueTexts} onClose={() => setIssueTexts(null)} />}
    </div>
  );
}

/** Rename a series and set its publisher for every comic in it. */
function EditSeriesDialog({ series, onClose }: { series: SeriesDetail; onClose: () => void }) {
  // the series as it was when the dialog opened: the page behind reads it again now and then, and what somebody else
  // changed meanwhile must not look like a change made here (it would be written back)
  const [s] = useState(series);
  const qc = useQueryClient();
  const run = useRun();
  const [name, setName] = useState(s.name);
  const [publisher, setPublisher] = useState(s.publisher ?? "");
  const [universe, setUniverse] = useState(s.front_line?.universe_custom ? s.front_line.universe ?? "" : "");
  const [titleGroup, setTitleGroup] = useState(s.title_group ?? "");
  const titleOptions = useSuggestions("title_group", s.library_id, s.library_kind === "comic");
  const publisherOptions = useSuggestions("publisher");
  const books = s.library_kind === "book";
  // a Books series lists the book universes (the library's, then well-known ones), never Marvel / DC
  const universeOptions = useSuggestions("universe", s.library_id, true, books ? "book" : undefined);
  const [busy, setBusy] = useState(false);
  const [aiNote, setAiNote] = useState<string | null>(null);
  const [aiWeb, setAiWeb] = useState<WebSourcesInfo | null>(null); // 0.43: found with a web search
  const pickAi = useAiProvider();
  const askAi = async () => {
    const provider = await pickAi();
    if (!provider) return;
    setBusy(true);
    await run(async () => {
      const r = await api.post<{ universe: string | null; publisher: string | null; notes: string | null; web?: WebSourcesInfo | null }>(
        `/series/${s.id}/ai-suggest?provider=${encodeURIComponent(provider)}&lang=${getLang()}`,
      );
      if (r.universe) setUniverse(r.universe);
      if (r.publisher) setPublisher(r.publisher);
      setAiNote(r.notes ?? (r.universe || r.publisher ? null : t("The AI does not know this series.")));
      setAiWeb(r.web ?? null);
    });
    setBusy(false);
  };

  const save = async (e: FormEvent) => {
    e.preventDefault();
    const body: { name?: string; publisher?: string | null; universe?: string; title_group?: string } = {};
    if (name.trim() && name.trim() !== s.name) body.name = name.trim();
    if ((publisher.trim() || null) !== (s.publisher ?? null)) body.publisher = publisher.trim() || null;
    if (universe.trim() !== (s.front_line?.universe_custom ? s.front_line.universe ?? "" : "")) body.universe = universe.trim();
    if (titleGroup.trim() !== (s.title_group ?? "")) body.title_group = titleGroup.trim();
    if (!Object.keys(body).length) return onClose();
    setBusy(true);
    const ok = await run(() => api.patch(`/series/${s.id}`, body), t("Series saved"));
    setBusy(false);
    if (!ok) return;
    for (const key of ["series-detail", "series", "libraries", "comics", "home", "arcs", "arc"]) qc.invalidateQueries({ queryKey: [key] });
    onClose();
  };

  return (
    <Modal
      title={t("Edit series")}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose} disabled={busy}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" form="edit-series" disabled={busy || !name.trim()}>
            {t("Save")}
          </button>
        </>
      }
    >
      <form id="edit-series" className="stack-form" onSubmit={save}>
        <label className="field">
          <span>{t("Series name")}</span>
          <WrapInput value={name} onChange={(e) => setName(e.target.value)} required />
        </label>
        <label className="field">
          <span>{t("Publisher")}</span>
          <ComboInput value={publisher} options={publisherOptions} onChange={setPublisher} placeholder={t("none")} />
        </label>
        <label className="field">
          <span>{t("Universe")}</span>
          <ComboInput
            value={universe}
            options={universeOptions}
            onChange={setUniverse}
            placeholder={s.front_line?.universe && !s.front_line.universe_custom ? s.front_line.universe : books ? t("e.g. Metro 2033") : t("e.g. Ultimate Universe")}
          />
        </label>
        {s.library_kind === "comic" && (
          <label className="field">
            <span>{t("Character or title")}</span>
            <ComboInput value={titleGroup} options={titleOptions} onChange={setTitleGroup} placeholder={s.title_group ? "" : s.titles?.map((x) => x.name).join(", ")} />
            <small className="muted">{t("Where the Titles view shows this series. Empty: worked out from its name and contents.")}</small>
          </label>
        )}
        <div className="row gap-s wrap center-v">
          <button type="button" className="btn btn-small" disabled={busy} onClick={askAi}>
            <Sparkles size={14} /> {t("Suggest universe and publisher with AI")}
          </button>
          {aiNote && <span className="muted small">{aiNote}</span>}
          {aiWeb && <WebSources web={aiWeb} />}
        </div>
        <p className="muted small">{t("The name is locked: scans and ComicVine will not rename this series. The publisher is applied to every comic in it.")}</p>
      </form>
    </Modal>
  );
}

interface IssueTexts {
  proposals: { comic_id: number; number: string | null; title: string | null; text: string }[];
  skipped: { collected: number; has_description: number; unmatched: number };
  remaining: number;
}

/** ComicVine's descriptions of single issues, for approval: only the ticked ones are saved (as ordinary edits). */
function IssueTextsDialog({ data, onClose }: { data: IssueTexts; onClose: () => void }) {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const [ticked, setTicked] = useState(() => new Set(data.proposals.map((p) => p.comic_id)));
  const [busy, setBusy] = useState(false);
  const { collected, has_description, unmatched } = data.skipped;

  const toggle = (id: number) =>
    setTicked((prev) => {
      const next = new Set(prev);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  const save = async () => {
    setBusy(true);
    let saved = 0;
    for (const p of data.proposals) {
      if (!ticked.has(p.comic_id)) continue;
      if (!(await run(() => api.patch(`/comics/${p.comic_id}`, { summary: p.text })))) break;
      saved += 1;
    }
    setBusy(false);
    await qc.invalidateQueries();
    if (saved === ticked.size) {
      toast(t("Descriptions saved for {n} comics", { n: saved }), "success");
      onClose();
    }
  };

  return (
    <Modal
      title={t("Descriptions of the single issues")}
      onClose={onClose}
      wide
      footer={
        <>
          <button className="btn" onClick={onClose} disabled={busy}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" onClick={save} disabled={busy || !ticked.size}>
            {t("Save descriptions for {n} comics", { n: ticked.size })}
          </button>
        </>
      }
    >
      <p className="muted small">
        {t("Skipped: {collected} TPBs/omnibuses, {described} with a description, {unmatched} not matched to ComicVine.", {
          collected,
          described: has_description,
          unmatched,
        })}
      </p>
      {data.remaining > 0 && (
        <p className="muted small">{t("{n} more could not be fetched now — run it again later.", { n: data.remaining })}</p>
      )}
      <ul className="issue-texts">
        {data.proposals.map((p) => (
          <li key={p.comic_id}>
            <label className="check">
              <input type="checkbox" checked={ticked.has(p.comic_id)} onChange={() => toggle(p.comic_id)} />
              <strong>{[p.number && `#${p.number}`, p.title].filter(Boolean).join(" ") || t("Untitled")}</strong>
            </label>
            <p>{p.text}</p>
          </li>
        ))}
      </ul>
    </Modal>
  );
}
