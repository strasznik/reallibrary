import { useQuery, useQueryClient } from "@tanstack/react-query";
import { DumpAudiobooks } from "../components/Audiobooks";
import { DumpVideos } from "../components/Videos";
import { DumpPodcasts } from "../components/Podcasts";
import { BookOpen, Check, ChevronDown, ChevronUp, CircleCheck, Group, Layers, Library as LibraryIcon, PackageOpen, RefreshCw, Search, Sparkles, Trash2, TriangleAlert, Undo2, Ungroup, Upload, WandSparkles, X } from "lucide-react";
import { useEffect, useRef, useState, type DragEvent, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router";
import { api, ApiError, sendOnLeave, serverText, tooBigToUpload, uploadFile, type AuthStatus, type Settings, type ComicDetail, type DumpData, type DumpItem, type Format, type LibraryKind, type LibraryMatch } from "../api";
import { Cover, Empty } from "../components/Cards";
import { LoadError } from "../components/LoadError";
import { pruneSelection } from "../dumpSelection";
import { dumpEdited, shownOf } from "../dumpShown";
import { useAiProvider } from "../components/AiProviderChooser";
import AiSuggestDialog from "../components/AiSuggestDialog";
import FrameAiPanel, { type FrameAiSuggestion } from "../components/FrameAiPanel";
import { CvMatchDialog } from "../components/ComicDialogs";
import { DumpIsbnField } from "../components/IsbnLookup";
import CoverZoom from "../components/CoverZoom";
import ComboInput, { useSuggestions } from "../components/ComboInput";
import { Confirm, TrashNote } from "../components/Modal";
import RunInfoLine from "../components/RunInfo";
import RunMatchLine, { runGate } from "../components/RunMatch";
import { AttachmentChip, BookAttachmentChip, BookAttachmentNote, DumpExtrasNote, DumpStrays, KindEvidenceRow } from "../components/DumpExtras";
import { MagazineAsk, MagazineChip, MagazineNote, SpecialSwitch } from "../components/DumpMagazine";
import { firstLibraryId } from "../magazine";
import { useRun, useToast } from "../components/Toast";
import { DamagedPagesNote, UnreadableBadge } from "../components/Unreadable";
import { bytes, cx, fileDate, formatLabel, formatsFor, KIND_LABELS, LANGUAGES, languageLabel, newestIndex, numberLabel, numberText, pagesHint, pagesLabel, qualityParts } from "../util";
import { getLang, t, tn } from "../i18n";
import SeriesRef from "../components/SeriesRef";
import WebSources from "../components/WebSources";
import RunCheckBadge, { OWNER_REASONS } from "../components/RunCheckBadge";
import SizeLabel from "../components/SizeLabel";
import TwinCompare from "../components/TwinCompare";
import BestVersion from "../components/BestVersion";
import { useBookTypes } from "../bookTypes";
import { useBookTypeAdd } from "../components/BookTypeAdd";
import { bookTypeByAi, bookTypeChange, bookTypeChoices, showsBookType } from "../dumpBookType";
import { authorChange, authorShown, cycleChange, titleChange } from "../dumpBookFields";
import { universeChange, universeShown } from "../bookUniverses";
import { editionShown } from "../bookLabels";
import { wholeNumber } from "../numberField";
import WrapInput from "../components/WrapInput";
import { useCapability } from "../components/useCapability";

const EMBEDDABLE = [".cbz", ".zip", ".cbr", ".rar", ".cb7", ".7z", ".cbt", ".tar"];
const fileExt = (name: string) => (name.match(/\.[^.]+$/)?.[0] ?? "").toLowerCase();

interface UploadState {
  name: string;
  progress: number;
  error?: string;
  done?: boolean;
  /** the server put the file somewhere else than asked: why */
  note?: string;
}

type UploadKind = "auto" | LibraryKind;
const UPLOAD_KINDS: [UploadKind, string][] = [
  ["auto", "Auto"],
  ["comic", "Comic"],
  ["manga", "Manga"],
  ["artbook", "Artbook"],
  ["book", "Book"],
  ["magazine", "Magazine"],
];
const UPLOAD_KIND_KEY = "rc-upload-kind";

function savedUploadKind(): UploadKind {
  try {
    const v = localStorage.getItem(UPLOAD_KIND_KEY);
    if (UPLOAD_KINDS.some(([k]) => k === v)) return v as UploadKind;
  } catch {
    /* storage unavailable */
  }
  return "auto";
}

/** Volumes of a group in reading order: by number (naturally, "2" before "10"), unnumbered last. */
function byNumber(a: DumpItem, b: DumpItem): number {
  return (
    Number(a.number == null) - Number(b.number == null) ||
    (a.number ?? "").localeCompare(b.number ?? "", undefined, { numeric: true }) ||
    a.comic.file_name.localeCompare(b.comic.file_name, undefined, { numeric: true })
  );
}

/** A group in reading order. When one number appears twice (two runs of one name: "Saga 001 (2001)" and
 *  "Saga 001 (2019)"), each run stays together: by year first, then by number. */
function inReadingOrder(members: DumpItem[]): DumpItem[] {
  const numbers = members.filter((m) => m.number != null).map((m) => m.number);
  const runs = new Set(numbers).size < numbers.length;
  const byYear = (a: DumpItem, b: DumpItem) => (a.year ?? Infinity) - (b.year ?? Infinity) || byNumber(a, b);
  return betterAbove([...members].sort(runs ? byYear : byNumber));
}

/** a "Lower quality" file sits right below its better version, also when their names (or years)
 *  differ, so the two can be compared at a glance. The best one keeps its place in reading order. */
function betterAbove(sorted: DumpItem[]): DumpItem[] {
  const present = new Set(sorted.map((m) => m.comic.id));
  const below = new Map<number, DumpItem[]>();
  for (const m of sorted) {
    if (m.lower_quality && m.better_id != null && m.better_id !== m.comic.id && present.has(m.better_id)) {
      below.set(m.better_id, [...(below.get(m.better_id) ?? []), m]);
    }
  }
  if (!below.size) return sorted;
  const moved = new Set([...below.values()].flat().map((m) => m.comic.id));
  return sorted.filter((m) => !moved.has(m.comic.id)).flatMap((m) => [m, ...(below.get(m.comic.id) ?? [])]);
}

/** The value all members share; `mixed` when they differ (then the editor shows "Different values"). */
function common<T>(members: DumpItem[], get: (i: DumpItem) => T): { value: T; mixed: boolean } {
  const value = get(members[0]);
  return { value, mixed: members.some((m) => get(m) !== value) };
}

/** A Dump list entry: one file, or a group of files of one series (shown as one frame, or split). */
type DumpEntry = { item: DumpItem } | { group: string; members: DumpItem[] };

// a comic already in the library is never selected for "Accept selected": the user decides per file
const isReady = (i: DumpItem) =>
  !!i.dest_path && !i.comic.error && !i.library_match && i.unpack?.status !== "pending" && i.unpack?.status !== "failed";
const CHANGED_SINCE = "This card changed after you accepted the file: look at it, then accept it again";
const isCbz = (i: DumpItem) => [".cbz", ".zip"].includes(fileExt(i.comic.file_name));

/** Why a Dump file counts as the library comic (api/manage._match_dict). */
function matchReason(m: LibraryMatch): string {
  if (m.match === "identical") return t("Identical file (SHA-256)");
  if (m.match === "original")
    return m.origin === "replaced"
      ? t("The same file as an earlier version of it, replaced since")
      : t("The same original file: the library copy changed since (metadata written into it, converted or replaced)");
  return m.origin
    ? t("The same pages as an earlier version of it; the metadata differs")
    : t("The same pages; only the metadata differs");
}

/** Which metadata files differ, e.g. "ComicInfo.xml, ComicInfo.original.xml (only in the library)". */
function metadataDiff(m: LibraryMatch): string | null {
  if (!m.metadata) return null;
  const parts = [
    ...m.metadata.changed,
    ...m.metadata.only_here.map((n) => `${n} (${t("only in this file")})`),
    ...m.metadata.only_library.map((n) => `${n} (${t("only in the library")})`),
  ];
  return parts.length ? parts.join(", ") : null;
}

/** Why the server corrected the kind of an upload (api/manage.upload_kind). */
function uploadNote(res: { reason?: string | null }): string | undefined {
  if (res.reason === "document") return t("Uploaded as a book: a document is always a book");
  if (res.reason === "ebook_only") return t("Uploaded as a book: this e-book format cannot be a comic");
  if (res.reason === "comic_only") return t("Uploaded with Auto: a plain archive cannot be a book");
  return undefined;
}

/** "Newer" next to the file whose own date is the newest of the compared ones. */
function NewerTag({ dates, index }: { dates: (string | null | undefined)[]; index: number }) {
  if (newestIndex(dates) !== index) return null;
  return (
    <span className="fmt fmt-newer" title={t("The newest file date (as the file came in, before any change by the app)")}>
      {t("Newer file")}
    </span>
  );
}

/** Seconds an accept waits before anything is sent: time to press "Undo" and fix something. */
const UNDO_SECONDS = 5;

/** An accept (or, 0.42, a "Trash all" / "Trash selected") waiting for its undo window; the files are hidden from
 *  the list meanwhile. */
interface PendingAccept {
  key: number;
  kind: "accept" | "trash";
  ids: number[]; // proposal ids (given back to the selection on undo)
  hide: number[]; // comic ids hidden from the list
  url: string;
  body: { shown?: Record<number, string>; [field: string]: unknown }; // shown: what the accepted cards said (dumpShown.ts)
  until: number;
}

/** "Already in the library: <series> (12)": the series this file (or group) joins on accept. */
function ExistingSeries({ item, onTakeName }: { item: DumpItem; onTakeName?: (name: string) => void }) {
  const s = item.existing_series;
  if (!s && item.new_run_year && item.series) {
    // 0.44: the frame's start year makes a series of its own on accept
    return (
      <div className="dest existing-series small">
        <LibraryIcon size={14} /> {t("New series:")} <span className="strong">{`${item.series} (${item.new_run_year})`}</span>
      </div>
    );
  }
  if (!s) return null;
  if (s.book) {
    // 0.64: another format of a library book: the book's series, as the library shows it
    return (
      <div className="dest existing-series small">
        <LibraryIcon size={14} /> {t("Series in the library:")} <SeriesRef s={s} />
      </div>
    );
  }
  return (
    <div className="dest existing-series small">
      <LibraryIcon size={14} />{" "}
      {s.joins ? (
        <span>
          {t("This collection is already in the library:")} <SeriesRef s={s} /> —{" "}
          {/* 0.77: a magazine issue joins its magazine as an issue, not a volume */}
          {item.magazine ? t("this issue will be added to it.") : t("this volume will be added to it.")}
          {/* a comic's card says it with its run (RunMatch) */}
          {s.merged && !item.match?.target && <span className="muted"> · {serverText(s.merged)}</span>}
        </span>
      ) : (
        <span>
          {t("A collection with the same ComicVine volume is already in the library:")} <SeriesRef s={s} />{" "}
          {onTakeName && (
            <button type="button" className="btn btn-small" onClick={() => onTakeName(s.name)}>
              {t("Add to this collection")}
            </button>
          )}
        </span>
      )}
    </div>
  );
}

/** 0.44: the frame's "Start year": four digits from 1930 to next year, empty = automatic (null); undefined = invalid */
export function parseRunYear(v: string): number | null | undefined {
  const s = v.trim();
  if (!s) return null;
  if (!/^\d{4}$/.test(s)) return undefined;
  const year = Number(s);
  return year >= 1930 && year <= new Date().getFullYear() + 1 ? year : undefined;
}

// 0.39: a page is this many frames (groups), however many files they hold; a group is never cut
const DUMP_FRAMES_PER_PAGE = 20;

/** 0.32: a file the Dump analysis job has not proposed yet (the list proposes only the newest few itself). */
const analysing = (i: DumpItem) => i.id == null || i.status === "new";

/** Page controls of the Dump list (shown above and below it when there is more than one page). */
/** 0.31: a ZIP holding comics or books: waiting to be unpacked, or why it was not (with "Try again"). */
function UnpackNote({ item, onRetry }: { item: DumpItem; onRetry: () => void }) {
  const u = item.unpack;
  if (!u || u.status === "extracted") return null;
  if (u.status === "pending")
    return (
      <div className="muted small unpack-note">
        <PackageOpen size={14} /> {t("This ZIP holds comics or books: it will be unpacked into a folder here and then moved to the trash.")}
      </div>
    );
  return (
    <div className="warn-text small unpack-note">
      <TriangleAlert size={14} /> {t("Not unpacked")}: {serverText(u.note ?? "")}.{" "}
      <span className="muted">{t("The ZIP was left as it is.")}</span>{" "}
      <button className="btn btn-small" onClick={onRetry}>
        <RefreshCw size={13} /> {t("Try again")}
      </button>
    </div>
  );
}

// 0.46: the Dump search: the text and the quick filters live in the address (?q=&no_publisher=1&...), so a reload
// and the back button keep them; the server filters its cached grouping and answers whole frames
const SEARCH_KEYS = ["q", "no_publisher", "no_proposal", "in_library", "lang"] as const;
type SearchKey = (typeof SEARCH_KEYS)[number];
const SEARCH_DEBOUNCE_MS = 300;

/** The search part of the address in a fixed order (the list's query key and the API's parameters). */
function searchOf(params: URLSearchParams): string {
  const out = new URLSearchParams();
  for (const k of SEARCH_KEYS) {
    const v = (params.get(k) ?? "").trim();
    if (v) out.set(k, v);
  }
  return out.toString();
}

/** 0.46: the search box and the quick filters above the Dump list. */
function DumpSearch({
  params,
  setParam,
  draft,
  setDraft,
  data,
  onClear,
}: {
  params: URLSearchParams;
  setParam: (key: SearchKey, value: string | null) => void;
  draft: string;
  setDraft: (v: string) => void;
  data: DumpData | undefined;
  onClear: () => void;
}) {
  const toggle = (key: "no_publisher" | "no_proposal", label: string) => {
    const on = params.get(key) === "1";
    return (
      <button type="button" className={cx("chip", on && "active")} aria-pressed={on} onClick={() => setParam(key, on ? null : "1")}>
        {label}
      </button>
    );
  };
  const lang = params.get("lang") ?? "";
  const languages = data?.languages ?? [];
  return (
    <div className="dump-search">
      <div className="toolbar">
        <div className="search grow">
          <Search size={16} />
          <input
            enterKeyHint="search"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder={t("Search the Dump: file name, series, publisher, title…")}
            aria-label={t("Search the Dump")}
          />
          {draft && (
            <button className="icon-btn small" onClick={() => setDraft("")} aria-label={t("Clear")}>
              <X size={14} />
            </button>
          )}
        </div>
        <select value={params.get("in_library") ?? ""} onChange={(e) => setParam("in_library", e.target.value || null)} aria-label={t("Already in the library")}>
          <option value="">{t("In the library: any")}</option>
          <option value="series">{t("Series already in the library")}</option>
          <option value="copy">{t("Copy or duplicate in the library")}</option>
        </select>
        <select value={lang} onChange={(e) => setParam("lang", e.target.value || null)} aria-label={t("Language")}>
          <option value="">{t("All languages")}</option>
          {languages.map((l) => (
            <option key={l.code || "none"} value={l.code || "none"}>
              {`${languageLabel(l.code)} (${l.files})`}
            </option>
          ))}
          {lang && !languages.some((l) => (l.code || "none") === lang) && (
            <option value={lang}>{lang === "none" ? t("Unknown") : languageLabel(lang)}</option>
          )}
        </select>
      </div>
      <div className="chips center-v">
        {toggle("no_publisher", t("Without publisher"))}
        {toggle("no_proposal", t("Without proposal"))}
        {data?.match && (
          <>
            <span className="small strong" role="status">
              {t("{frames} frames / {files} files match", { frames: data.match.frames, files: data.match.files })}
            </span>
            <button type="button" className="btn btn-small btn-ghost" onClick={onClear}>
              <X size={14} /> {t("Clear search")}
            </button>
          </>
        )}
      </div>
    </div>
  );
}

function DumpPager({ page, pages, total, frames, onPage }: { page: number; pages: number; total: number; frames: number; onPage: (n: number) => void }) {
  if (pages <= 1) return null;
  return (
    <nav className="row gap-s wrap center-v pager" aria-label={t("Pages")}>
      <button className="btn btn-small" disabled={page <= 1} onClick={() => onPage(1)} aria-label={t("First page")} title={t("First page")}>
        «
      </button>
      <button className="btn btn-small" disabled={page <= 1} onClick={() => onPage(page - 1)}>
        ‹ {t("Previous")}
      </button>
      <span className="small">{t("Page {page} of {pages}", { page, pages })}</span>
      <button className="btn btn-small" disabled={page >= pages} onClick={() => onPage(page + 1)}>
        {t("Next")} ›
      </button>
      <button className="btn btn-small" disabled={page >= pages} onClick={() => onPage(pages)} aria-label={t("Last page")} title={t("Last page")}>
        »
      </button>
      <span className="muted small">{t("{groups} groups · {n} files in the Dump", { groups: frames, n: total })}</span>
    </nav>
  );
}

export default function DumpPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const run = useRun();
  // 100 files per page (a group is never cut); the poll refreshes the page shown. The selection belongs to the
  // page: changing pages clears it, so "Accept selected" only ever takes files the user can see.
  // 0.46: the search and the quick filters (the address keeps them); a new search starts on page 1 with nothing selected
  const [params, setParams] = useSearchParams();
  const search = searchOf(params);
  const urlQ = params.get("q") ?? "";
  const [draft, setDraft] = useState(urlQ);
  const [typed, setTyped] = useState(urlQ); // the text the box last put into the address
  if (urlQ !== typed) {
    // the address changed by itself (back button, a link): the box follows it
    setTyped(urlQ);
    setDraft(urlQ);
  }
  const setParam = (key: SearchKey, value: string | null) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value) next.set(key, value);
        else next.delete(key);
        return next;
      },
      { replace: true },
    );
  useEffect(() => {
    const value = draft.trim();
    if (value === urlQ.trim()) return;
    const id = window.setTimeout(() => {
      setTyped(value);
      setParam("q", value || null);
    }, SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(id);
    // setParam is a new function on every render; the address and the text are what matter
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draft, urlQ]);
  const clearSearch = () => {
    setTyped("");
    setDraft("");
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        for (const k of SEARCH_KEYS) next.delete(k);
        return next;
      },
      { replace: true },
    );
  };
  const [paging, setPaging] = useState({ search, page: 1 });
  const page = paging.search === search ? paging.page : 1;
  const setPage = (n: number) => setPaging({ search, page: n });
  const listKey = ["dump", page, search];
  const { data, isLoading, isPlaceholderData, dataUpdatedAt, error: listError, refetch: refetchList, isFetching: listFetching } = useQuery({
    queryKey: listKey,
    queryFn: () => api.get<DumpData>(`/dump?page=${page}&frames=${DUMP_FRAMES_PER_PAGE}${search ? `&${search}` : ""}`),
    refetchInterval: 15000,
    placeholderData: (prev) => prev,
  });
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [barFolded, setBarFolded] = useState(false); // 0.77: the phone's selection bar folded to a handle
  const [selectedFor, setSelectedFor] = useState(search);
  if (selectedFor !== search) {
    // the selection belongs to the frames shown: a new search clears it
    setSelectedFor(search);
    setSelected(new Set());
  }
  const goToPage = (n: number) => {
    setSelected(new Set());
    setPage(n);
    window.scrollTo({ top: 0 });
  };
  useEffect(() => {
    // the last page emptied (files accepted): the server answered with the page that exists now
    if (data && !isPlaceholderData && data.page !== page) setPage(data.page);
  }, [data, page, isPlaceholderData]);
  // groups the user split into single cards (this session only); their cards edit one file at a time
  const [splitGroups, setSplitGroups] = useState<Set<string>>(new Set());
  const [savingGroup, setSavingGroup] = useState<string | null>(null);
  // cover preview: only the cover page is read; the comic opens when "Start reading" is pressed
  const [zoomed, setZoomed] = useState<DumpItem | null>(null);
  const [uploads, setUploads] = useState<UploadState[]>([]);
  const [kind, setKindState] = useState<UploadKind>(savedUploadKind);
  const setKind = (k: UploadKind) => {
    setKindState(k);
    try {
      localStorage.setItem(UPLOAD_KIND_KEY, k); // remembered on this device
    } catch {
      /* storage unavailable */
    }
  };
  const [dragging, setDragging] = useState(false);
  const { data: auth } = useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status"), staleTime: 60_000 });
  const [matching, setMatching] = useState<ComicDetail | null>(null);
  const [aiFor, setAiFor] = useState<{ comic: ComicDetail; item: DumpItem; provider: string } | null>(null);
  const pickAi = useAiProvider();
  const aiCap = useCapability("ai");
  const cvCap = useCapability("comicvine");
  // 0.37: the AI's answers for whole frames (one call per frame), kept on the server until the frame changes
  const { data: frameAi } = useQuery({
    queryKey: ["dump-ai-frames"],
    queryFn: () => api.get<FrameAiSuggestion[]>("/dump/ai-frames"),
    enabled: !!auth?.ai_providers?.length,
    refetchInterval: (q) => (q.state.data?.some((s) => s.status === "pending") ? 5000 : false),
  });
  const frameAiFor = (key: string) => frameAi?.find((s) => s.frame_key === key);
  // 0.44: AI splits of a frame into runs applied in the last day: each can be undone
  const { data: aiSplits } = useQuery({
    queryKey: ["dump-ai-splits"],
    queryFn: () => api.get<{ id: number; series: string | null; runs: number; files: number }[]>("/dump/ai-splits"),
    enabled: !!auth?.ai_providers?.length,
  });
  const [undoingSplit, setUndoingSplit] = useState<number | null>(null); // 0.45: one undo at a time
  const undoSplit = async (id: number) => {
    if (undoingSplit != null) return;
    setUndoingSplit(id);
    try {
      const res = await api.post<{ errors: string[] }>(`/dump/ai-frames/${id}/undo-split`);
      if (res.errors?.length) toast(serverText(res.errors[0]), "error");
      else toast(t("The split was undone"), "success");
    } catch (err) {
      toast(err instanceof ApiError ? serverText(err.message) : t("Error"), "error");
    }
    setUndoingSplit(null);
    qc.invalidateQueries({ queryKey: ["dump-ai-splits"] });
    edited();
  };
  const askFrameAi = async (members: DumpItem[]) => {
    const ids = members.filter((m) => !analysing(m)).map((m) => m.id);
    if (!ids.length) {
      toast(t("This file is still being analysed; edit it once its proposal is shown"), "error");
      return;
    }
    const provider = await pickAi();
    if (!provider) return;
    try {
      const res = await api.post<FrameAiSuggestion>("/dump/frame/ai", { item_ids: ids, provider, lang: getLang() });
      if (res.status === "pending") toast(t("The AI is looking at this frame — progress in the jobs panel"));
      else if (res.payload?._auto) toast(t("AI proposal applied to the frame"), "success");  // 0.51: a stored answer
      edited();
    } catch (err) {
      toast(err instanceof ApiError ? serverText(err.message) : t("Error"), "error");
    }
    qc.invalidateQueries({ queryKey: ["dump-ai-frames"] });
  };
  const [trashing, setTrashing] = useState<DumpItem | null>(null);
  // 0.42: "Trash all" of a frame (``frame``: its group key) or "Trash selected" (``frame`` null), waiting for the confirmation
  const [trashingMany, setTrashingMany] = useState<{ members: DumpItem[]; frame: string | null; label: string | null } | null>(null);
  // the Dump file and the library comic it would replace (same issue, or the same comic already in the library)
  const [replacing, setReplacing] = useState<{ item: DumpItem; target: { id: number; file_name: string } } | null>(null);
  // per item: embed metadata into the file on accept — on for CBZ, off for CBR/CB7 (needs conversion)
  const [embedOverride, setEmbedOverride] = useState<Record<number, boolean>>({});
  // ComicInfo.xml is written into the file only when the user wants it (Admin -> Settings, off by default):
  // rewriting a big archive takes minutes, and RealLibrary itself reads the sidecar next to the file
  const { data: adminSettings } = useQuery({ queryKey: ["settings"], queryFn: () => api.get<Settings>("/admin/settings") });
  const embedOf = (item: DumpItem) =>
    embedOverride[item.id] ?? (!!adminSettings?.write_comicinfo && [".cbz", ".zip"].includes(fileExt(item.comic.file_name)));
  const fileInput = useRef<HTMLInputElement>(null);

  const poll = () => {
    qc.invalidateQueries({ queryKey: ["dump"] });
    qc.invalidateQueries({ queryKey: ["dump-count"] });
  };
  /** After something the user changed here: the marks of the old list count no more, nor those of an accept that waits
   *  for its undo (a value typed right before "Accept" is saved after the click). */
  const edited = () => {
    dumpEdited(qc);
    for (const p of pendingRef.current) if (p.body.shown) p.body = { ...p.body, shown: {} };
  };
  const refresh = () => {
    edited();
    qc.invalidateQueries({ queryKey: ["dump-count"] });
  };

  const startUploads = async (files: File[]) => {
    if (!files.length) return;
    const offset = uploads.length;
    setUploads((u) => [...u, ...files.map((f) => ({ name: f.name, progress: 0 }))]);
    for (let i = 0; i < files.length; i++) {
      const f = files[i];
      const idx = offset + i;
      // over the limit (Admin -> Settings): refused here, before gigabytes go over the network for nothing
      const tooBig = tooBigToUpload(f, auth?.max_upload_gb);
      if (tooBig) {
        setUploads((u) =>
          u.map((x, j) => (j === idx ? { ...x, error: t("Larger than the upload limit ({size}, Admin → Files and disks)", { size: tooBig }) } : x)),
        );
        continue;
      }
      try {
        const res = (await uploadFile(`/api/upload?name=${encodeURIComponent(f.name)}&kind=${kind}&mtime=${f.lastModified / 1000}`, f, (p) =>
          setUploads((u) => u.map((x, j) => (j === idx ? { ...x, progress: p } : x))),
        )) as { reason?: string | null };
        setUploads((u) => u.map((x, j) => (j === idx ? { ...x, progress: 1, done: true, note: uploadNote(res) } : x)));
      } catch (err) {
        setUploads((u) => u.map((x, j) => (j === idx ? { ...x, error: err instanceof ApiError ? err.message : t("Error") } : x)));
      }
    }
    toast(t("Upload finished — proposals will appear in a moment"), "success");
    setTimeout(poll, 2500);
  };

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDragging(false);
    startUploads([...e.dataTransfer.files]);
  };

  // alone: the change stays on this file (a card of a split group); otherwise the server carries library,
  // format, publisher and series over to the other volumes of the series waiting in Dump
  // 0.28: a book goes to a library other than Books only when the user confirms it (the server answers 428)
  const [bookConfirm, setBookConfirm] = useState<{ message: string; retry: () => Promise<void> } | null>(null);
  // 0.50 item A: accepting frames the AI has not checked for series runs asks first
  const [uncheckedConfirm, setUncheckedConfirm] = useState<{ ids: number[]; allow: number[]; frames: number; versions?: string[]; owner?: boolean } | null>(null);
  // true when the server took the change: a field that failed goes back to the server's value
  const patch = async (item: DumpItem, changes: Partial<DumpItem> & { keep_library?: boolean; own_book?: boolean; run_choice?: string }, alone = false): Promise<boolean> => {
    if (analysing(item)) {
      toast(t("This file is still being analysed; edit it once its proposal is shown"), "error");
      return false;
    }
    try {
      const updated = await api.patch<DumpItem>(`/dump/items/${item.id}${alone ? "?alone=true" : ""}`, changes);
      qc.setQueryData<DumpData>(listKey, (d) => d && { ...d, items: d.items.map((x) => (x.id === item.id ? updated : x)) });
      edited(); // the other volumes of the series follow the edit (server side)
      return true;
    } catch (err) {
      if (err instanceof ApiError && err.status === 428) {
        setBookConfirm({ message: err.message, retry: async () => void (await patch(item, { ...changes, keep_library: true }, alone)) });
      } else toast(err instanceof ApiError ? err.message : t("Save failed"), "error");
      return false;
    }
  };

  // 1.4: "Ask the AI" on a card: one short question about what the file is (job dump_kind_check); the answer comes
  // back as a vote and a new proposal when the job ends (jobRefresh)
  // a magazine: an ordinary issue or a special (the server proposes the number, the topic and the place again)
  const setSpecial = async (item: DumpItem, special: boolean) => {
    if (await run(() => api.post(`/comics/${item.comic.id}/special`, { special }))) refresh();
  };

  // "Not a magazine" and "It is a magazine": to the first library of that kind, nothing to click without one
  const sendTo = (item: DumpItem, kind: "book" | "magazine") => {
    const id = firstLibraryId(data?.libraries ?? [], kind);
    return id != null ? () => void patch(item, { library_id: id }, true) : undefined;
  };

  const askKindAi = async (item: DumpItem) => {
    try {
      await api.post(`/dump/items/${item.comic.id}/kind-ai`, {});
      toast(t("The AI is asked what this file is; its answer shows up on the card"));
    } catch (err) {
      toast(err instanceof ApiError ? serverText(err.message) : t("Save failed"), "error");
    }
  };

  // a shared field edited on a group frame: exactly the frame's members get the change (their ids are sent), so
  // each counts as edited by the user and nothing outside the frame (another language, another run) follows
  const patchGroup = async (key: string, members: DumpItem[], changes: Partial<DumpItem> & { keep_library?: boolean }): Promise<boolean> => {
    const ready = members.filter((m) => !analysing(m));
    if (!ready.length) {
      toast(t("This file is still being analysed; edit it once its proposal is shown"), "error");
      return false;
    }
    setSavingGroup(key);
    let ok = false;
    try {
      const res = await api.patch<{ errors: string[] }>("/dump/frame", { item_ids: ready.map((m) => m.id), changes });
      if (res.errors?.length) toast(serverText(res.errors[0]), "error");
      else ok = true;
    } catch (err) {
      if (err instanceof ApiError && err.status === 428) {
        setBookConfirm({ message: err.message, retry: async () => void (await patchGroup(key, members, { ...changes, keep_library: true })) });
      } else toast(err instanceof ApiError ? err.message : t("Save failed"), "error");
    }
    setSavingGroup(null);
    edited();
    return ok;
  };

  const toggleSplit = (key: string) =>
    setSplitGroups((prev) => {
      const s = new Set(prev);
      if (s.has(key)) s.delete(key);
      else s.add(key);
      return s;
    });

  // "Accept" waits UNDO_SECONDS before it is sent: the files leave the list at once and "Undo" brings them back.
  // A file whose move fails comes back with the reason on the next refresh.
  const [pending, setPending] = useState<PendingAccept[]>([]);
  const pendingRef = useRef<PendingAccept[]>([]);
  const timers = useRef(new Map<number, number>());
  const setPendingBoth = (next: PendingAccept[]) => {
    pendingRef.current = next;
    setPending(next);
  };

  // files of accepts being sent: still hidden until the server hides them itself (a refetch in flight could
  // bring them back for a moment otherwise)
  const [sending, setSending] = useState<number[]>([]);
  // 0.42: accepts the server took: hidden until a list asked after them arrives (a poll that started before the
  // accept must not show the files again). Nothing else on the page waits for them: every other frame stays usable.
  const [sent, setSent] = useState<{ ids: number[]; at: number }[]>([]);
  useEffect(() => {
    if (sent.some((x) => dataUpdatedAt > x.at)) setSent((s) => s.filter((x) => dataUpdatedAt <= x.at));
  }, [dataUpdatedAt, sent]);

  // files an accept left in the Dump because their card says something else now than when they were accepted
  const [changedIds, setChangedIds] = useState<ReadonlySet<number>>(new Set());

  const send = async (p: PendingAccept) => {
    window.clearTimeout(timers.current.get(p.key));
    timers.current.delete(p.key);
    if (!pendingRef.current.some((x) => x.key === p.key)) return; // undone or already sent
    setSending((s) => [...s, ...p.hide]);
    setPendingBoth(pendingRef.current.filter((x) => x.key !== p.key));
    await qc.cancelQueries({ queryKey: ["dump"] });
    const before = qc.getQueryData<DumpData>(listKey);
    const gone = new Set(p.hide);
    qc.setQueryData<DumpData>(listKey, (d) => d && { ...d, items: d.items.filter((i) => !gone.has(i.comic.id)) });
    let res: { queued?: boolean; trashed?: number; skipped?: { comic_id: number; reason: string }[]; changed?: number[] } | undefined;
    const ok = await run(async () => {
      res = await api.post(p.url, p.body);
    });
    if (ok) setSent((s) => [...s, { ids: p.hide, at: Date.now() }]);
    setSending((s) => s.filter((id) => !gone.has(id)));
    if (!ok) {
      if (before) qc.setQueryData<DumpData>(listKey, before);
      poll();
      return;
    }
    if (p.kind === "trash") {
      const skipped = res?.skipped ?? [];
      toast(res?.queued ? t("Will be moved to the trash in a moment") : t("{n} file(s) moved to the trash", { n: res?.trashed ?? 0 }), "success");
      if (skipped.length) toast(t("{n} file(s) not trashed: {reason}", { n: skipped.length, reason: serverText(skipped[0].reason) }), "error");
      // 0.45: the sidebar badges and the trash size (Modal's trash summary) count these files too
      qc.invalidateQueries({ queryKey: ["badges"] });
      qc.invalidateQueries({ queryKey: ["trash-summary"] });
    } else {
      const changed = res?.changed ?? [];
      const moving = p.ids.length - changed.length;
      if (moving) toast(t("Moving {n} file(s) to the library…", { n: moving }));
      if (changed.length) toast(t("{n} file(s) changed before they were moved and stay in the Dump: look at their cards, then accept them again", { n: changed.length }), "error");
      setChangedIds((s) => new Set([...[...s].filter((id) => !p.ids.includes(id)), ...changed]));
    }
    qc.invalidateQueries({ queryKey: ["dump-count"] });
    setTimeout(poll, 1500);
  };

  /** 0.50 item A: the frames of these files that need the AI's run check and have no answer yet */
  const uncheckedFrames = (ids: number[]): string[] => {
    if (!data) return [];
    const keys = new Set(ids.map((id) => data.items.find((i) => i.id === id)?.group).filter((g): g is string => !!g));
    return [...keys].filter((k) => {
      const rc = data.run_checks?.[k];
      if (!rc?.needed || rc.check?.status === "ready") return false;
      // 0.64: a frame whose run only the user can settle (AI-only years) asks even without the background check
      return !!data.run_check_available || (rc.reasons ?? []).some((r) => OWNER_REASONS.includes(r));
    });
  };

  /** ``asVersions`` (0.59): "itemId:bookId": the file joins that library book as another quality version */
  // 0.79 (an unneeded question): a magazine name hint is no extra question on accept; the card's chip shows it
  const apply = (ids: number[], allowDuplicates: number[] = [], uncheckedOk = false, asVersions: string[] = []) => {
    // a series is a run: a file whose run is uncertain waits for the pick on its card; one that cannot belong to
    // the run of its target series is accepted only after "accept anyway"
    const gate = runGate(ids.map((id) => data?.items.find((i) => i.id === id)).filter((i): i is DumpItem => !!i));
    if (gate.waiting.length) {
      toast(t("{n} file(s) wait for your choice of run: pick the series on their cards", { n: gate.waiting.length }), "error");
      const wait = new Set(gate.waiting.map((i) => i.id));
      ids = ids.filter((id) => !wait.has(id));
      if (!ids.length) return;
    }
    const allowRuns = gate.impossible.map((i) => i.id);
    if (allowRuns.length) {
      const first = gate.impossible[0];
      const why = (first.match?.check?.reasons ?? []).map((r) => serverText(r)).join("; ");
      if (!window.confirm(t("{n} file(s) cannot belong to the run of the series they go to ({file}: {reason}). Accept anyway?", { n: allowRuns.length, file: first.comic.file_name, reason: why }))) return;
    }
    if (!uncheckedOk) {
      const unchecked = uncheckedFrames(ids);
      if (unchecked.length) {
        const owner = unchecked.some((k) => (data?.run_checks?.[k]?.reasons ?? []).some((r) => OWNER_REASONS.includes(r)));
        setUncheckedConfirm({ ids, allow: allowDuplicates, frames: unchecked.length, versions: asVersions, owner });
        return;
      }
    }
    const embedIds = ids.filter((id) => {
      const item = data?.items.find((i) => i.id === id);
      return item ? embedOf(item) && EMBEDDABLE.includes(fileExt(item.comic.file_name)) : false;
    });
    const p: PendingAccept = {
      key: Date.now() + Math.random(),
      kind: "accept",
      ids,
      hide: ids.map((id) => data?.items.find((i) => i.id === id)?.comic.id).filter((c): c is number => c != null),
      url: "/dump/apply",
      body: { item_ids: ids, write_comicinfo_items: embedIds, allow_duplicates: allowDuplicates, unchecked_ok: uncheckedOk, as_versions: asVersions, allow_runs: allowRuns, shown: shownOf(data?.items, ids) },
      until: Date.now() + UNDO_SECONDS * 1000,
    };
    queue(p);
  };

  /** 0.42: "Trash all" of a frame / "Trash selected": confirmed, then the same undo window as an accept. ``frame``:
   *  the server refuses when the frame's files changed meanwhile. */
  const trashMany = (members: DumpItem[], frame: string | null) => {
    const ids = members.map((m) => m.id).filter((id): id is number => id != null);
    queue({
      key: Date.now() + Math.random(),
      kind: "trash",
      ids,
      hide: members.map((m) => m.comic.id),
      url: "/dump/trash",
      body: { comic_ids: members.map((m) => m.comic.id), frame },
      until: Date.now() + UNDO_SECONDS * 1000,
    });
  };

  const queue = (p: PendingAccept) => {
    const ids = p.ids;
    // undo is for the latest action only: one that is still waiting is sent now (no stacked undo bars)
    for (const earlier of pendingRef.current) void send(earlier);
    setPendingBoth([...pendingRef.current, p]);
    setSelected((s) => new Set([...s].filter((id) => !ids.includes(id))));
    timers.current.set(p.key, window.setTimeout(() => send(p), UNDO_SECONDS * 1000));
  };

  const undo = (p: PendingAccept) => {
    window.clearTimeout(timers.current.get(p.key));
    timers.current.delete(p.key);
    setPendingBoth(pendingRef.current.filter((x) => x.key !== p.key));
    setSelected((s) => new Set([...s, ...p.ids.filter((id) => !(data?.items.find((i) => i.id === id)?.library_match))]));
  };


  // leaving the page or closing the tab does not lose an accept: whatever still waits is sent right away
  useEffect(() => {
    const flush = () => {
      for (const p of pendingRef.current) {
        window.clearTimeout(timers.current.get(p.key));
        sendOnLeave(p.url, p.body);
      }
      timers.current.clear();
      pendingRef.current = [];
    };
    window.addEventListener("pagehide", flush);
    return () => {
      window.removeEventListener("pagehide", flush);
      flush(); // the user went to another page of the app
      qc.invalidateQueries({ queryKey: ["dump-count"] });
    };
  }, [qc]);

  const rescan = async () => {
    if (!(await run(() => api.post("/dump/analyze")))) return;
    toast(t("Looking for new files in Dump…"));
    setTimeout(poll, 3000);
  };

  // loads the full comic for a dialog; a failure is shown as a toast
  const openComic = (item: DumpItem, then: (comic: ComicDetail) => void) =>
    run(async () => then(await api.get<ComicDetail>(`/comics/${item.comic.id}`)));

  // called from Confirm, which reports a failure and keeps the dialog open
  const trash = async (item: DumpItem) => {
    const res = await api.post<{ queued?: boolean }>(`/dump/items/${item.comic.id}/trash`);
    // queued: another job holds the Dump; the file leaves the list now and goes to the trash once it is free
    toast(res?.queued ? t("Will be moved to the trash in a moment") : t("Moved to trash"), "success");
    poll();
  };

  // called from Confirm, which reports a failure and keeps the dialog open
  const replaceExisting = async (item: DumpItem, targetId: number) => {
    const res = await api.post<{ comic_id: number }>(`/dump/items/${item.comic.id}/replace`, { target_id: targetId });
    toast(t("Replaced — progress and metadata kept, the old file is in the trash"), "success");
    poll();
    qc.invalidateQueries({ queryKey: ["comic", String(res.comic_id)] });
  };

  const waiting = new Set([...pending.flatMap((p) => p.hide), ...sending, ...sent.flatMap((x) => x.ids)]);
  const items = (data?.items ?? []).filter((i) => !waiting.has(i.comic.id))
    .map((i) => (changedIds.has(i.id) && !i.message ? { ...i, message: CHANGED_SINCE } : i));
  const ready = items.filter(isReady);
  // a ticked file that left the list (accepted elsewhere, moved by a job) must not be sent by "Accept selected"
  const pruned = data ? pruneSelection(selected, items.map((i) => i.id)) : null;
  if (pruned) setSelected(pruned);
  const allSelected = ready.length > 0 && ready.every((i) => selected.has(i.id));
  const libName = (id: number | null) => data?.libraries.find((l) => l.id === id);
  const relPath = (path: string, libraryId: number | null) => {
    const lib = libName(libraryId);
    return lib && path.startsWith(lib.path) ? path.slice(lib.path.length).replace(/^\//, "") : path;
  };

  // files of one series (as proposed now: the server recomputes the groups on every list, so a file the
  // analysis finishes later joins its series) form a group, shown where its newest file would be
  const byGroup = new Map<string, DumpItem[]>();
  for (const i of items) if (i.group) byGroup.set(i.group, [...(byGroup.get(i.group) ?? []), i]);
  const entries: DumpEntry[] = [];
  for (const i of items) {
    const members = i.group ? byGroup.get(i.group) : undefined;
    if (!members || members.length < 2) entries.push({ item: i });
    else if (members[0] === i) entries.push({ group: i.group, members: inReadingOrder(members) });
  }

  const toggleSelected = (ids: number[], on: boolean) => {
    const s = new Set(selected);
    for (const id of ids) {
      if (on) s.add(id);
      else s.delete(id);
    }
    setSelected(s);
  };

  const libraryOptions = data?.libraries.map((l) => (
    <option key={l.id} value={l.id}>
      {l.name} {l.kind !== "comic" && !l.name.toLowerCase().includes(l.kind) ? `(${t(KIND_LABELS[l.kind])})` : ""}
    </option>
  ));

  const renderItem = (item: DumpItem, alone: boolean) => {
    const lib = libName(item.library_id);
    const relDest = relPath(item.dest_path, item.library_id);
    return (
      <div key={item.comic.id} className={cx("dump-item", selected.has(item.id) && "selected", item.status === "error" && "has-error")}>
        <label className="dump-check">
          <input
            type="checkbox"
            disabled={!isReady(item)}
            checked={selected.has(item.id)}
            onChange={(e) => toggleSelected([item.id], e.target.checked)}
          />
        </label>
        <button type="button" className="dump-cover" title={t("Enlarge the cover")} onClick={() => setZoomed(item)}>
          <Cover src={item.comic.cover_url} alt={item.comic.file_name} />
        </button>
        <div className="dump-body">
          <div className="dump-file">
            <span className="strong break">
              {item.comic.file_name} <AttachmentChip item={item} /> <BookAttachmentChip item={item} /> <MagazineChip item={item} /> <BestVersion marks={item} />
            </span>
            <KindEvidenceRow item={item} libraries={data?.libraries ?? []} onPick={(id) => void patch(item, { library_id: id }, true)} onAskAi={() => void askKindAi(item)} />
            <span className="muted small" title={item.sha256 ? `SHA-256 ${item.sha256}` : undefined}>
              {bytes(item.comic.file_size)}
              {pagesLabel(item.comic) && <> · <span title={pagesHint(item.comic)}>{pagesLabel(item.comic)}</span></>}
              {item.sha256 && <> · SHA-256 {item.sha256.slice(0, 12)}…</>}
            </span>
            {item.pending && (
              <span className="chip" title={t("Another job is working on the Dump; your change is saved as soon as it lets go")}>
                {t("Saving…")}
              </span>
            )}
            {analysing(item) && (
              <span className="chip" title={t("The app is preparing a proposal for this file; it shows up here by itself")}>
                {t("Analysing…")}
              </span>
            )}
          </div>
          <div className="dump-fields">
            <label className="field">
              <span>{t("Library")}</span>
              <select value={item.library_id ?? ""} onChange={(e) => patch(item, { library_id: Number(e.target.value) }, alone)}>
                <option value="" disabled>
                  — {t("choose")} —
                </option>
                {libraryOptions}
              </select>
            </label>
            <EditableField
              label={t("Publisher")}
              hint={aiPublisher(item) && <AiHint sources={item.publisher_sources} />}
              value={item.publisher}
              placeholder={t("No publisher")}
              onSave={(v) => patch(item, { publisher: v }, alone)}
              suggest={{ field: "publisher" }}
            />
            {showsBookType(lib?.kind, item.format) ? (
              // 0.56: a book: Author, Title, Cycle + Volume (dumpBookFields.ts); its series is the cycle, else its title
              <>
                <EditableField
                  label={t("Author")}
                  value={authorShown(item)}
                  placeholder={t("Name, another name")}
                  onSave={(v) => patch(item, authorChange(v), true)}
                  wide
                  suggest={{ field: "author" }}
                />
                <EditableField label={t("Title")} value={item.title} onSave={(v) => patch(item, titleChange(item, v), true)} wide />
                <EditableField
                  label={t("Cycle")}
                  value={item.book_cycle ?? null}
                  // 0.79: an empty cycle read as "missing"; a standalone book has none on purpose
                  placeholder={t("none (a book without a cycle)")}
                  onSave={(v) => patch(item, cycleChange(item, v), alone)}
                  wide
                  suggest={{ field: "cycle", libraryId: item.library_id }}
                />
                <EditableField
                  label={t("Volume")}
                  value={item.book_cycle ? item.number : null}
                  placeholder={item.book_cycle ? "" : t("no cycle")}
                  onSave={(v) => {
                    if (item.book_cycle) return patch(item, { number: v }, true);
                    toast(t("Give the cycle first"), "info");
                    return false;
                  }}
                />
                {/* 0.77: the book's edition, the file's own field (PATCH /comics: locked like the editor's) */}
                <EditableField
                  label={t("Edition")}
                  value={item.comic.edition ? editionShown(item.comic.edition) : null}
                  placeholder={t("e.g. II")}
                  onSave={async (v) => {
                    if (analysing(item)) return false;
                    const ok = await run(() => api.patch(`/comics/${item.comic.id}`, { edition: v.trim() || null }));
                    if (ok) refresh();
                    return ok;
                  }}
                />
                {/* 0.79: the book's universe (bookUniverses.ts), shared by the frame like the cycle; written to
                    the book's series on accept */}
                <EditableField
                  label={t("Universe")}
                  value={universeShown(item)}
                  placeholder={item.series_universe ?? t("none")}
                  onSave={(v) => patch(item, universeChange(v), alone)}
                  wide
                  suggest={{ field: "universe", libraryId: item.library_id, kind: "book" }}
                />
              </>
            ) : (
              <>
                <EditableField
                  label={t("Series name")}
                  value={item.series}
                  onSave={(v) => patch(item, { series: v }, alone)}
                  wide
                  suggest={{ field: "series", libraryId: item.library_id }}
                  onPickRow={(name, key) => patch(item, { series: name, run_choice: `s:${key}` }, true)}
                />
                <EditableField
                  label={lib?.kind === "magazine" ? t("Issue number") : t("Number / volume")}
                  value={item.number}
                  onSave={(v) => patch(item, { number: v }, alone)}
                  hint={rangeHint(item)}
                />
                {lib?.kind === "magazine" && (
                  <EditableField label={t("Topic")} value={item.title} onSave={(v) => patch(item, { title: v }, true)} wide={!!item.magazine?.special} />
                )}
              </>
            )}
            <EditableField
              label={t("Year")}
              value={item.year?.toString() ?? null}
              onSave={(v) => {
                const year = wholeNumber(v, 1, 9999);
                if (year === undefined) {
                  toast(t("Year must be a number, e.g. 2016"), "error");
                  return false;
                }
                return patch(item, { year }, alone);
              }}
              inputMode="numeric"
            />
            {/* 0.77: magazines have no runs (no start year) */}
            {!showsBookType(lib?.kind, item.format) && lib?.kind !== "magazine" && <EditableField
              label={t("Start year")}
              hint={fromAiSplit(item) && <AiSplitHint />}
              value={item.run_year != null ? String(item.run_year) : null}
              placeholder={item.run_year_hint != null ? String(item.run_year_hint) : t("automatic")}
              inputMode="numeric"
              onSave={(v) => {
                const year = parseRunYear(v);
                if (year === undefined) {
                  toast(t("The start year must be a year from 1930 to next year, or empty"), "error");
                  return false;
                }
                return patch(item, { run_year: year }, true); // this file only: it moves to the frame of that run
              }}
            />}
            <label className="field">
              <span>{t("Language")}</span>
              <select
                value={item.comic.language ?? ""}
                onChange={async (e) => {
                  if (await run(() => api.patch(`/comics/${item.comic.id}`, { language: e.target.value || null }))) refresh();
                }}
              >
                <option value="">{t("Unknown")}</option>
                {LANGUAGES.map(([code, label]) => (
                  <option key={code} value={code}>
                    {t(label)}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>{t("Format")}</span>
              <select value={item.format} onChange={(e) => patch(item, { format: e.target.value as Format }, alone)}>
                {formatsFor(libName(item.library_id)?.kind, item.format).map((f) => (
                  <option key={f} value={f}>
                    {formatLabel(f, libName(item.library_id)?.kind)}
                  </option>
                ))}
              </select>
            </label>
            {showsBookType(lib?.kind, item.format) && (
              <BookTypeField value={item.book_type ?? null} ai={bookTypeByAi(item.edited)} onPick={(v) => patch(item, bookTypeChange(v), true)} />
            )}
            {showsBookType(lib?.kind, item.format) && <DumpIsbnField key={item.comic.id} comicId={item.comic.id} value={item.comic.isbn} />}
          </div>
          {/* no description here: the series gets its text once, on the series page */}
          {relDest && (
            <div className="dest">
              → {lib?.name}: <code>{relDest}</code>
            </div>
          )}
          {!(item.match?.uncertain || item.match?.target) && (
            <ExistingSeries item={item} onTakeName={(name) => patch(item, { series: name }, alone)} />
          )}
          <RunMatchLine item={item} onChoose={(choice) => patch(item, { run_choice: choice }, true)} />
          <RunInfoLine info={item.run_info} />
          <DumpExtrasNote items={[item]} />
          <BookAttachmentNote item={item} />
          <MagazineAsk item={item} onMagazine={sendTo(item, "magazine")} />
          <MagazineNote item={item} onNotMagazine={sendTo(item, "book")} onSpecial={(special) => void setSpecial(item, special)} />
          {item.library_match && (
            <div className="replace-box match-box small">
              <div>
                <div className="warn-text strong">
                  <TriangleAlert size={14} /> {t("This file is already in the library")} ({item.library_match.library_name}):
                </div>
                <div>
                  <Link to={`/comic/${item.library_match.id}`} className="break">
                    {item.library_match.path}
                  </Link>
                </div>
                <div>{matchReason(item.library_match)}</div>
                {item.library_match.match !== "identical" && (
                  <dl className="compare">
                    <div>
                      <dt>{t("This file")}</dt>
                      <dd>
                        {[bytes(item.comic.file_size), pagesLabel(item.comic), `${t("file date")} ${fileDate(item.comic.original_date)}`].filter(Boolean).join(" · ")}
                        <NewerTag dates={[item.comic.original_date, item.library_match.original_date]} index={0} />
                      </dd>
                    </div>
                    <div>
                      <dt>{t("In library")}</dt>
                      <dd>
                        {[bytes(item.library_match.file_size), pagesLabel(item.library_match), `${t("file date")} ${fileDate(item.library_match.original_date)}`].filter(Boolean).join(" · ")}
                        <NewerTag dates={[item.comic.original_date, item.library_match.original_date]} index={1} />
                      </dd>
                    </div>
                    {metadataDiff(item.library_match) && (
                      <div>
                        <dt>{t("Metadata files that differ")}</dt>
                        <dd className="break">{metadataDiff(item.library_match)}</dd>
                      </div>
                    )}
                  </dl>
                )}
              </div>
              <div className="row gap-s wrap">
                <button className="btn btn-small btn-primary" onClick={() => setTrashing(item)} title={t("The library copy stays as it is")}>
                  <Trash2 size={14} /> {t("Keep the library copy, trash this file")}
                </button>
                {item.library_match.match !== "identical" && (
                  <button
                    className="btn btn-small"
                    onClick={() => item.library_match && setReplacing({ item, target: item.library_match })}
                  >
                    {t("Replace the library file with this one")}
                  </button>
                )}
                <button className="btn btn-small btn-ghost" onClick={() => apply([item.id], [item.id])}>
                  {t("Keep both (import anyway)")}
                </button>
              </div>
            </div>
          )}
          {!item.library_match && item.replace_candidate && (
            <div className="replace-box small">
              <div>
                {/* an issue is a comic's or a magazine's; a book is a book */}
                {item.format === "book" ? t("The same book is already in the library") : t("The same issue is already in the library")} ({item.replace_candidate.library_name}):{" "}
                <Link to={`/comic/${item.replace_candidate.id}`} className="strong">
                  {item.replace_candidate.file_name}
                </Link>
                <TwinCompare mine={item.comic} twin={item.replace_candidate} covers={item.replace_candidate.covers} sizes={false} />
                <dl className="compare">
                  <div>
                    <dt>{t("This file")}</dt>
                    <dd>
                      {[bytes(item.comic.file_size), pagesLabel(item.comic), ...qualityParts(item.comic.quality), `${t("file date")} ${fileDate(item.comic.original_date)}`].filter(Boolean).join(" · ")}
                      <NewerTag dates={[item.comic.original_date, item.replace_candidate.original_date]} index={0} />
                    </dd>
                  </div>
                  <div>
                    <dt>{t("In library")}</dt>
                    <dd>
                      {[
                        bytes(item.replace_candidate.file_size),
                        pagesLabel(item.replace_candidate),
                        ...qualityParts(item.replace_candidate.quality),
                        `${t("file date")} ${fileDate(item.replace_candidate.original_date)}`,
                      ].filter(Boolean).join(" · ")}
                      <NewerTag dates={[item.comic.original_date, item.replace_candidate.original_date]} index={1} />
                    </dd>
                  </div>
                </dl>
              </div>
              <button
                className="btn btn-small"
                onClick={() => item.replace_candidate && setReplacing({ item, target: item.replace_candidate })}
              >
                {t("Replace it with this file")}
              </button>
            </div>
          )}
          {!item.library_match && !item.replace_candidate && !!item.other_run_issues?.length && (
            <OtherRunNote item={item} />
          )}
          {!item.library_match && item.library_book?.joins === "format" && (
            <div className="replace-box small book-version-box">
              <div>
                <Layers size={14} aria-hidden /> {t("Joins the book:")}{" "}
                <Link to={`/comic/${item.library_book.book_id}`} className="strong break">
                  {item.library_book.title}
                </Link>{" "}
                ({item.library_book.book_format}) {t("as the {format} format", { format: item.library_book.format })}{" "}
                <span className="muted">
                  · {{ isbn: t("same ISBN"), title: t("same title and author"), name: t("same file name") }[item.library_book.how]}
                </span>
                {!item.library_book.room && (
                  <div className="muted">{t("That book already has 4 formats: accepted, this file becomes a book of its own.")}</div>
                )}
              </div>
            </div>
          )}
          {!item.library_match && item.book_version && (
            <div className="replace-box small book-version-box">
              <div>
                <Layers size={14} aria-hidden />{" "}
                {t("This book is already in the library as {format}:", { format: item.book_version.format })}{" "}
                <Link to={`/comic/${item.book_version.book_id}`} className="strong break">
                  {item.book_version.title}
                </Link>{" "}
                <span className="muted">
                  {t("{n} of at most 3 quality versions of this format", { n: item.book_version.versions })}
                </span>
                {item.book_version.size_label && (
                  // the size options the book would have: this file and the versions already in the library
                  <div className="row gap-s wrap">
                    <span className="muted">{t("this file")}:</span>
                    <SizeLabel label={item.book_version.size_label} size={item.comic.file_size} />
                    <span className="muted">{t("in library")}:</span>
                    {(item.book_version.book_sizes ?? []).map((v) => (
                      <SizeLabel key={v.id} label={v.label} size={v.size} />
                    ))}
                  </div>
                )}
                {item.book_version.on_accept !== undefined ? (
                  // 0.66: the same book in the same format is a quality version: joined on accept by default
                  item.book_version.room ? (
                    <label className="check small">
                      <input
                        type="checkbox"
                        checked={!item.book_version.own}
                        onChange={(e) => patch(item, { own_book: !e.target.checked }, true)}
                      />{" "}
                      {t("Accepted, it joins that book as another quality version (untick: a book of its own)")}
                    </label>
                  ) : (
                    <div className="muted">
                      {t("That format already has 3 quality versions: accepted, it becomes a book of its own (a duplicate).")}
                    </div>
                  )
                ) : (
                  <div className="muted">
                    {item.book_version.room
                      ? t("Add it as another quality version of that book, or accept it as a book of its own (a duplicate to decide on the Duplicates page).")
                      : t("That format already has 3 quality versions: accepted, it becomes a book of its own (a duplicate).")}
                  </div>
                )}
              </div>
              {item.book_version.room && item.book_version.on_accept === undefined && (
                <button
                  className="btn btn-small btn-primary"
                  disabled={!item.dest_path || !!item.comic.error || item.unpack?.status === "pending"}
                  onClick={() => item.book_version && apply([item.id], [], false, [`${item.id}:${item.book_version.book_id}`])}
                >
                  <Layers size={14} /> {t("Add as another quality version")}
                </button>
              )}
            </div>
          )}
          {!!item.damaged_pages?.length && <DamagedPagesNote pages={item.damaged_pages} />}
          {/* the library-match box above already explains a duplicate, so skip the raw server message then */}
          {item.unpack && item.unpack.status !== "extracted" ? (
            <UnpackNote item={item} onRetry={() => run(async () => {
              await api.post(`/dump/items/${item.comic.id}/unpack`);
              toast(t("Unpacking started"), "success");
              edited();
            })} />
          ) : item.unreadable ? (
            <UnreadableBadge reason={item.unreadable.reason} />
          ) : (item.comic.error || (item.message && !item.library_match)) && (
            <div className="warn-text small">
              <TriangleAlert size={14} /> {item.comic.error ?? serverText(item.message ?? "")}
            </div>
          )}
          {EMBEDDABLE.includes(fileExt(item.comic.file_name)) && !item.unpack && (
            <label
              className="check small"
              title={
                [".cbz", ".zip"].includes(fileExt(item.comic.file_name))
                  ? undefined
                  : t("RAR cannot be written, so CBR/CB7 files are converted to CBZ (images unchanged, the original goes to the trash).")
              }
            >
              <input
                type="checkbox"
                checked={embedOf(item)}
                onChange={(e) => setEmbedOverride({ ...embedOverride, [item.id]: e.target.checked })}
              />
              {[".cbz", ".zip"].includes(fileExt(item.comic.file_name))
                ? t("Write metadata into the file (ComicInfo.xml)")
                : t("Convert to CBZ and write metadata into the file")}
            </label>
          )}
          <div className="row gap-s wrap">
            <button
              className="btn btn-small btn-primary"
              disabled={!item.dest_path || !!item.comic.error || !!item.library_match || item.unpack?.status === "pending"}
              onClick={() => apply([item.id])}
            >
              <Check size={14} /> {t("Accept")}
            </button>
            {/* books never go to ComicVine (0.28); offered for comics and manga only (the kinds the
                automatic lookups use too, NO_COMICVINE_KINDS), never for books, artbooks, magazines, videos, audiobooks */}
            {(lib?.kind === "comic" || lib?.kind === "manga") && item.format !== "book" && cvCap.show && (
              <button className="btn btn-small" onClick={() => openComic(item, setMatching)} disabled={cvCap.disabled} title={cvCap.hint || undefined}>
                <WandSparkles size={14} /> {t("Match on ComicVine")}
              </button>
            )}
            {aiCap.show && (
              <button
                className="btn btn-small"
                disabled={aiCap.disabled}
                title={aiCap.hint || undefined}
                onClick={async () => {
                  const provider = await pickAi();
                  if (provider) openComic(item, (comic) => setAiFor({ comic, item, provider }));
                }}
              >
                <Sparkles size={14} /> {t("AI assist")}
              </button>
            )}
            <Link className="btn btn-small" to={`/read/${item.comic.id}`}>
              <BookOpen size={14} /> {t("Preview")}
            </Link>
            <button className="btn btn-small btn-danger-ghost" onClick={() => setTrashing(item)}>
              <Trash2 size={14} /> {t("Move to trash")}
            </button>
          </div>
        </div>
      </div>
    );
  };

  // one frame for the files of a group: shared fields edited once, the volumes listed compactly
  const renderGroup = (key: string, members: DumpItem[]) => {
    // a book frame shows its book, not its attachment
    const first = members.find((m) => m.format !== "attachment") ?? members[0];
    // lowest to highest number, whatever the order of the list (two runs are listed by year)
    const numbered = members.filter((m) => m.number).sort(byNumber);
    // a file with a range of chapters ends the frame's numbers with its last one
    const ends = numbered.map((m) => m.number_last ?? m.number ?? "");
    const lastNumber = ends.reduce((a, b) => (b.localeCompare(a, undefined, { numeric: true }) > 0 ? b : a), "");
    const range =
      numbered.length && numberLabel({
        number: lastNumber !== numbered[0].number ? `${numbered[0].number}–${lastNumber}` : numbered[0].number,
        number_kind: first.comic.number_kind,
        format: first.format,
      });
    // one book = one frame (its formats, versions and attachments): an attachment follows its book, so
    // the frame's fields show and change the book's files; only the library reaches every file
    const bookFiles = members.filter((m) => m.format !== "attachment");
    const shared = bookFiles.length ? bookFiles : members;
    const library = common(members, (m) => m.library_id);
    const publisher = common(shared, (m) => m.publisher);
    const series = common(shared, (m) => m.series);
    const format = common(shared, (m) => m.format);
    const runYear = common(shared, (m) => m.run_year ?? null);
    const runHint = common(shared, (m) => m.run_year_hint ?? null);
    const bookType = common(shared, (m) => m.book_type ?? null);
    const lib = libName(first.library_id);
    const folder = first.dest_path ? relPath(first.dest_path.replace(/\/[^/]*$/, ""), first.library_id) : "";
    const size = members.reduce((n, m) => n + m.comic.file_size, 0);
    const selectable = members.filter(isReady);
    const nSelected = selectable.filter((m) => selected.has(m.id)).length;
    // 0.42: the frame's buttons follow the selection inside the frame (10 of 246 ticked: "Accept selected (10)",
    // never a click away from all 246); nothing ticked here: the whole frame
    const chosen = selectable.filter((m) => selected.has(m.id));
    const tickedHere = members.filter((m) => selected.has(m.id));
    const allSelected = selectable.length > 0 && nSelected === selectable.length;
    const embeddable = members.filter((m) => EMBEDDABLE.includes(fileExt(m.comic.file_name)));
    const saving = savingGroup === key;
    const different = `— ${t("Different values")} —`;
    return (
      <div key={`group:${key}`} className={cx("dump-item dump-group", nSelected > 0 && "selected")}>
        <label className="dump-check">
          <input
            type="checkbox"
            aria-label={t("Select the whole group")}
            disabled={!selectable.length}
            checked={allSelected}
            ref={(el) => {
              if (el) el.indeterminate = nSelected > 0 && !allSelected;
            }}
            onChange={() => toggleSelected(selectable.map((m) => m.id), !allSelected)}
          />
        </label>
        <button type="button" className="dump-cover dump-group-cover" title={t("Enlarge the cover")} onClick={() => setZoomed(first)}>
          <Cover src={first.comic.cover_url} alt={first.comic.file_name} />
          <span className="count-pill">{members.length}</span>
        </button>
        <div className="dump-group-head">
          <div className="dump-file">
            <span className="strong break">{series.mixed ? first.comic.file_name : (series.value ?? first.comic.file_name)}</span>
            <span className="muted small">{[tn(members.length, "{n} file", "{n} files"), range, bytes(size)].filter(Boolean).join(" · ")}</span>
          </div>
          {first.dest_path && (
            <div className="dest">
              → {lib?.name}: <code>{folder || "/"}</code>
            </div>
          )}
          {!series.mixed && !members.some((m) => m.match?.uncertain || m.match?.target) && (
            <ExistingSeries item={first} onTakeName={(name) => patchGroup(key, shared, { series: name })} />
          )}
          {!series.mixed && members.every((m) => m.run_info?.issues_from === first.run_info?.issues_from) && (
            <RunInfoLine info={first.run_info} />
          )}
          <DumpExtrasNote items={members} />
        </div>
        <div className="dump-body">
          <fieldset className="dump-group-edit" disabled={saving}>
            <div className="dump-fields">
              <label className="field">
                <span>{t("Library")}</span>
                <select
                  value={library.mixed ? "" : (library.value ?? "")}
                  onChange={(e) => patchGroup(key, members, { library_id: Number(e.target.value) })}
                >
                  <option value="" disabled>
                    {library.mixed ? different : `— ${t("choose")} —`}
                  </option>
                  {libraryOptions}
                </select>
              </label>
              <EditableField
                label={t("Publisher")}
                hint={!publisher.mixed && shared.every(aiPublisher) && <AiHint sources={members[0].publisher_sources} />}
                value={publisher.mixed ? null : publisher.value}
                placeholder={publisher.mixed ? t("Different values") : t("No publisher")}
                onSave={(v) => patchGroup(key, shared, { publisher: v })}
                suggest={{ field: "publisher" }}
              />
              <EditableField
                label={t("Series name")}
                value={series.mixed ? null : series.value}
                placeholder={series.mixed ? t("Different values") : undefined}
                onSave={(v) => patchGroup(key, shared, { series: v })}
                wide
                suggest={{ field: "series", libraryId: library.mixed ? null : library.value }}
              />
              <EditableField
                label={t("Start year")}
                hint={!runYear.mixed && runYear.value != null && shared.every(fromAiSplit) && <AiSplitHint />}
                value={runYear.mixed || runYear.value == null ? null : String(runYear.value)}
                placeholder={runYear.mixed ? t("Different values") : runHint.mixed || runHint.value == null ? t("automatic") : String(runHint.value)}
                inputMode="numeric"
                onSave={(v) => {
                  const year = parseRunYear(v);
                  if (year === undefined) {
                    toast(t("The start year must be a year from 1930 to next year, or empty"), "error");
                    return false;
                  }
                  return patchGroup(key, shared, { run_year: year });
                }}
              />
              <label className="field">
                <span>{t("Format")}</span>
                <select value={format.mixed ? "" : format.value} onChange={(e) => patchGroup(key, shared, { format: e.target.value as Format })}>
                  {format.mixed && (
                    <option value="" disabled>
                      {different}
                    </option>
                  )}
                  {formatsFor(library.mixed ? null : lib?.kind, format.mixed ? null : format.value).map((f) => (
                    <option key={f} value={f}>
                      {formatLabel(f, lib?.kind)}
                    </option>
                  ))}
                </select>
              </label>
              {!library.mixed && !format.mixed && showsBookType(lib?.kind, format.value) && (() => {
                // 0.56: one author for every file of a book frame (each file keeps it as its own edit)
                const authors = new Set(shared.map(authorShown));
                const mixed = authors.size > 1;
                return (
                  <EditableField
                    label={t("Author")}
                    value={mixed ? null : [...authors][0] || null}
                    placeholder={mixed ? t("Different values") : t("Name, another name")}
                    onSave={(v) => patchGroup(key, shared, authorChange(v))}
                    wide
                    suggest={{ field: "author" }}
                  />
                );
              })()}
              {!library.mixed && !format.mixed && showsBookType(lib?.kind, format.value) && (() => {
                // 0.79: one universe for every file of a book frame (each file keeps it as its own edit)
                const universes = new Set(shared.map((m) => m.universe ?? ""));
                const mixed = universes.size > 1;
                return (
                  <EditableField
                    label={t("Universe")}
                    value={mixed ? null : [...universes][0] || null}
                    placeholder={mixed ? t("Different values") : first.series_universe ?? t("none")}
                    onSave={(v) => patchGroup(key, shared, universeChange(v))}
                    wide
                    suggest={{ field: "universe", libraryId: first.library_id, kind: "book" }}
                  />
                );
              })()}
              {!library.mixed && !format.mixed && showsBookType(lib?.kind, format.value) && (
                <BookTypeField
                  value={bookType.mixed ? null : bookType.value}
                  mixed={bookType.mixed}
                  ai={!bookType.mixed && bookType.value != null && shared.every((m) => bookTypeByAi(m.edited))}
                  onPick={(v) => patchGroup(key, shared, bookTypeChange(v))}
                />
              )}
            </div>
            <div className="muted small">
              {saving
                ? t("Saving…")
                : shared.length < members.length
                  ? t("Changes apply to the book's {n} files; its attachments follow the book", { n: shared.length })
                  : t("Changes apply to all {n} files", { n: members.length })}
            </div>
          </fieldset>
          <RunCheckBadge info={data?.run_checks?.[key]} available={!!data?.run_check_available} />
          {frameAiFor(key) && <FrameAiPanel key={`${frameAiFor(key)?.id}-${frameAiFor(key)?.status}`} suggestion={frameAiFor(key) as FrameAiSuggestion} members={members} kind={lib?.kind} />}
          <ul className="dump-members">
            {members.map((m) => (
              <li key={m.comic.id} className={cx("dump-member", selected.has(m.id) && "selected", m.magazine?.special && "has-topic")}>
                <input
                  type="checkbox"
                  aria-label={m.comic.file_name}
                  disabled={!isReady(m)}
                  checked={selected.has(m.id)}
                  onChange={(e) => toggleSelected([m.id], e.target.checked)}
                />
                <button type="button" className="dump-cover dump-member-cover" title={t("Enlarge the cover")} onClick={() => setZoomed(m)}>
                  <Cover src={m.comic.cover_url} alt={m.comic.file_name} />
                </button>
                <div className={cx("dump-member-main", m.lower_quality && "lower-quality")}>
                  <span className="break small">
                    {m.comic.file_name} <AttachmentChip item={m} /> <BookAttachmentChip item={m} /> <MagazineChip item={m} /> <BestVersion marks={m} />
                  </span>
                  <KindEvidenceRow item={m} libraries={data?.libraries ?? []} onPick={(id) => void patch(m, { library_id: id }, true)} onAskAi={() => void askKindAi(m)} />
                  <RunMatchLine item={m} onChoose={(choice) => patch(m, { run_choice: choice }, true)} />
                  <MagazineAsk item={m} onMagazine={sendTo(m, "magazine")} />
                  {m.magazine && <div><SpecialSwitch item={m} onSpecial={(special) => void setSpecial(m, special)} /></div>}
                  <span className="muted small">
                    {bytes(m.comic.file_size)}
                    {pagesLabel(m.comic) && <> · <span title={pagesHint(m.comic)}>{pagesLabel(m.comic)}</span></>}
                    {analysing(m) && <> · {t("Analysing…")}</>}
                  </span>
                  {m.library_match && (
                    <span className="warn-text small dump-member-warn">
                      <TriangleAlert size={13} />
                      <span>
                        {t("This file is already in the library")}:{" "}
                        <Link to={`/comic/${m.library_match.id}`} className="break">
                          {m.library_match.path}
                        </Link>{" "}
                        <span className="muted">— {matchReason(m.library_match)}</span>{" "}
                        <button className="btn btn-small" onClick={() => setTrashing(m)}>
                          {t("Trash this file")}
                        </button>{" "}
                        {m.library_match.match !== "identical" && (
                          <button className="btn btn-small btn-ghost" onClick={() => m.library_match && setReplacing({ item: m, target: m.library_match })}>
                            {t("Replace")}
                          </button>
                        )}{" "}
                        <button className="btn btn-small btn-ghost" onClick={() => apply([m.id], [m.id])}>
                          {t("Keep both")}
                        </button>
                      </span>
                    </span>
                  )}
                  {!m.library_match && m.replace_candidate && (
                    <span className="small dump-member-warn">
                      <TriangleAlert size={13} className="warn-text" />
                      <span>
                        {m.format === "book" ? t("The same book is already in the library") : t("The same issue is already in the library")} ({m.replace_candidate.library_name}):{" "}
                        <Link to={`/comic/${m.replace_candidate.id}`} className="break">
                          {m.replace_candidate.file_name}
                        </Link>{" "}
                        <TwinCompare mine={m.comic} twin={m.replace_candidate} covers={m.replace_candidate.covers} />
                        <button className="btn btn-small btn-ghost" onClick={() => m.replace_candidate && setReplacing({ item: m, target: m.replace_candidate })}>
                          {t("Replace")}
                        </button>
                      </span>
                    </span>
                  )}
                  {!m.library_match && !m.replace_candidate && !!m.other_run_issues?.length && (
                    <span className="small dump-member-warn">
                      <OtherRunNote item={m} compact />
                    </span>
                  )}
                  {m.unpack && m.unpack.status !== "extracted" && (
                    <span className="small dump-member-warn">
                      <UnpackNote item={m} onRetry={() => run(async () => {
                        await api.post(`/dump/items/${m.comic.id}/unpack`);
                        edited();
                      })} />
                    </span>
                  )}
                  {!!m.damaged_pages?.length && (
                    <span className="small dump-member-warn">
                      <DamagedPagesNote pages={m.damaged_pages} />
                    </span>
                  )}
                  {!m.unpack && m.unreadable && (
                    <span className="small dump-member-warn">
                      <UnreadableBadge reason={m.unreadable.reason} />
                    </span>
                  )}
                  {!m.unpack && !m.unreadable && (m.comic.error || (m.message && !m.library_match)) && (
                    <span className="warn-text small dump-member-warn">
                      <TriangleAlert size={13} />
                      <span>{m.comic.error ?? serverText(m.message ?? "")}</span>
                    </span>
                  )}
                </div>
                <div className="dump-member-number">
                  {m.magazine?.special
                    ? <EditableField label={t("Topic")} value={m.title} onSave={(v) => patch(m, { title: v }, true)} />
                    : <EditableField label={m.magazine ? t("Issue number") : t("Number / volume")} value={m.number} onSave={(v) => patch(m, { number: v })} hint={rangeHint(m)} />}
                </div>
                <div className="dump-member-actions">
                  <Link className="icon-btn" to={`/read/${m.comic.id}`} title={t("Preview")} aria-label={t("Preview")}>
                    <BookOpen size={16} />
                  </Link>
                  <button className="icon-btn btn-danger-ghost" title={t("Move to trash")} aria-label={t("Move to trash")} onClick={() => setTrashing(m)}>
                    <Trash2 size={16} />
                  </button>
                </div>
              </li>
            ))}
          </ul>
          {embeddable.length > 0 && (
            <label
              className="check small"
              title={
                embeddable.every(isCbz)
                  ? undefined
                  : t("RAR cannot be written, so CBR/CB7 files are converted to CBZ (images unchanged, the original goes to the trash).")
              }
            >
              <input
                type="checkbox"
                checked={embeddable.every(embedOf)}
                onChange={(e) =>
                  setEmbedOverride({ ...embedOverride, ...Object.fromEntries(embeddable.map((m) => [m.id, e.target.checked])) })
                }
              />
              {embeddable.every(isCbz) ? t("Write metadata into the file (ComicInfo.xml)") : t("Convert to CBZ and write metadata into the file")}
            </label>
          )}
          <div className="row gap-s wrap">
            <button
              className="btn btn-small btn-primary"
              disabled={!selectable.length}
              onClick={() => apply((chosen.length ? chosen : selectable).map((m) => m.id))}
            >
              <Check size={14} />{" "}
              {chosen.length ? t("Accept selected ({n})", { n: chosen.length }) : t("Accept ({n})", { n: selectable.length })}
            </button>
            <button className="btn btn-small" title={t("Show every file as its own card, edited on its own")} onClick={() => toggleSplit(key)}>
              <Ungroup size={14} /> {t("Split")}
            </button>
            <button
              className="btn btn-small btn-danger-ghost"
              title={tickedHere.length ? t("Move the ticked files of this frame to the trash") : t("Move every file of this frame to the trash")}
              onClick={() =>
                setTrashingMany(
                  tickedHere.length
                    ? { members: tickedHere, frame: null, label: null }
                    : { members, frame: key, label: series.value ?? first.series ?? first.comic.file_name },
                )
              }
            >
              <Trash2 size={14} />{" "}
              {tickedHere.length ? t("Trash selected ({n})", { n: tickedHere.length }) : t("Trash all ({n})", { n: members.length })}
            </button>
            {aiCap.show && (
              <button
                className="btn btn-small"
                disabled={aiCap.disabled || frameAiFor(key)?.status === "pending"}
                title={aiCap.hint || t("One AI call for all files of this frame: series, publisher, numbers, years and formats. The answer is put into the proposals at once, with an Undo; what you typed yourself stays. No file moves until you accept it.")}
                onClick={() => askFrameAi(members)}
              >
                <Sparkles size={14} /> {t("AI for the whole frame")}
              </button>
            )}
          </div>
        </div>
      </div>
    );
  };

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Dump</h1>
          <div className="muted">
            {t("New files wait here for your approval. Adjust the proposal and accept it — only then is the file moved into the library.")}
          </div>
        </div>
        <button className="btn" onClick={rescan}>
          <RefreshCw size={16} /> {t("Look for new files")}
        </button>
      </div>

      <div
        className={cx("dropzone", dragging && "dragging")}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
      >
        <Upload size={28} />
        <div>
          <div className="strong">{t("Drop files here or")}</div>
          <div className="row gap-s wrap center-v">
            <button className="btn btn-primary" onClick={() => fileInput.current?.click()}>
              {t("Choose files")}
            </button>
          </div>
          <div className="row gap-s wrap center-v upload-kind">
            <span className="small strong">{t("Upload as:")}</span>
            <div className="segmented small" role="radiogroup" aria-label={t("Upload as:")}>
              {UPLOAD_KINDS.map(([k, label]) => (
                <button key={k} role="radio" aria-checked={kind === k} className={cx(kind === k && "active")} onClick={() => setKind(k)}>
                  {t(label)}
                </button>
              ))}
            </div>
          </div>
          <div className="muted small">
            {kind === "auto"
              ? t("Auto: the app decides from the file type and name (an EPUB or MOBI is a book, a CBZ a comic; manga is recognised from its metadata).")
              : t("Every file goes in as this kind; one that cannot be it (a MOBI as a comic, a CBZ as a book) goes where it fits and is marked below.")}
          </div>
          <div className="muted small">CBZ, CBR, CB7, CBT, PDF, ZIP, RAR, 7Z · EPUB, KEPUB, MOBI, AZW3, PRC, FB2, DJVU, DOCX, ODT, RTF, TXT, HTML — {data?.path}</div>
        </div>
        <input
          ref={fileInput}
          type="file"
          multiple
          hidden
          accept=".cbz,.cbr,.cb7,.cbt,.pdf,.epub,.zip,.rar,.7z,.tar,.kepub,.mobi,.azw,.azw3,.prc,.pdb,.fb2,.djvu,.djv,.txt,.rtf,.docx,.odt,.html,.htm"
          onChange={(e) => {
            startUploads([...(e.target.files ?? [])]);
            e.target.value = "";
          }}
        />
      </div>

      {uploads.length > 0 && (
        <div className="uploads">
          {uploads.map((u, i) => (
            <div key={i} className="upload-row">
              <span className="grow upload-name">
                <span className="ellipsis">{u.name}</span>
                {u.note && <span className="muted small upload-note">{u.note}</span>}
              </span>
              {u.error ? (
                <span className="warn-text small">{u.error}</span>
              ) : u.done ? (
                <CircleCheck size={16} className="ok-text" />
              ) : (
                <div className="meter small-meter">
                  <div style={{ width: `${u.progress * 100}%` }} />
                </div>
              )}
            </div>
          ))}
          <button className="btn btn-ghost btn-small" onClick={() => setUploads([])}>
            {t("Clear list")}
          </button>
        </div>
      )}

      <DumpAudiobooks />
      <DumpVideos />
      <DumpPodcasts />
      <DumpStrays />

      {data?.regrouping && (
        <div className="alert alert-info notice-bar small" role="status">
          {t("Server busy - the Dump list is being regrouped. New proposals join their groups in a moment.")}
        </div>
      )}
      {(!!search || !!data?.total) && (
        <DumpSearch params={params} setParam={setParam} draft={draft} setDraft={setDraft} data={data} onClear={clearSearch} />
      )}
      {isLoading ? (
        <div className="page-loading" />
      ) : listError && !data ? (
        <LoadError error={listError} onRetry={refetchList} busy={listFetching} />
      ) : items.length === 0 && search ? (
        <Empty>
          {t("Nothing in the Dump matches this search.")}{" "}
          <button type="button" className="btn btn-small" onClick={clearSearch}>
            {t("Clear search")}
          </button>
        </Empty>
      ) : items.length === 0 ? (
        <Empty>{t("Dump is empty. Put files into the Dump folder or upload them above.")}</Empty>
      ) : (
        <>
          {/* 0.77: on a phone the bar is one compact row (short labels, icon-only trash) and folds away to
              a small handle; the full labels stay on wider screens */}
          <div className={cx("toolbar sticky dump-select-bar", barFolded && "folded")}>
            {!barFolded && (
              <>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={allSelected}
                    onChange={() => setSelected(allSelected ? new Set() : new Set(ready.map((i) => i.id)))}
                  />
                  <span className="bar-long">
                    {t("Select all on this page: {groups} groups · {n} files", {
                      groups: entries.filter((e) => ("item" in e ? isReady(e.item) : e.members.some(isReady))).length,
                      n: ready.length,
                    })}
                  </span>
                  <span className="bar-short">{t("All ({n})", { n: ready.length })}</span>
                </label>
                <div className="grow" />
                <button
                  className="btn btn-danger-ghost"
                  disabled={!selected.size}
                  onClick={() => setTrashingMany({ members: items.filter((i) => selected.has(i.id)), frame: null, label: null })}
                  aria-label={t("Trash selected ({n})", { n: selected.size })}
                  title={t("Trash selected ({n})", { n: selected.size })}
                >
                  <Trash2 size={16} /> <span className="bar-long">{t("Trash selected ({n})", { n: selected.size })}</span>
                </button>
                <button className="btn btn-primary" disabled={!selected.size} onClick={() => apply([...selected])}>
                  <Check size={16} /> <span className="bar-long">{t("Accept selected ({n})", { n: selected.size })}</span>
                  <span className="bar-short">{t("Accept ({n})", { n: selected.size })}</span>
                </button>
              </>
            )}
            {barFolded && <span className="small grow">{t("{n} selected", { n: selected.size })}</span>}
            <button
              type="button"
              className="icon-btn bar-fold"
              aria-expanded={!barFolded}
              aria-label={barFolded ? t("Show the selection bar") : t("Fold the selection bar")}
              title={barFolded ? t("Show the selection bar") : t("Fold the selection bar")}
              onClick={() => setBarFolded(!barFolded)}
            >
              {barFolded ? <ChevronDown size={16} /> : <ChevronUp size={16} />}
            </button>
          </div>

          <DumpPager page={data?.page ?? page} pages={data?.pages ?? 1} total={data?.total ?? items.length} frames={data?.frames ?? entries.length} onPage={goToPage} />
          <div className="dump-list">
            {entries.map((e) =>
              "item" in e ? (
                renderItem(e.item, false)
              ) : splitGroups.has(e.group) ? (
                <div key={`split:${e.group}`} className="dump-split">
                  <div className="dump-split-bar">
                    <span className="small muted grow">
                      {t("{series} · {n} files, each edited on its own", { series: e.members[0].series ?? e.members[0].comic.file_name, n: e.members.length })}
                    </span>
                    <button className="btn btn-small" onClick={() => toggleSplit(e.group)}>
                      <Group size={14} /> {t("Group again")}
                    </button>
                  </div>
                  {e.members.map((m) => renderItem(m, true))}
                </div>
              ) : (
                renderGroup(e.group, e.members)
              ),
            )}
          </div>
          <DumpPager page={data?.page ?? page} pages={data?.pages ?? 1} total={data?.total ?? items.length} frames={data?.frames ?? entries.length} onPage={goToPage} />
        </>
      )}

      {!!aiSplits?.length && (
        <div className="notice small" role="status">
          {aiSplits.slice(0, 3).map((sp) => (
            <div key={sp.id} className="row gap-s wrap">
              <span>{t("“{series}” was split into {n} series by the AI", { series: sp.series ?? "—", n: sp.runs })}</span>
              <button className="btn btn-small" onClick={() => undoSplit(sp.id)} disabled={undoingSplit != null}>
                <Undo2 size={14} /> {t("Undo split")}
              </button>
            </div>
          ))}
        </div>
      )}

      {pending.length > 0 && (
        <div className="undo-bar" role="status" aria-live="polite">
          {pending.map((p) => {
            return (
              <div key={p.key} className="undo-row">
                <UndoCountdown kind={p.kind} n={p.kind === "trash" ? p.hide.length : p.ids.length} until={p.until} />
                <button className="btn btn-small" onClick={() => undo(p)}>
                  <Undo2 size={14} /> {t("Undo")}
                </button>
                <button className="btn btn-small btn-ghost" onClick={() => send(p)} title={t("Send it now")}>
                  {t("Now")}
                </button>
              </div>
            );
          })}
        </div>
      )}

      {zoomed && (
        <CoverZoom
          sides={[
            {
              // the cover's version (?v=...) in the address: a new file or a new server never reuses an old, failed answer
              src: zoomed.comic.cover_url.replace("/cover?", "/cover/full?"),
              fallback: zoomed.comic.cover_url,
              label: zoomed.comic.file_name,
            },
          ]}
          onClose={() => setZoomed(null)}
          actions={
            <Link to={`/read/${zoomed.comic.id}`} className="btn btn-small btn-primary">
              <BookOpen size={14} /> {t("Start reading")}
            </Link>
          }
        />
      )}
      {matching && <CvMatchDialog comic={matching} onClose={() => setMatching(null)} onSaved={refresh} />}
      {aiFor && (
        <AiSuggestDialog
          comic={aiFor.comic}
          provider={aiFor.provider}
          dumpItem={aiFor.item}
          dumpLibraries={data?.libraries}
          onClose={() => setAiFor(null)}
          onApplied={refresh}
        />
      )}
      {uncheckedConfirm && (
        <Confirm
          title={t("Not checked by the AI")}
          text={
            t(
              "The AI has not checked yet whether {n} of these frames are one series run (TPBs or volumes of different years, unnumbered books or mixed titles). Accept anyway?",
              { n: uncheckedConfirm.frames },
            ) +
            (uncheckedConfirm.owner
              ? " " + t("Some of them have years only the AI gave: without a Start year their issues may land in different runs.")
              : "")
          }
          confirmLabel="Accept anyway"
          onConfirm={() => apply(uncheckedConfirm.ids, uncheckedConfirm.allow, true, uncheckedConfirm.versions ?? [])}
          onClose={() => setUncheckedConfirm(null)}
        />
      )}
      {bookConfirm && (
        <Confirm
          title={t("This is a book")}
          text={bookConfirm.message}
          confirmLabel="Move it anyway"
          onConfirm={bookConfirm.retry}
          onClose={() => setBookConfirm(null)}
        />
      )}
      {replacing && (
        <Confirm
          title={t("Replace the file in the library?")}
          text={t(
            "{old} is replaced by {new}. Reading progress and metadata stay; the old file goes to the trash.",
            { old: replacing.target.file_name, new: replacing.item.comic.file_name },
          )}
          confirmLabel="Replace"
          onConfirm={() => replaceExisting(replacing.item, replacing.target.id)}
          onClose={() => setReplacing(null)}
        />
      )}
      {trashingMany && (
        <Confirm
          title={t("Move {n} files to the trash?", { n: trashingMany.members.length })}
          text={
            <>
              {trashingMany.label
                ? t("Every file of “{series}” in this frame ({n}) goes to the trash. You can undo it for a few seconds, and restore the files from the trash later.", { series: trashingMany.label, n: trashingMany.members.length })
                : t("The {n} selected files go to the trash. You can undo it for a few seconds, and restore the files from the trash later.", { n: trashingMany.members.length })}
              <br />
              <TrashNote />
            </>
          }
          confirmLabel="Move"
          danger
          onConfirm={() => {
            trashMany(trashingMany.members, trashingMany.frame);
            setSelected((s) => new Set([...s].filter((id) => !trashingMany.members.some((m) => m.id === id))));
          }}
          onClose={() => setTrashingMany(null)}
        />
      )}
      {trashing && (
        <Confirm
          title={t("Move to trash?")}
          text={
            <>
              <b>{trashing.comic.file_name}</b>
              <br />
              <TrashNote />
            </>
          }
          confirmLabel="Move"
          danger
          onConfirm={() => trash(trashing)}
          onClose={() => setTrashing(null)}
        />
      )}
    </div>
  );
}

/** 0.55: "Book type" of a Dump file or frame going to Books: the user's list (Admin -> Libraries -> Book types)
 * and "none"; the frame AI's proposal carries the "AI" hint until the user picks. An empty list: a link to it.
 * admins can add a type right here ("+ New type…", also on the empty list); it is picked at once. */
function BookTypeField({ value, ai, mixed, onPick }: { value: string | null; ai: boolean; mixed?: boolean; onPick: (v: string) => void }) {
  const { data } = useBookTypes();
  const adder = useBookTypeAdd(onPick);
  const types = (data?.types ?? []).map((x) => x.name);
  if (data && !types.length) {
    return (
      <div className="field">
        <span>{t("Book type")}</span>
        <span className="muted small">
          {t("No book types yet:")} <Link to="/admin/libraries#book-types">{t("Admin → Libraries → Book types")}</Link>
          {adder.admin && !adder.form && (
            <>
              {" · "}
              <button type="button" className="btn btn-small" onClick={adder.open}>
                {t("+ New type…")}
              </button>
            </>
          )}
        </span>
        {adder.form}
      </div>
    );
  }
  // 0.77: one grid cell: the "+ New type…" form opens under the select (the cell spans two columns meanwhile),
  // never in the next cell without a label
  return (
    <div className={cx("field book-type-field", !!adder.form && "wide")}>
      <label className="field">
        <span>
          {t("Book type")}
          {ai && (
            <span className="ai-hint" title={t("Book type proposed by the AI; change it if it is wrong")}>
              {t("AI")}
            </span>
          )}
        </span>
        <select value={mixed ? "__mixed__" : (value ?? "")} onChange={(e) => adder.handled(e.target.value) || onPick(e.target.value)} disabled={!data}>
          {mixed && (
            <option value={"__mixed__"} disabled>
              — {t("Different values")} —
            </option>
          )}
          <option value="">{t("none")}</option>
          {bookTypeChoices(types, value).map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
          {adder.option}
        </select>
      </label>
      {adder.form}
    </div>
  );
}

/** 0.43: the publisher was filled in by the AI in the background (job dump_publishers) and the user has not
 * edited it since; the marker comes from the server in the item's ``edited`` list. */
function aiPublisher(item: DumpItem): boolean {
  return item.edited.includes("publisher_ai") && !item.edited.includes("publisher");
}

function AiHint({ sources }: { sources?: DumpItem["publisher_sources"] }) {
  return (
    <>
      <span className="ai-hint" title={t("Publisher suggested by the AI; change it if it is wrong")}>
        {t("AI")}
      </span>
      {sources && <WebSources sources={sources} fields={["publisher"]} />}
    </>
  );
}

/** 0.66: the start year an applied AI split gave the run ("run_own"; the user's own year drops it) */
function fromAiSplit(m: DumpItem): boolean {
  return m.run_year != null && m.edited.includes("run_own");
}

/** The seconds left on the undo bar. Its own component: the tick re-renders this line only, not the whole Dump page
 *  (it re-rendered four times a second during every undo window). */
function UndoCountdown({ kind, n, until }: { kind: PendingAccept["kind"]; n: number; until: number }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 250);
    return () => window.clearInterval(id);
  }, []);
  const left = Math.max(0, Math.ceil((until - now) / 1000));
  return (
    <span className="grow">
      {kind === "trash"
        ? t("Moving {n} file(s) to the trash in {s} s…", { n, s: left })
        : t("Accepting {n} file(s) in {s} s…", { n, s: left })}
    </span>
  );
}

