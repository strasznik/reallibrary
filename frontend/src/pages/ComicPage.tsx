import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BookOpen,
  ChevronLeft,
  ChevronRight,
  Circle,
  Copy,
  CircleCheck,
  Download,
  ExternalLink,
  EyeOff,
  FileCode2,
  Image,
  Inbox,
  Pencil,
  Sparkles,
  RefreshCw,
  RotateCcw,
  ScanText,
  Star,
  Trash2,
  Upload,
  WandSparkles,
} from "lucide-react";
import { useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { aliasNote, api, tooBigToUpload, uploadFile, type AuthStatus, type ComicDetail } from "../api";
import { useUser } from "../App";
import { Cover, LoadFailed } from "../components/Cards";
import { useAiProvider } from "../components/AiProviderChooser";
import AiSuggestDialog from "../components/AiSuggestDialog";
import BookFiles, { ATTACHMENT_ONLY, BOOK_ARCHIVE } from "../components/BookFiles";
import { qualityName } from "../bookVersions";
import { CoverPicker, CvMatchDialog, EditComicDialog } from "../components/ComicDialogs";
import { ReleasesPanel, SearchLinks } from "../components/ExternalSearch";
import { Confirm, TrashNote } from "../components/Modal";
import { CreatorFacts, FrontLine, TagGroups } from "../components/TagGroups";
import { AuthorLinks } from "../components/AuthorLinks";
import DescriptionPanel from "../components/DescriptionPanel";
import { BookDropDialog, BOOK_FORMAT_TYPES, PageDrop, PickFiles } from "../components/DropFiles";
import VariantCovers from "../components/VariantCovers";
import { OwnPanel } from "../components/OwnNotes";
import PageGallery from "../components/PageGallery";
import OfflineButton from "../components/OfflineButton";
import { BookAudiobookLinks } from "../components/Audiobooks";
import { BookVideoLinks } from "../components/Videos";
import HighlightsPanel from "../components/HighlightsPanel";
import SendToReader from "../components/SendToReader";
import { EpubCopyPanel } from "../components/EpubCopy";
import { ShelfPicker } from "../components/Shelves";
import { ListButtons } from "../components/Lists";
import { IsbnLookupRow } from "../components/IsbnLookup";
import { showsLookup } from "../isbnLookup";
import { useRun, useToast } from "../components/Toast";
import { t } from "../i18n";
import { coverBody, offerOnComic } from "../seriesCover";
import { editionShown } from "../bookLabels";
import * as offline from "../offline";
import { resumes } from "../placeKeeper";
import { singleTrashToast, type TrashResult } from "../trashToast";
import { backToDumpToast, canGoBackToDump, type BackToDumpResult } from "../backToDump";
import { regularChoices, regularToast } from "../seriesDrop";
import { isInPlace, MANAGED } from "../libraryMode";
import { fileUrl } from "../fileAddress";
import { bytes, comicTitle, dateTime, formatLabel, ISBN_SOURCES, LANGUAGE_SOURCES, languageLabel, pagesHint, pagesLabel, qualityParts, cx, progressFraction, readState, seriesLabel, VOLUME_FORMATS } from "../util";
import WebSources from "../components/WebSources";
import { useCapability } from "../components/useCapability";
import { SeriesMeta } from "../components/SeriesRef";

const META_STATUS: Record<string, string> = {
  pending: "waiting for ComicVine",
  matched: "matched on ComicVine",
  volume: "series matched on ComicVine",
  unmatched: "not found on ComicVine",
  error: "ComicVine error",
  skipped: "skipped",
  ai: "filled in by AI",
  ai_unsure: "the AI was not sure",
  ai_wait: "waiting for the AI (file name read)",
};

const COLLECTED_STATUS: Record<string, string> = {
  pending: "Waiting for detection (OCR)…",
  failed: "Could not determine which issues this edition collects.",
  found: "",
  manual: "",
};

const SOURCE_LABEL: Record<string, string> = {
  ocr: "OCR of the indicia page",
  pages: "names of the pages",
  pdf_text: "PDF text",
  comicvine: "ComicVine description",
  manual: "entered manually",
};

const WRITABLE = [".cbz", ".zip", ".cbr", ".rar", ".cb7", ".7z", ".cbt", ".tar"];
const BOOK_TYPES = ".epub,.kepub,.pdf,.mobi,.azw,.azw3,.prc,.pdb,.fb2,.zip,.djvu,.djv,.txt,.rtf,.docx,.odt,.html,.htm";

/** Search phrase for the next part: "Saga Vol. 2" / "Batman #13". */
function nextQuery(c: ComicDetail, override: string | null): string {
  const newest = c.number_last ?? c.number;
  const n = override ?? (newest && /^\d+$/.test(newest) ? String(Number(newest) + 1) : null);
  if (!n) return c.series_name;
  const collected = VOLUME_FORMATS.includes(c.format) || c.number_kind === "vol";
  return `${c.series_name} ${collected ? `Vol. ${n}` : `#${n}`}`;
}

export default function ComicPage() {
  const { id } = useParams();
  const user = useUser();
  const cvCap = useCapability("comicvine");
  const aiCap = useCapability("ai");
  const qc = useQueryClient();
  const toast = useToast();
  const copyIsbn = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast(t("Copied"), "success");
    } catch {
      toast(t("Copy it by hand — the browser blocked the clipboard."), "error"); // plain HTTP: no clipboard API
    }
  };
  const { data: auth } = useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status"), staleTime: 60_000 });
  const run = useRun();
  const navigate = useNavigate();
  const [dialog, setDialog] = useState<null | "edit" | "cover" | "match" | "trash" | "ai" | "convert" | "dump">(null);
  const [regularMenu, setRegularMenu] = useState(false); // 0.48: "Special: yes" -> "Regular as: Issue / TPB / Omnibus"
  const pickAi = useAiProvider();
  const [aiProvider, setAiProvider] = useState<string | null>(null);
  const openAi = async () => {
    const id = await pickAi();
    if (!id) return;
    setAiProvider(id);
    setDialog("ai");
  };
  const [newest, setNewest] = useState<string | null>(null);
  const [replacing, setReplacing] = useState<number | null>(null);
  const [withFiles, setWithFiles] = useState(true);
  const replaceInput = useRef<HTMLInputElement>(null);
  /** 0.29: files dropped onto a book, waiting for the "Attachment / Another format" choice */
  const [dropped, setDropped] = useState<File[] | null>(null);
  const { data: c, isLoading, error } = useQuery({
    queryKey: ["comic", id],
    queryFn: () => offline.comicDetail(Number(id)),
  });
  // the page stays mounted when the address names another comic (Back, a link): a dialog opened for the
  // previous comic must close, or its form (typed for that comic) would be saved onto this one
  const [shownId, setShownId] = useState(id);
  if (shownId !== id) {
    setShownId(id);
    setDialog(null);
    setDropped(null);
    setRegularMenu(false);
  }

  if (!c && !isLoading && error) return <LoadFailed error={error} />; // e.g. 404: trashed on another device
  if (isLoading || !c) return <div className="page-loading" />;

  const refresh = () => qc.invalidateQueries();
  // a book in several files: its page shows the newest place, whichever file it was made in
  const place = c.book_files?.place;
  const shown: ComicDetail = place
    ? { ...c, progress: place.progress, page_count: place.page_count, pages_kind: place.pages_kind, est_pages: place.est_pages }
    : c;
  const state = readState(shown);
  // the server takes back the progress of every file of the book; so does this device
  const forgetPlaces = () => [c.id, ...(c.book_files?.role === "book" ? c.book_files.files.map((f) => f.id) : [])].forEach(offline.forgetPlace);
  const markRead = async (completed: boolean) => {
    if (!(await run(() => api.post(`/comics/${c.id}/read`, { completed })))) return;
    if (!completed) forgetPlaces();
    refresh();
  };
  // "unread" removes the progress row: the next read starts on page 1 (only for this user)
  const resetProgress = async () => {
    if (!(await run(() => api.post(`/comics/${c.id}/read`, { completed: false }), t("Reading progress reset")))) return;
    forgetPlaces();
    refresh();
  };
  const job = async (path: string, msg: string) => {
    if (await run(() => api.post(path))) toast(msg);
  };
  const replace = async (file: File) => {
    const tooBig = tooBigToUpload(file, auth?.max_upload_gb);
    if (tooBig) {
      toast(t("Larger than the upload limit ({size}, Admin → Files and disks)", { size: tooBig }), "error");
      return;
    }
    setReplacing(0);
    const ok = await run(
      () => uploadFile(`/api/comics/${c.id}/replace?name=${encodeURIComponent(file.name)}&mtime=${file.lastModified / 1000}`, file, setReplacing),
      t("File replaced — progress and metadata kept, the old file is in the trash"),
    );
    if (ok) refresh();
    setReplacing(null);
  };
  // called from Confirm, which reports a failure and keeps the dialog open
  const trash = async () => {
    const res = await api.post<TrashResult>(`/comics/${c.id}/trash?with_files=${otherFiles && withFiles}`);
    const shown = singleTrashToast(res, t); // 0.45: 202 {queued, job_id}: it waits for a job moving files
    toast(shown.text, shown.kind);
    // 0.46: the last comic of its series: the series is gone, so its library (never a page that answers 404)
    navigate(c.series_id && !res.series_gone ? `/series/${c.series_id}` : res.series_gone ? (c.is_dump ? "/dump" : `/library/${c.library_id}`) : "/");
    // then refresh, without refetching the comic that left (it answers 404 now)
    setTimeout(() => {
      qc.removeQueries({ queryKey: ["comic", id] });
      qc.invalidateQueries();
    }, 0);
  };
  // "Back to the Dump": the job moves the item (a book with all its files) into the Dump; the Dump page shows it
  // being analysed, then with a new proposal to accept
  const backToDump = async () => {
    const res = await api.post<BackToDumpResult>("/comics/back-to-dump", { comic_ids: [c.id] });
    const shown = backToDumpToast(res, t);
    toast(shown.text, shown.kind);
    navigate("/dump");
    setTimeout(() => {
      qc.removeQueries({ queryKey: ["comic", id] });
      qc.invalidateQueries();
    }, 0);
  };
  const setAsSeriesCover = async () => {
    if (!c.series_cover) return;
    const body = coverBody(c.id);
    if (await run(() => api.put(`/series/${c.series_cover!.series_id}/cover`, body), t("Series cover set"))) refresh();
  };
  const restoreName = async () => {
    if (await run(() => api.post(`/comics/${c.id}/restore-name`), t("File name restored"))) refresh();
  };

  // a book in several files opens the one read last, else this user's version or the default (book_files.read_id)
  const readId = c.book_files?.role === "book" && c.book_files.read_id ? c.book_files.read_id : c.id;
  const opened = place?.id === readId ? shown : c; // whose place the button names
  const readVersion = readId !== c.id && opened === c ? c.book_files?.files.find((f) => f.id === readId) : undefined;
  // a finished item read on since opens there too, not at its beginning
  const openedState = readState(opened);
  const at = { n: (opened.progress?.page ?? 0) + 1, total: opened.page_count };
  const again = openedState === "read" && resumes(opened.progress, opened.progress!.percentage ?? at.n / Math.max(1, at.total));
  const readLabel = readVersion
    ? t("Read: {version}", { version: qualityName(readVersion.quality?.label, t) })
    : openedState === "reading" || again
      ? opened.pages_kind === "chapters" // an EPUB's position is a chapter, not a page
        ? t("Continue (ch. {n}/{total})", at)
        : t("Continue (p. {n}/{total})", at)
      : openedState === "read"
        ? t("Read again")
        : t("Start reading");
  const collectedFormat = c.format === "tpb" || c.format === "omnibus" || c.format === "story_arc";
  // an e-book; an artbook's format is "book" too since 0.28, but it has pages like a comic
  const isBook = c.library_kind === "book" || (c.format === "book" && c.library_kind !== "artbook");
  // 0.77: no ComicVine bits for magazines (NO_COMICVINE_KINDS on the server), books and artbooks
  const noComicVine = isBook || c.library_kind === "magazine" || c.library_kind === "artbook" || c.format === "artbook";
  const isAttachment = c.format === "attachment";
  // the book's other formats and attachments, when this file is the book (they can go to the trash with it)
  const otherFiles = c.book_files?.role === "book" ? c.book_files.files.length - 1 : 0;
  // an EPUB's "pages" are its chapters; other e-books have none the app can count
  // 0.29: files dropped onto a book become its attachments or other formats (Books library, admins)
  const mainBook = c.book_files ? c.book_files.files.find((f) => f.role === "book") : undefined;
  // in-place library: nothing is added, moved, renamed or rewritten; "remove" only hides the item (libraryMode.ts)
  const caps = c.capabilities ?? MANAGED;
  const hides = isInPlace(caps);
  const bookDrop = user.is_admin && !c.is_dump && caps.can_add_files && !!c.book_files && !!mainBook && c.book_files.role !== "attachment";
  // 1.4: "Make an EPUB copy" of the book's PDF (this file, else the book's PDF format): admins, managed Books library
  const bookPdf = c.file_ext === ".pdf" && !isAttachment ? c.id : c.book_files?.files.find((f) => f.file_ext === ".pdf" && f.role !== "attachment")?.id;
  const epubCopy = user.is_admin && !c.is_dump && caps.can_add_files && c.library_kind === "book" && !!bookPdf;
  // real pages; an e-book: "~312 pages" estimated from its text, else an EPUB's chapters, else nothing
  const pagesText = isAttachment ? "" : pagesLabel(c);
  // 0.35: the main writer/author opens the author page; the rest of the line is plain text
  const mainAuthors = (c.creators.writer ?? c.creators.author ?? []).slice(0, 2);
  const metaRest = [c.publisher, c.year && (c.month ? `${String(c.month).padStart(2, "0")}/${c.year}` : c.year)]
    .filter(Boolean)
    .join(" · ");

  return (
    <div className="page">
      <div className="crumbs">
        <Link to={c.is_dump ? "/dump" : `/library/${c.library_id}`}>{c.library_name}</Link>
        {c.series_id && (
          <>
            {" / "}
            <Link to={`/series/${c.series_id}`}>{seriesLabel(c)}</Link>
            {c.series_brief && <SeriesMeta s={c.series_brief} marks={false} />}
            {c.edition_line && (
              <span className="muted small" title={t("The edition line this file belongs to; its series is the run it reprints")}>
                {" · "}
                {t("line: {name}", { name: c.edition_line })}
              </span>
            )}
          </>
        )}
      </div>
      <div className="detail-head">
        <div className="detail-cover-wrap">
          <Link to={`/read/${readId}`} className="detail-cover-link" title={readLabel} aria-label={readLabel}>
            <Cover src={c.cover_url} alt={c.series_name} className="detail-cover" />
          </Link>
          {user.is_admin && (
            <button className="btn btn-small btn-block" onClick={() => setDialog("cover")}>
              <Image size={14} /> {t("Change cover")}
            </button>
          )}
          {/* 0.76: this item's current cover becomes its series' cover (admins; an item of a series) */}
          {offerOnComic(c.series_cover) && (
            <button className="btn btn-small btn-block" onClick={setAsSeriesCover} data-testid="set-series-cover">
              <Image size={14} /> {t("Set as series cover")}
            </button>
          )}
          {c.series_cover?.chosen && <div className="muted small series-cover-note">{t("This is the series cover")}</div>}
        </div>
        <div className="detail-info">
          <div className="row gap-s wrap">
            <span className={`fmt fmt-${c.format}`}>{formatLabel(c.format, c.library_kind)}</span>
            {c.fan_made && (
              <span className="fmt" title={t("Single issues somebody bound into one file, not a published book")}>
                {t("Fan-made")}
              </span>
            )}
            {c.language && (
              <span className="fmt fmt-lang" title={languageLabel(c.language)}>
                {c.language.toUpperCase()}
              </span>
            )}
            {c.reading_direction === "rtl" && <span className="fmt">{t("Right to left")}</span>}
            {state === "read" && <span className="fmt fmt-read">{t("Read")}</span>}
          </div>
          <h1>{comicTitle(c)}</h1>
          {c.title && c.title !== comicTitle(c) && <div className="subtitle">{c.title}</div>}
          <div className="muted">
            <AuthorLinks names={mainAuthors} />
            {mainAuthors.length > 0 && metaRest ? " · " : ""}
            {metaRest}
            {pagesText && (mainAuthors.length > 0 || metaRest) ? " · " : ""}
            {pagesText && <span title={pagesHint(c)}>{pagesText}</span>}
          </div>
          {c.error && <div className="alert alert-error">{t("Problem with the file")}: {c.error}</div>}

          {isAttachment ? (
            <div className="row gap wrap">
              <a className="btn btn-primary" href={fileUrl(c)} download>
                <Download size={16} /> {t("Download {type}", { type: c.file_ext.replace(/^\./, "").toUpperCase() })}
              </a>
            </div>
          ) : (
          <div className="row gap wrap">
            <Link to={`/read/${readId}`} className="btn btn-primary">
              <BookOpen size={16} /> {readLabel}
            </Link>
            {state === "read" ? (
              <button className="btn" onClick={() => markRead(false)}>
                <Circle size={16} /> {t("Mark as unread")}
              </button>
            ) : (
              <button className="btn" onClick={() => markRead(true)}>
                <CircleCheck size={16} /> {t("Mark as read")}
              </button>
            )}
            {state === "reading" && (
              <button className="btn" onClick={resetProgress} title={t("Forget where you stopped; the next read starts on page 1")}>
                <RotateCcw size={16} /> {t("Start over")}
              </button>
            )}
            {!c.is_dump && !isAttachment && <ListButtons kind="comic" id={c.id} />}
          </div>
          )}
          {isBook && !isAttachment && !c.is_dump && <ShelfPicker comicId={c.id} />}
          {c.book_files && !c.is_dump && <BookFiles comicId={c.id} fileExt={c.file_ext} info={c.book_files} isAdmin={user.is_admin} canAddFiles={caps.can_add_files} />}
          {epubCopy && bookPdf && <EpubCopyPanel pdfId={bookPdf} />}
          {isBook && !isAttachment && !c.is_dump && c.library_kind === "book" && <SendToReader comicId={c.id} />}
          {isBook && !isAttachment && !c.is_dump && c.library_kind === "book" && (c.book_files?.role ?? "book") === "book" && (
            <BookAudiobookLinks comicId={c.id} isAdmin={user.is_admin} />
          )}
          {isBook && !isAttachment && !c.is_dump && c.library_kind === "book" && (c.book_files?.role ?? "book") === "book" && (
            <BookVideoLinks comicId={c.id} isAdmin={user.is_admin} />
          )}
          {bookDrop && (
            <div className="row gap-s wrap mb">
              <PickFiles label={t("Add a format or an attachment")} accept={[...BOOK_FORMAT_TYPES, ...ATTACHMENT_ONLY].join(",")} onFiles={setDropped} />
            </div>
          )}
          {state !== "unread" && <ReadingProgress fraction={progressFraction(shown)} page={shown.progress!.page} total={shown.page_count} chapters={shown.pages_kind === "chapters"} done={state === "read"} />}
          {c.reader_stats && c.reader_stats.seconds > 0 && (
            <div className="muted small">
              {t("On e-readers: {h} h {m} min in {n} sessions", {
                h: Math.floor(c.reader_stats.seconds / 3600),
                m: Math.floor((c.reader_stats.seconds % 3600) / 60),
                n: c.reader_stats.sessions,
              })}
            </div>
          )}

          {c.series_description && c.series_description !== c.summary && (
            <section className="series-about">
              <div className="series-about-head">
                <span className="strong small">{t("About the series")}</span>
                {c.series_id && (
                  <Link to={`/series/${c.series_id}`} className="small">
                    {t("All issues")}
                  </Link>
                )}
              </div>
              <p className="small">{c.series_description}</p>
            </section>
          )}
          {c.web_sources && (
            <div className="small web-sources-line">
              {t("Some details were found by the AI with a web search")} <WebSources web={c.web_sources} />
            </div>
          )}
          {/* key: Previous/Next reuses this page, so a draft for one comic must not stay open on the next */}
          <DescriptionPanel
            key={c.id}
            title={t("Description")}
            text={c.summary}
            describeUrl={`/comics/${c.id}/describe`}
            onSave={async (text) => {
              await api.patch(`/comics/${c.id}`, { summary: text });
              refresh();
            }}
            canEdit={user.is_admin}
            noComicVine={isBook || c.format === "artbook" || c.library_kind === "artbook" || c.library_kind === "magazine"}
          />
          <PageGallery title={t("Inside pages")} previews={c.previews ?? []} />
          {isBook && !isAttachment && !c.is_dump && c.library_kind === "book" && <HighlightsPanel key={`hl-${c.id}`} comicId={c.id} />}
          {user.is_admin && !c.is_dump && (
            <OwnPanel key={`own-${c.id}`} target={{ kind: "comic", id: c.id }} remember="item" testid="own-item" hasNotes={c.has_notes}
                      title={isBook ? t("My notes and files: this book") : t("My notes and files: this item")} />
          )}

          <FrontLine front={c.front_line} />
          <TagGroups
            fold
            tags={c.tags}
            own={
              user.is_admin
                ? {
                    add: (name) => run(async () => {
                      const res = await api.patch(`/comics/${c.id}`, { add_tags: [name] });
                      const note = aliasNote(res);
                      if (note) toast(note);
                      refresh();
                    }),
                    remove: (name) => run(async () => {
                      await api.patch(`/comics/${c.id}`, { remove_tags: [name] });
                      refresh();
                    }),
                  }
                : undefined
            }
          />
          <CreatorFacts creators={c.creators} />

          {collectedFormat && (
            <div className="panel">
              <div className="panel-title">{t("Collected issues")}</div>
              {c.collected.issues.length > 0 ? (
                <>
                  <ul className="collected">
                    {c.collected.issues.map((i, n) => (
                      <li key={n}>{i.label}</li>
                    ))}
                  </ul>
                  <div className="muted small">
                    {t("Source")}: {t(SOURCE_LABEL[c.collected.source ?? ""] ?? c.collected.source ?? "")}
                    {c.collected.raw && <> — “{c.collected.raw}”</>}
                  </div>
                </>
              ) : (
                <div className={c.collected.status === "failed" ? "warn-text" : "muted"}>
                  {COLLECTED_STATUS[c.collected.status] ? t(COLLECTED_STATUS[c.collected.status]) : "—"}
                </div>
              )}
              {user.is_admin && (
                <div className="row gap-s mt">
                  <button className="btn btn-small" onClick={() => job(`/comics/${c.id}/collected`, t("Detection (OCR) started"))}>
                    <ScanText size={14} /> {t("Detect again")}
                  </button>
                  <button className="btn btn-small" onClick={() => setDialog("edit")}>
                    <Pencil size={14} /> {t("Enter manually")}
                  </button>
                </div>
              )}
            </div>
          )}

          {c.series_id && !c.is_dump && !noComicVine && <ReleasesPanel seriesId={c.series_id} onNewest={setNewest} />}
          {!isBook && <SearchLinks query={nextQuery(c, newest)} kind={c.library_kind} label={t("Search for “{q}” on", { q: nextQuery(c, newest) })} />}

          <dl className="facts">
            <div>
              <dt>{t("File")}</dt>
              <dd className="break">{c.path ?? c.file_name}</dd>
            </div>
            {c.original_name && (
              <div>
                <dt>{t("Original name")}</dt>
                <dd className="break">
                  {c.original_name}
                  {user.is_admin && caps.can_move_files && (
                    <>
                      {" "}
                      <button
                        className="btn btn-small"
                        onClick={restoreName}
                        title={t("The app renamed this file when organizing it. Give it back the name it arrived with.")}
                      >
                        {t("Restore original name")}
                      </button>
                    </>
                  )}
                </dd>
              </div>
            )}
            <div>
              <dt>{t("Size")}</dt>
              <dd>{[bytes(c.file_size), c.file_ext.replace(".", "").toUpperCase(), ...qualityParts(c.quality)].join(" · ")}</dd>
            </div>
            {c.sha256 && (
              <div>
                <dt>SHA-256</dt>
                <dd className="break mono small">{c.sha256}</dd>
              </div>
            )}
            {c.original_sha256 && (
              <div>
                <dt title={t("The file as it entered the library, before its bytes changed (metadata written, converted or replaced)")}>
                  {t("Original SHA-256")}
                </dt>
                <dd className="break mono small">{c.original_sha256}</dd>
              </div>
            )}
            <div>
              <dt>{t("Language")}</dt>
              <dd>
                {languageLabel(c.language)}
                {c.language_source && <span className="muted small"> — {t(LANGUAGE_SOURCES[c.language_source] ?? c.language_source)}</span>}
              </dd>
            </div>
            {isBook && c.format !== "attachment" && (
              <div>
                <dt>{t("Book type")}</dt>
                <dd>
                  {c.book_type ?? <span className="muted">{t("none")}</span>}
                  {c.book_type && c.locked_fields.includes("book_type") && <span className="muted small"> — {t("set by you")}</span>}
                </dd>
              </div>
            )}
            {isBook && c.edition && (
              <div>
                <dt>{t("Edition")}</dt>
                <dd>{editionShown(c.edition)}</dd>
              </div>
            )}
            {c.isbn && (
              <div>
                <dt>ISBN</dt>
                <dd>
                  <span className="mono isbn-value" title={t("Click to select")} onClick={(e) => window.getSelection()?.selectAllChildren(e.currentTarget)}>
                    {c.isbn}
                  </span>{" "}
                  <button className="btn btn-small" title={t("Copy the ISBN")} aria-label={t("Copy the ISBN")} onClick={() => copyIsbn(c.isbn!)}>
                    <Copy size={13} />
                  </button>
                  {c.isbn_source && <span className="muted small"> — {t(ISBN_SOURCES[c.isbn_source] ?? c.isbn_source)}</span>}
                  {c.isbn_alternates.length > 0 && (
                    <div className="muted small">
                      {t("Other ISBNs in the file")}: <span className="mono">{c.isbn_alternates.join(", ")}</span>
                    </div>
                  )}
                </dd>
              </div>
            )}
            {c.issn && (
              <div>
                <dt>ISSN</dt>
                <dd>
                  <span className="mono isbn-value" title={t("Click to select")} onClick={(e) => window.getSelection()?.selectAllChildren(e.currentTarget)}>
                    {c.issn}
                  </span>
                </dd>
              </div>
            )}
            {((isBook && !isAttachment && (c.book_files?.role ?? "book") === "book") || showsLookup(c.isbn_lookup?.kind, c.isbn, c.issn)) && (
              <IsbnLookupRow c={c} admin={user.is_admin} />
            )}
            <div>
              <dt>{t("Added")}</dt>
              <dd>{dateTime(c.added_at)}</dd>
            </div>
            {!(noComicVine && c.library_kind === "magazine") && <div>
              <dt>{t("Metadata")}</dt>
              <dd>
                {t(META_STATUS[c.meta_status] ?? c.meta_status)}
                {c.cv_url && (
                  <>
                    {" · "}
                    <a href={c.cv_url} target="_blank" rel="noreferrer">
                      ComicVine <ExternalLink size={12} />
                    </a>
                  </>
                )}
              </dd>
            </div>}
          </dl>

          <div className="row gap-s wrap">
            {user.is_admin && (
              <>
                <button className="btn btn-small" onClick={() => setDialog("edit")}>
                  <Pencil size={14} /> {t("Edit")}
                </button>
                {!noComicVine && cvCap.show && (
                  <button className="btn btn-small" onClick={() => setDialog("match")} disabled={cvCap.disabled} title={cvCap.hint || undefined}>
                    <WandSparkles size={14} /> {t("Match on ComicVine")}
                  </button>
                )}
                {!isAttachment && aiCap.show && (
                  <button className="btn btn-small" onClick={openAi} disabled={aiCap.disabled}
                          title={aiCap.hint || t("Let the AI suggest missing metadata — you confirm each field")}>
                    <Sparkles size={14} /> {t("AI assist")}
                  </button>
                )}
                <button className="btn btn-small" onClick={() => job(`/comics/${c.id}/refresh`, t("Re-reading the file…"))}>
                  <RefreshCw size={14} /> {t("Re-read file")}
                </button>
                {caps.can_rewrite_files && (
                  <button
                    className="btn btn-small"
                    disabled={replacing !== null}
                    onClick={() => replaceInput.current?.click()}
                    title={t("Upload a better version — reading progress and metadata are kept")}
                  >
                    <Upload size={14} /> {replacing !== null ? t("Uploading {p}%", { p: Math.round(replacing * 100) }) : t("Replace file")}
                  </button>
                )}
                <input
                  ref={replaceInput}
                  type="file"
                  hidden
                  accept={isAttachment ? ATTACHMENT_ONLY.join(",") : isBook && !BOOK_ARCHIVE.includes(c.file_ext) ? BOOK_TYPES : ".cbz,.cbr,.cb7,.cbt,.pdf,.epub,.zip,.rar,.7z,.tar"}
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    e.target.value = "";
                    if (file) replace(file);
                  }}
                />
              </>
            )}
            {offline.canStore(c) && <OfflineButton comic={c} />}
            {!isAttachment && (
              <a className="btn btn-small" href={fileUrl(c)} download title={t("Save the original file to this device")}>
                <Download size={14} /> {isBook ? t("Download {type}", { type: c.file_ext.replace(/^\./, "").toUpperCase() }) : t("Download file")}
              </a>
            )}
            {user.is_admin && (
              <>
                {WRITABLE.includes(c.file_ext) && !c.is_dump && !isBook && !isAttachment && caps.can_rewrite_files && (
                  <button
                    className="btn btn-small"
                    title={
                      c.file_ext === ".cbz" || c.file_ext === ".zip"
                        ? t("Embed the metadata into the CBZ file")
                        : t("RAR cannot be written, so CBR/CB7 files are converted to CBZ (images unchanged, the original goes to the trash).")
                    }
                    onClick={() =>
                      c.file_ext === ".cbz" || c.file_ext === ".zip"
                        ? job(`/comics/${c.id}/comicinfo`, t("Writing ComicInfo.xml into the file…"))
                        : setDialog("convert") // a conversion replaces the file: ask first
                    }
                  >
                    <FileCode2 size={14} />{" "}
                    {c.file_ext === ".cbz" || c.file_ext === ".zip" ? t("Write ComicInfo.xml") : t("Convert to CBZ and write ComicInfo.xml")}
                  </button>
                )}
                {(c.extras || c.special_switch) && (
                  <span className="special-toggle">
                    <button
                      className={cx("btn btn-small", c.special && "active")}
                      title={
                        c.special_switch
                          ? t("A special (a bookazine or an extra edition) is listed apart from the numbered issues")
                          : t("A special (annual, one-shot, #0...) is listed apart and stays out of the issue numbering")
                      }
                      aria-expanded={c.special && !c.special_switch ? regularMenu : undefined}
                      onClick={async () => {
                        if (c.special && c.special_switch) {
                          // a magazine issue: back as a regular issue at once (no formats to choose)
                          if (await run(() => api.post(`/comics/${c.id}/special`, { special: false }), t("Now a regular magazine issue"))) refresh();
                          return;
                        }
                        if (c.special) {
                          setRegularMenu((v) => !v); // 0.48: back as a regular one: as what?
                          return;
                        }
                        if (await run(() => api.post(`/comics/${c.id}/special`, { special: true }), t("Marked as a special"))) refresh();
                      }}
                    >
                      <Star size={14} /> {c.special ? t("Special: yes") : t("Mark as special")}
                    </button>
                    {c.special && !c.special_switch && regularMenu && (
                      <span className="special-menu" role="group" aria-label={t("Regular as:")} data-testid="regular-menu">
                        <span className="small">{t("Regular as:")}</span>
                        {regularChoices(c.format, c.library_kind).map((f) => (
                          <button
                            key={f}
                            type="button"
                            className={cx("btn btn-small", f === c.format && "btn-primary")}
                            onClick={async () => {
                              setRegularMenu(false);
                              const body = f === c.format ? { special: false } : { special: false, format: f };
                              if (await run(() => api.post(`/comics/${c.id}/special`, body), regularToast(f, c.library_kind, t))) refresh();
                            }}
                          >
                            {formatLabel(f, c.library_kind)}
                          </button>
                        ))}
                        <button type="button" className="btn btn-small btn-ghost" onClick={() => setRegularMenu(false)}>
                          {t("Cancel")}
                        </button>
                      </span>
                    )}
                  </span>
                )}
                {canGoBackToDump(c, caps.can_move_files) && (
                  <button className="btn btn-small" onClick={() => setDialog("dump")}
                          title={t("Filed in the wrong place? The item goes back to the Dump and gets a new proposal")}>
                    <Inbox size={14} /> {t("Back to the Dump")}
                  </button>
                )}
                <button className="btn btn-small btn-danger-ghost" onClick={() => setDialog("trash")}
                        title={hides ? t("This library keeps its files in place: the item is hidden in the app and can be shown again from the trash page") : undefined}>
                  {hides ? <EyeOff size={14} /> : <Trash2 size={14} />} {hides ? t("Hide") : t("Move to trash")}
                </button>
              </>
            )}
          </div>

          {(c.prev_id || c.next_id) && (
            <div className="row gap mt">
              {c.prev_id && (
                <Link className="btn btn-ghost" to={`/comic/${c.prev_id}`}>
                  <ChevronLeft size={16} /> {t("Previous")}
                </Link>
              )}
              <div className="grow" />
              {c.next_id && (
                <Link className="btn btn-ghost" to={`/comic/${c.next_id}`}>
                  {t("Next")} <ChevronRight size={16} />
                </Link>
              )}
            </div>
          )}
        </div>
      </div>

      <VariantCovers variants={c.variants ?? []} issues={[]} isAdmin={user.is_admin} title={t("Variant covers")} />
      <PageDrop enabled={bookDrop && !dropped} hint={t("Drop files to add them to this book as attachments or formats")} onFiles={setDropped} />
      {dropped && bookDrop && c.book_files && mainBook && (
        <BookDropDialog
          books={[{
            id: c.book_files.book_id,
            title: c.book_files.book_title,
            file_name: mainBook.file_name,
            formats: c.book_files.files.filter((f) => f.role !== "attachment").map((f) => f.file_ext.replace(/^\./, "").toUpperCase()),
          }]}
          bookId={c.book_files.book_id}
          files={dropped}
          onClose={() => setDropped(null)}
        />
      )}
      {dialog === "edit" && <EditComicDialog key={c.id} comic={c} onClose={() => setDialog(null)} onSaved={refresh} />}
      {dialog === "cover" && <CoverPicker key={c.id} comic={c} onClose={() => setDialog(null)} onSaved={refresh} />}
      {dialog === "match" && <CvMatchDialog key={c.id} comic={c} onClose={() => setDialog(null)} onSaved={refresh} />}
      {dialog === "ai" && aiProvider && <AiSuggestDialog key={c.id} comic={c} provider={aiProvider} onClose={() => setDialog(null)} onApplied={refresh} />}
      {dialog === "convert" && (
        <Confirm
          title={t("Convert to CBZ?")}
          text={t("The images are copied unchanged into a new CBZ file and the metadata is written into it. The original CBR/CB7 goes to the trash, where it stays until you delete it.")}
          confirmLabel="Convert to CBZ and write ComicInfo.xml"
          onConfirm={() => job(`/comics/${c.id}/comicinfo`, t("Writing ComicInfo.xml into the file…"))}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog === "dump" && (
        <Confirm
          title={t("Back to the Dump?")}
          text={
            <>
              {t("The file moves into the Dump folder and the item leaves its series. The Dump analyses it again and proposes a place; nothing is filed until you accept the new proposal.")}
              <br />
              {t("Reading progress, notes, highlights, lists and the fields you set by hand stay with it.")}
              <br />
              {t("A series it leaves empty is removed, with its description and ComicVine link, as after a trash.")}
              {otherFiles > 0 && (
                <>
                  <br />
                  {t("Its other formats, versions and attachments ({n}) go with it and come back as one book.", { n: otherFiles })}
                </>
              )}
              <br />
              <code>{c.path}</code>
            </>
          }
          confirmLabel="Back to the Dump"
          onConfirm={backToDump}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog === "trash" && hides && (
        <Confirm
          title={t("Hide this item?")}
          text={
            <>
              {t("This library keeps its files in place: the file stays where it is. The item is hidden in the app and can be shown again from the trash page (Restore).")}
              <br />
              <code>{c.path}</code>
            </>
          }
          confirmLabel="Hide"
          onConfirm={trash}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog === "trash" && !hides && (
        <Confirm
          title={t("Move to trash?")}
          text={
            <>
              <TrashNote />
              <br />
              <code>{c.path}</code>
              {otherFiles > 0 && (
                <label className="row gap-s mt">
                  <input type="checkbox" checked={withFiles} onChange={(e) => setWithFiles(e.target.checked)} />
                  {t("Also move its other formats and attachments ({n}) to the trash", { n: otherFiles })}
                </label>
              )}
            </>
          }
          confirmLabel="Move to trash"
          danger
          onConfirm={trash}
          onClose={() => setDialog(null)}
        />
      )}
    </div>
  );
}

/** How much of the comic this user has read: percentage, page and a bar in the accent colour. */
function ReadingProgress({ fraction, page, total, done, chapters }: { fraction: number; page: number; total: number; done: boolean; chapters?: boolean }) {
  const percent = Math.round(fraction * 100);
  return (
    <div className="reading-progress" title={t("{p}% read", { p: percent })}>
      <div className="reading-progress-text small">
        <span className="strong">{t("{p}% read", { p: percent })}</span>
        <span className="muted">{done ? t("Finished") : chapters ? t("chapter {n} of {total}", { n: page + 1, total }) : t("page {n} of {total}", { n: page + 1, total })}</span>
      </div>
      <div className="reading-progress-track" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
        <div className={cx("reading-progress-fill", done && "done")} style={{ width: `${percent}%` }} />
      </div>
    </div>
  );
}