function AiSplitHint() {
  return (
    <span className="ai-hint" title={t("The start year of the run the AI split found; change it if it is wrong")}>
      {t("from the AI split")}
    </span>
  );
}

/** The field holds the first number; next to its label the whole range of a file with more than one ("1–10"). */
const rangeHint = (m: DumpItem) => m.number_last && <span className="muted">{numberText(m)}</span>;

function EditableField({
  label,
  value,
  onSave,
  placeholder,
  wide,
  inputMode,
  suggest,
  hint,
  onPickRow,
}: {
  label: string;
  /** shown after the label (0.43: the "AI" hint of a publisher the AI filled in) */
  hint?: ReactNode;
  value: string | null;
  /** false (or a promise of false) when the save failed: the field goes back to the server's value */
  onSave: (v: string) => void | boolean | Promise<void | boolean>;
  placeholder?: string;
  wide?: boolean;
  inputMode?: "numeric";
  /** a list to pick from (publishers, the series of the target library): a click shows it, typing filters it */
  suggest?: { field: "publisher" | "series" | "author" | "cycle" | "universe"; libraryId?: number | null; kind?: "book" };
  /** a list row with a key of its own was picked (a series: its id, the run among series of one name) */
  onPickRow?: (value: string, key: string) => void | boolean | Promise<void | boolean>;
}) {
  const [draft, setDraft] = useState(value ?? "");
  const [prev, setPrev] = useState(value);
  const saved = useRef<string | null>(null); // a pick saves at once; the blur after it must not save again
  if (value !== prev) {
    setPrev(value);
    setDraft(value ?? "");
    saved.current = null;
  }
  const latest = useRef(value);
  latest.current = value;
  const save = async (v: string) => {
    if (v === (value ?? "") || v === saved.current) return;
    saved.current = v;
    // a failed save must not leave the typed text looking saved (the server kept the old value, a later
    // blur would send nothing and Accept would file the old one)
    if ((await onSave(v)) === false && saved.current === v) {
      saved.current = null;
      setDraft(latest.current ?? "");
    }
  };
  const options = useSuggestions(suggest?.field ?? "publisher", suggest?.libraryId, !!suggest, suggest?.kind);
  const commit = () => save(draft);
  const enter = (e: { key: string; target: EventTarget }) => e.key === "Enter" && (e.target as HTMLElement).blur();
  if (suggest) {
    return (
      // a div, not a label: a click on the list must not be sent to the input again
      <div className={cx("field", wide && "wide")}>
        <span>
          {label}
          {hint}
        </span>
        <ComboInput value={draft} options={options} placeholder={placeholder} onChange={setDraft}
                    onPick={(v, key) => {
                      if (key && onPickRow) {
                        saved.current = v;
                        return void onPickRow(v, key);
                      }
                      return void save(v);
                    }}
                    onBlur={commit} onKeyDown={enter} aria-label={label} />
      </div>
    );
  }
  return (
    <label className={cx("field", wide && "wide")}>
      <span>
        {label}
        {hint}
      </span>
      {inputMode ? (
        <input
          value={draft}
          placeholder={placeholder}
          inputMode={inputMode}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={commit}
          onKeyDown={enter}
        />
      ) : (
        // a long title wraps onto more lines (a phone) instead of being cut at the field's edge
        <WrapInput value={draft} placeholder={placeholder} onChange={(e) => setDraft(e.target.value)} onBlur={commit} onKeyDown={enter} />
      )}
    </label>
  );
}

/**
 * 0.64 (issues 01-81 without a year next to a 2019 run's #1 are two different runs): an issue of this
 * name and number is in a library run the file may not belong to. A note, no Replace: the user decides (the frame's
 * "Start year", or keep both).
 */
function OtherRunNote({ item, compact = false }: { item: DumpItem; compact?: boolean }) {
  const others = item.other_run_issues ?? [];
  if (!others.length) return null;
  const first = others[0];
  const years = [...new Set(others.map((o) => o.run_year ?? o.year).filter((y): y is number => y != null))].sort((a, b) => a - b);
  const text = t("{series} #{number} exists in another run ({years}): a different run?", {
    series: first.series ?? item.series ?? "",
    number: item.number ?? "",
    years: years.length ? years.join(", ") : t("year unknown"),
  });
  return (
    <span className={cx(!compact && "replace-box other-run-box", "small")} style={compact ? undefined : { display: "block" }}>
      <span>
        {text}{" "}
        <Link to={`/comic/${first.id}`} className="break">
          {first.file_name}
        </Link>
      </span>
      <TwinCompare mine={item.comic} twin={first} covers={first.covers} />
    </span>
  );
}
