import ePub, { type Book, type Contents, type Location, type NavItem, type Rendition } from "epubjs";
import {
  AArrowDown,
  AArrowUp,
  ArrowLeft,
  BookOpen,
  Coffee,
  Maximize,
  Minimize,
  Moon,
  Sun,
  TableOfContents,
  X,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router";
import { ApiError, type ComicDetail } from "../api";
import { knownPlace, useComicPlace, useMoved, useReaderDetail } from "../comicPlace";
import ElsewhereNote from "../components/ElsewhereNote";
import { ProgressBar } from "../components/Progress";
import { useToast } from "../components/Toast";
import { t } from "../i18n";
import { useTheme } from "../theme";
import { fileUrl } from "../fileAddress";
import { bookTitle, comicTitle, cx } from "../util";
import * as offline from "../offline";
import { resumes } from "../placeKeeper";
import type { SavedProgress } from "../progressQueue";
import { backPath } from "../readerChoice";
import { browserKey } from "../readerKeys";
import { chapterAddress } from "../bookChapters";
import { KEPT_HIDDEN, offPageBoxes, type LayoutBox } from "../bookLayout";

type BookTheme = "light" | "sepia" | "dark";

const THEME_NEXT: Record<BookTheme, BookTheme> = { light: "sepia", sepia: "dark", dark: "light" };
const THEME_LABEL: Record<BookTheme, string> = { light: "Theme: light", sepia: "Theme: sepia", dark: "Theme: dark" };
const THEME_ICON: Record<BookTheme, typeof Sun> = { light: Sun, sepia: Coffee, dark: Moon };
// colours of the book page per theme: the stage background matches the body of the rendered chapter
const THEME_COLORS: Record<BookTheme, { bg: string; fg: string; link: string }> = {
  light: { bg: "#fbfaf7", fg: "#1d1d1b", link: "#b8343a" },
  sepia: { bg: "#f3e9d2", fg: "#3b2f1e", link: "#8a4b2a" },
  dark: { bg: "#121316", fg: "#d6d6d2", link: "#ef7a7e" },
};
const FONT_MIN = 70;
const FONT_MAX = 200;
const FONT_STEP = 10;
const LOCATIONS_CACHE_LIMIT = 500_000; // bytes of JSON kept in localStorage per book
const SAVE_DELAY = 1500;

function pref<T extends string>(key: string, fallback: T): T {
  try {
    return (localStorage.getItem(key) as T) || fallback;
  } catch {
    return fallback;
  }
}
function savePref(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* storage unavailable */
  }
}

function fullscreenElement(): Element | null {
  const d = document as Document & { webkitFullscreenElement?: Element };
  return document.fullscreenElement ?? d.webkitFullscreenElement ?? null;
}
const fullscreenSupported = !!(
  document.documentElement.requestFullscreen ||
  (document.documentElement as HTMLElement & { webkitRequestFullscreen?: () => void }).webkitRequestFullscreen
);

/** Reads the book file with download progress (the response carries a Content-Length). */
async function fetchBook(book: ComicDetail, onProgress: (fraction: number | null) => void): Promise<ArrayBuffer> {
  const res = await fetch(fileUrl(book), { credentials: "same-origin" });
  if (!res.ok) {
    let message = `Error ${res.status}`;
    try {
      const data = await res.json();
      if (typeof data.detail === "string") message = data.detail;
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message);
  }
  const total = Number(res.headers.get("Content-Length")) || 0;
  if (!res.body || !total) return res.arrayBuffer();
  const reader = res.body.getReader();
  const chunks: Uint8Array[] = [];
  let received = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    received += value.length;
    onProgress(received / total);
  }
  const out = new Uint8Array(received);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.length;
  }
  return out.buffer;
}

function stripFragment(href: string): string {
  return href.split("#")[0].replace(/^\.\.?\//, "");
}

/** The table-of-contents entry for a spine href (nested entries included). */
function findChapter(toc: NavItem[], href: string): NavItem | null {
  const target = stripFragment(href);
  for (const item of toc) {
    if (stripFragment(item.href) === target || target.endsWith("/" + stripFragment(item.href))) return item;
    const inner = item.subitems?.length ? findChapter(item.subitems, href) : null;
    if (inner) return inner;
  }
  return null;
}

interface Pos {
  index: number;
  cfi: string;
  href: string;
  atEnd: boolean;
  percentage: number | null;
}

/** 0.56: what epub.js offers on a spine section (its typings leave ``find`` out). */
interface FindableSection {
  href: string;
  load: (request: unknown) => Promise<unknown>;
  find: (query: string) => { cfi: string; excerpt: string }[];
  unload: () => void;
}

/** Elements a chapter's CSS put wholly outside the columns of its text (a heading hidden with "left: -999em") made
 * the reader count thousands of pixels of empty pages: they are kept where they take no room, still readable by
 * screen readers, and the chapter is measured again (bookLayout.ts). */
function keepOnPages(contents: Contents) {
  const doc = contents.document;
  const view = doc?.defaultView;
  if (!doc?.body || !view) return;
  const els = Array.from(doc.body.querySelectorAll<HTMLElement>("*"));
  const positioned = new Set<Element>();
  const boxes: LayoutBox[] = [];
  const of: HTMLElement[] = [];
  for (const el of els) {
    const pos = view.getComputedStyle(el).position;
    const out = pos === "absolute" || pos === "fixed";
    if (out) positioned.add(el);
    else if (el.parentElement && el.parentElement !== doc.body && insidePositioned(el.parentElement, positioned)) continue;
    const r = el.getBoundingClientRect();
    if (!out && r.width === 0 && r.height === 0) continue;
    boxes.push({ left: r.left, right: r.right, positioned: out });
    of.push(el);
  }
  const moved = offPageBoxes(boxes);
  for (const i of moved) for (const [k, v] of Object.entries(KEPT_HIDDEN)) of[i].style.setProperty(k, v, "important");
  if (moved.length) measureAgain(contents);
}

/** epub.js counts the pages of a chapter again (it does so by itself, but only some moments later) */
function measureAgain(contents: Contents) {
  (contents as unknown as { resizeCheck?: () => void }).resizeCheck?.();
}

function insidePositioned(el: Element | null, positioned: Set<Element>): boolean {
  for (let e = el; e; e = e.parentElement) if (positioned.has(e)) return true;
  return false;
}

export default function BookReader() {
  const { id } = useParams();
  const comicId = Number(id);
  // 0.56: a hit of "Search inside books": the chapter (spine index) and the word to find there. Opening a hit is a
  // look, not reading: the position is saved only once the reader moves away from the hit's page (placeKeeper.ts).
  const [searchParams] = useSearchParams();
  const sectionParam = searchParams.get("section");
  const jump = useRef<{ section: number; find: string | null } | null>(
    sectionParam !== null && /^\d+$/.test(sectionParam) ? { section: Number(sectionParam), find: searchParams.get("find") } : null,
  );
  const navigate = useNavigate();
  const [appTheme] = useTheme();

  const { data: comic, error: comicError } = useReaderDetail(comicId);
  // where the reader is: what is saved and when, and the question when another device read on (placeKeeper.ts)
  const { keeper, elsewhere } = useComicPlace(comicId, comic, SAVE_DELAY);
  /** the text kept on the screen through several steps of its size (else it creeps towards the start of the chapter) */
  const heldText = useRef<string | null>(null);
  const startsReading = useMoved(keeper, "section", "find", "from");
  const moved = useCallback(() => {
    heldText.current = null;
    startsReading();
  }, [startsReading]);
  const location = useLocation();
  /** Back: an e-book waiting in the Dump returns where it was opened (the Dump keeps its filters in the
   *  address), or to the Dump; a library book to its page */
  const leave = () => {
    if (comic?.is_dump && location.key !== "default") navigate(-1);
    else navigate(comic ? backPath(comic) : "/");
  };

  const stageRef = useRef<HTMLDivElement>(null);
  const bookRef = useRef<Book | null>(null);
  const renditionRef = useRef<Rendition | null>(null);
  const [download, setDownload] = useState<number | null>(null); // fraction of the file received
  const [stage, setStage] = useState<"loading" | "opening" | "placing" | "ready" | "error">("loading");
  const [loadError, setLoadError] = useState<string | null>(null);
  const [toc, setToc] = useState<NavItem[]>([]);
  const [tocOpen, setTocOpen] = useState(false);
  const [pos, setPos] = useState<Pos | null>(null);
  const [locationsReady, setLocationsReady] = useState(false);
  const [ended, setEnded] = useState(false);
  const endShown = useRef(false);
  const [ui, setUi] = useState(true);
  const [isFs, setIsFs] = useState(false);
  const [fontSize, setFontSize] = useState(() => {
    const v = Number(pref("rc-book-font", "100"));
    return Number.isFinite(v) && v >= FONT_MIN && v <= FONT_MAX ? v : 100;
  });
  const [theme, setTheme] = useState<BookTheme>(() => {
    const saved = pref<BookTheme | "">("rc-book-theme", "");
    if (saved === "light" || saved === "sepia" || saved === "dark") return saved;
    const dark = appTheme === "dark" || (appTheme === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
    return dark ? "dark" : "light";
  });

  // toolbars show briefly on open, then hide until the centre is tapped
  useEffect(() => {
    setUi(true);
    const timer = setTimeout(() => setUi(false), 2500);
    return () => clearTimeout(timer);
  }, [comicId]);

  /** the place on the screen, as it is saved */
  const here = useRef<SavedProgress | null>(null);
  const next = useCallback(() => {
    moved();
    if (here.current?.completed) keeper.at(here.current); // on from the last page: there is no other, this is its end
    void renditionRef.current?.next();
  }, [moved, keeper]);
  const prev = useCallback(() => {
    moved();
    void renditionRef.current?.prev();
  }, [moved]);

  // --- open the book -----------------------------------------------------------------
  const toast = useToast();
  /** the book's pages go from right to left (Hebrew, Arabic, manga): the next page is on the left */
  const rtl = useRef(false);
  const left = useCallback(() => (rtl.current ? next : prev)(), [next, prev]);
  const right = useCallback(() => (rtl.current ? prev : next)(), [next, prev]);
  useEffect(() => {
    if (!comic || !stageRef.current) return;
    let alive = true;
    let book: Book | null = null;
    let rendition: Rendition | null = null;
    const el = stageRef.current;
    setStage("loading");
    setLoadError(null);
    setDownload(null);
    setPos(null);
    here.current = null;
    heldText.current = null;
    setToc([]);
    setLocationsReady(false);
    setEnded(false);
    endShown.current = false;

    (async () => {
      try {
        // a book downloaded to this browser opens from the stored copy: no disk read on the server, works offline
        const rec = await offline.get(comic.id).catch(() => undefined);
        let data: ArrayBuffer | null = null;
        if (rec && !rec.pages.length) {
          data = await offline.fileData(comic.id).catch((err) => {
            console.warn("Cannot read the copy stored in this browser", err);
            return null;
          });
          // (offline the details are the stored ones, so this only shows while the server answers)
          if (data && rec.detail.file_size !== comic.file_size)
            toast(t("The copy in this browser differs from the file on the server — download it again to read the current version."));
        }
        if (!alive) return;
        data ??= await fetchBook(comic, (f) => alive && setDownload(f));
        if (!alive) return;
        setStage("opening");
        book = ePub(data);
        bookRef.current = book;
        await book.ready;
        if (!alive) return;
        rtl.current = (book.packaging.metadata as { direction?: string }).direction === "rtl";
        rendition = book.renderTo(el, {
          width: "100%",
          height: "100%",
          flow: "paginated",
          spread: "auto",
          minSpreadWidth: 900,
          allowScriptedContent: false,
        });
        renditionRef.current = rendition;
        // a chapter's own CSS must not push its text out of the pages (bookLayout.ts)
        rendition.hooks.content.register((contents: Contents) => keepOnPages(contents));
        for (const name of Object.keys(THEME_COLORS) as BookTheme[]) {
          const c = THEME_COLORS[name];
          rendition.themes.register(name, {
            body: { background: c.bg, color: c.fg },
            a: { color: c.link },
            "a:visited": { color: c.link },
            img: { "max-width": "100%" },
          });
        }
        rendition.themes.select(theme);
        rendition.themes.fontSize(`${fontSize}%`);

        rendition.on("relocated", (loc: Location) => {
          if (!alive || !book) return;
          const has = book.locations.length() > 0;
          const p: Pos = {
            index: loc.start.index,
            cfi: loc.start.cfi,
            href: loc.start.href,
            atEnd: !!loc.atEnd,
            percentage: has ? book.locations.percentageFromCfi(loc.start.cfi) : null,
          };
          setPos(p);
          here.current = {
            page: p.index,
            location: p.cfi,
            ...(p.percentage != null ? { percentage: p.percentage } : {}),
            // only at the end; otherwise left out, so reading in a finished book keeps it finished
            ...(p.atEnd ? { completed: true } : {}),
          };
          keeper.at(here.current);
          if (loc.atEnd && !endShown.current) {
            endShown.current = true;
            setEnded(true);
          } else if (!loc.atEnd) {
            endShown.current = false;
          }
        });

        // taps and swipes land inside the chapter's iframe: epub.js forwards those events
        let touch: { x: number; y: number } | null = null;
        rendition.on("touchstart", (e: TouchEvent) => {
          const tch = e.changedTouches[0];
          touch = tch ? { x: tch.clientX, y: tch.clientY } : null;
        });
        rendition.on("touchend", (e: TouchEvent) => {
          const tch = e.changedTouches[0];
          if (!touch || !tch || !rendition) return;
          const dx = tch.clientX - touch.x;
          const dy = tch.clientY - touch.y;
          touch = null;
          if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy) * 1.5) {
            if (dx < 0) right();
            else left();
          }
        });
        rendition.on("click", (e: MouseEvent) => {
          if (!rendition) return;
          const target = e.target as Element | null;
          if (target?.closest?.("a")) {
            moved();
            return; // links inside the book are followed, never turn the page
          }
          // the chapter's iframe is as wide as all its columns (its innerWidth is not the screen) and
          // moves left page by page: where the tap is on the visible page comes from the iframe's place on screen
          const frame = (e.view as Window | null)?.frameElement;
          const box = el.getBoundingClientRect();
          const at = frame ? frame.getBoundingClientRect().left + e.clientX : e.clientX;
          const x = (at - box.left) / (box.width || 1);
          if (x < 0.25) left();
          else if (x > 0.75) right();
          else setUi((v) => !v);
        });
        rendition.on("keydown", (e: KeyboardEvent) => onKey(e));

        book.loaded.navigation.then((nav) => alive && setToc(nav.toc || [])).catch(() => {});

        const progress = comic.progress; // the newest place known (offline.ts)
        const at = resumes(progress, progress?.percentage ?? 0) ? progress : null;
        keeper.open(knownPlace(progress));
        const start = at?.location || undefined;
        // read on an e-paper reader (KOSync): only a percentage, no position here; it is applied once the
        // locations are known (below)
        const fromDevice = !jump.current && at && !start && at.percentage ? at.percentage : null;
        let jumped = false;
        if (jump.current) {
          // 0.56: the search hit's chapter, and in it the first place holding the matched word (highlighted)
          const target = jump.current;
          jump.current = null;
          try {
            const section = book.spine.get(target.section) as unknown as FindableSection | null;
            if (section) {
              let cfi: string | null = null;
              if (target.find) {
                await section.load(book.load.bind(book));
                cfi = section.find(target.find)[0]?.cfi ?? null;
                section.unload();
              }
              await rendition.display(cfi ?? section.href);
              if (cfi) rendition.annotations.highlight(cfi, {}, () => undefined, "search-hit", { fill: "#f5c518", "fill-opacity": "0.45" });
              jumped = true;
            }
          } catch (err) {
            console.warn("Cannot open the search hit", err);
          }
          if (!alive) return;
        }
        if (!jumped) {
          try {
            await rendition.display(start);
          } catch {
            if (start) await rendition.display(); // a stale position from another copy of the file
          }
        }
        if (!alive) return;
        // from here on moving counts as reading
        const ready = () => {
          setStage("ready");
          keeper.reached();
        };
        if (fromDevice === null) ready();
        else setStage("placing");

        // locations give a percentage and the slider; generated once per file, in the background
        const cacheKey = `rc-book-locs-${comic.id}-${comic.file_size}`;
        let cached: string | null = null;
        try {
          cached = localStorage.getItem(cacheKey);
        } catch {
          /* storage unavailable */
        }
        if (cached) {
          try {
            book.locations.load(cached);
          } catch {
            cached = null;
          }
        }
        if (!cached) {
          await book.locations.generate(1600);
          if (!alive) return;
          const json = book.locations.save();
          if (json.length <= LOCATIONS_CACHE_LIMIT) savePref(cacheKey, json);
        }
        if (!alive) return;
        setLocationsReady(true);
        if (fromDevice !== null) {
          try {
            await rendition.display(book.locations.cfiFromPercentage(Math.max(0, Math.min(1, fromDevice))));
          } catch {
            /* the start of the book stays */
          }
          if (!alive) return;
          ready();
        }
        const loc = rendition.currentLocation() as unknown as Location | undefined;
        if (loc?.start) setPos((p) => (p ? { ...p, percentage: book!.locations.percentageFromCfi(p.cfi) } : p));
      } catch (err) {
        if (!alive) return;
        console.warn("Cannot open the book", err);
        setLoadError(err instanceof ApiError ? err.message : err instanceof Error && err.message ? err.message : t("Error"));
        setStage("error");
      }
    })();

    return () => {
      alive = false;
      try {
        rendition?.destroy();
      } catch {
        /* already gone */
      }
      try {
        book?.destroy();
      } catch {
        /* already gone */
      }
      renditionRef.current = null;
      bookRef.current = null;
      el.innerHTML = "";
    };
    // the book is opened once per comic; theme and font size are applied by their own effects
  }, [comic?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    renditionRef.current?.themes.select(theme);
  }, [theme, stage]);
  // a text of another size falls on other pages: the page with the text shown before is shown again
  const shownSize = useRef(fontSize);
  useEffect(() => {
    const rendition = renditionRef.current;
    if (!rendition) return;
    rendition.themes.fontSize(`${fontSize}%`);
    if (shownSize.current === fontSize) return;
    shownSize.current = fontSize;
    heldText.current ??= here.current?.location ?? null;
    if (stage !== "ready" || !heldText.current) return;
    for (const contents of rendition.getContents() as unknown as Contents[]) measureAgain(contents);
    rendition.display(heldText.current).catch(() => {});
  }, [fontSize, stage]);

  const changeTheme = () => {
    const next = THEME_NEXT[theme];
    setTheme(next);
    savePref("rc-book-theme", next);
  };
  const changeFont = (delta: number) => {
    const next = Math.max(FONT_MIN, Math.min(FONT_MAX, fontSize + delta));
    setFontSize(next);
    savePref("rc-book-font", String(next));
  };


  const toggleFullscreen = useCallback(async () => {
    const el = document.documentElement as HTMLElement & { webkitRequestFullscreen?: () => void };
    const d = document as Document & { webkitExitFullscreen?: () => void };
    try {
      if (fullscreenElement()) await (document.exitFullscreen?.() ?? d.webkitExitFullscreen?.());
      else await (el.requestFullscreen?.() ?? el.webkitRequestFullscreen?.());
    } catch {
      /* not allowed */
    }
  }, []);

  const onKeyRef = useRef<(e: KeyboardEvent) => void>(() => {});
  const onKey = (e: KeyboardEvent) => onKeyRef.current(e);
  onKeyRef.current = (e: KeyboardEvent) => {
    if (e.target instanceof HTMLInputElement || e.target instanceof HTMLSelectElement || browserKey(e)) return;
    switch (e.key) {
      case "ArrowRight":
        e.preventDefault();
        right();
        break;
      case "ArrowLeft":
        e.preventDefault();
        left();
        break;
      case " ":
      case "PageDown":
        e.preventDefault();
        next();
        break;
      case "PageUp":
        e.preventDefault();
        prev();
        break;
      case "f":
        toggleFullscreen();
        break;
      case "+":
      case "=":
        changeFont(FONT_STEP);
        break;
      case "-":
        changeFont(-FONT_STEP);
        break;
      case "Escape":
        if (tocOpen) setTocOpen(false);
        else if (!fullscreenElement()) leave();
        break;
    }
  };
  useEffect(() => {
    const handler = (e: KeyboardEvent) => onKeyRef.current(e);
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, []);

  useEffect(() => {
    const onFs = () => setIsFs(!!fullscreenElement());
    document.addEventListener("fullscreenchange", onFs);
    document.addEventListener("webkitfullscreenchange", onFs);
    return () => {
      document.removeEventListener("fullscreenchange", onFs);
      document.removeEventListener("webkitfullscreenchange", onFs);
    };
  }, []);

  // keep the screen on while reading
  useEffect(() => {
    type WakeLock = { release: () => Promise<void> };
    let lock: WakeLock | null = null;
    const nav = navigator as Navigator & { wakeLock?: { request: (t: "screen") => Promise<WakeLock> } };
    const acquire = () => nav.wakeLock?.request("screen").then((l) => (lock = l)).catch(() => {});
    acquire();
    const onVis = () => document.visibilityState === "visible" && acquire();
    document.addEventListener("visibilitychange", onVis);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("visibilitychange", onVis);
      lock?.release().catch(() => {});
      document.body.style.overflow = prevOverflow;
    };
  }, []);

  /** an entry of the table of contents */
  const goTo = (entry: string) => {
    setTocOpen(false);
    const book = bookRef.current;
    if (!book) return;
    const files: string[] = [];
    book.spine.each((section: { href: string }) => files.push(section.href));
    const target = chapterAddress(entry, book.packaging.navPath || book.packaging.ncxPath || "", files);
    if (target) moved();
    const shown = target ? renditionRef.current?.display(target) : Promise.reject(new Error(entry));
    shown?.catch(() => toast(t("This chapter is not in the book"), "error"));
  };
  const jumpTo = (percent: number) => {
    const book = bookRef.current;
    if (!book || !locationsReady) return;
    const cfi = book.locations.cfiFromPercentage(Math.max(0, Math.min(1, percent / 100)));
    if (!cfi) return;
    moved();
    renditionRef.current?.display(cfi).catch(() => {});
  };
  /** the place read on another device: its position, else its percentage (an e-reader's), else its chapter */
  const goElsewhere = () => {
    const there = keeper.goThere();
    const book = bookRef.current;
    if (!there || !book) return;
    const target = there.location
      ?? (there.percentage != null && locationsReady ? book.locations.cfiFromPercentage(there.percentage) : book.spine.get(there.page)?.href);
    if (target) renditionRef.current?.display(target).catch(() => {});
  };

  // --- render --------------------------------------------------------------------------
  const failed = comicError ?? null;
  const errorText = loadError ?? (failed ? (failed instanceof ApiError ? failed.message : t("Error")) : null);
  const total = comic?.page_count ?? 0;
  const chapter = pos ? findChapter(toc, pos.href) : null;
  const chapterLabel = chapter?.label?.trim() || (pos && total ? t("Chapter {n} of {total}", { n: pos.index + 1, total }) : "");
  const percent = pos?.percentage != null ? Math.round(pos.percentage * 100) : null;
  const ThemeIcon = THEME_ICON[theme];
  const colors = THEME_COLORS[theme];

  return (
    <div className={cx("reader", "book-reader", `book-${theme}`, ui && "ui-on")} style={{ background: colors.bg, color: colors.fg }}>
      <div className="book-stage" ref={stageRef} />

      {(stage !== "ready" || !comic) && (
        <div className="book-loading">
          <div className="prepare-card">
            <div className="strong">{comic ? bookTitle(comic) : errorText ? t("Cannot open the book") : t("Loading…")}</div>
            {errorText ? (
              <div className="warn-text small">{comic ? `${t("Cannot open the book")}: ${errorText}` : errorText}</div>
            ) : (
              <>
                <div className="small muted">
                  {stage === "placing"
                    ? t("Finding the place where you stopped…")
                    : stage === "opening"
                    ? t("Opening the book…")
                    : download != null
                      ? t("Downloading the book… {p}%", { p: Math.round(download * 100) })
                      : t("Loading…")}
                </div>
                <ProgressBar value={stage === "loading" && download != null ? download : null} />
              </>
            )}
            <button className="btn btn-small" onClick={leave}>
              {t("Back")}
            </button>
          </div>
        </div>
      )}

      {comic && (
        <>
          <div className="reader-top">
            <button className="icon-btn" onClick={leave} aria-label={t("Back")}>
              <ArrowLeft size={22} />
            </button>
            <div className="reader-title">
              <div className="clamp-2 strong" title={bookTitle(comic)}>{bookTitle(comic)}</div>
              {/* the chapter while reading; the series (and its number) of a book that has its own title */}
              <div className="ellipsis small muted">{chapterLabel || (comic.title ? comicTitle(comic) : "")}</div>
            </div>
            <button
              className={cx("icon-btn", tocOpen && "active")}
              title={t("Table of contents")}
              aria-label={t("Table of contents")}
              aria-expanded={tocOpen}
              onClick={() => setTocOpen((v) => !v)}
            >
              <TableOfContents size={20} />
            </button>
            <button className="icon-btn" aria-label={t("Smaller text")} title={t("Smaller text")} onClick={() => changeFont(-FONT_STEP)} disabled={fontSize <= FONT_MIN}>
              <AArrowDown size={20} />
            </button>
            <button className="icon-btn" aria-label={t("Larger text")} title={t("Larger text")} onClick={() => changeFont(FONT_STEP)} disabled={fontSize >= FONT_MAX}>
              <AArrowUp size={20} />
            </button>
            <button className="icon-btn" title={t(THEME_LABEL[THEME_NEXT[theme]])} aria-label={t(THEME_LABEL[theme])} onClick={changeTheme}>
              <ThemeIcon size={20} />
            </button>
            {fullscreenSupported && (
              <button className="icon-btn" aria-label={t("Fullscreen")} onClick={toggleFullscreen}>
                {isFs ? <Minimize size={20} /> : <Maximize size={20} />}
              </button>
            )}
          </div>

          <div className="reader-bottom">
            <span className="small mono nowrap">{pos && total ? `${pos.index + 1} / ${total}` : ""}</span>
            <input
              type="range"
              min={0}
              max={100}
              value={percent ?? 0}
              disabled={!locationsReady}
              onChange={(e) => jumpTo(Number(e.target.value))}
              aria-label={t("Reading position")}
            />
            <span className="small mono nowrap">{percent != null ? `${percent}%` : "…"}</span>
          </div>

          {tocOpen && (
            <>
              <div className="book-toc-scrim" onClick={() => setTocOpen(false)} />
              <aside className="book-toc" role="dialog" aria-label={t("Table of contents")}>
                <div className="row center-v book-toc-head">
                  <div className="strong grow">{t("Table of contents")}</div>
                  <button className="icon-btn" onClick={() => setTocOpen(false)} aria-label={t("Close")}>
                    <X size={20} />
                  </button>
                </div>
                {toc.length ? (
                  <TocList items={toc} current={chapter} onPick={goTo} />
                ) : (
                  <div className="muted small book-toc-empty">{t("This book has no table of contents.")}</div>
                )}
              </aside>
            </>
          )}

          {elsewhere && <ElsewhereNote text={elsewhereText(elsewhere)} onGo={goElsewhere} onStay={() => keeper.stay()} />}

          {ended && (
            <div className="reader-end" onClick={() => setEnded(false)}>
              <div className="reader-end-card" onClick={(e) => e.stopPropagation()}>
                <div className="eyebrow">{t("The end")}</div>
                <h2>{bookTitle(comic)}</h2>
                {comic.next_id ? (
                  <Link to={`/read/${comic.next_id}`} className="btn btn-primary btn-block">
                    <BookOpen size={16} /> {t("Read next")}
                  </Link>
                ) : comic.is_dump ? null : (
                  <p className="muted">{t("This is the last item in the series.")}</p>
                )}
                <div className="row gap">
                  <button className="btn grow" onClick={() => setEnded(false)}>
                    {t("Stay")}
                  </button>
                  {comic.is_dump ? (
                    <button className="btn grow" onClick={leave}>
                      {t("Back")}
                    </button>
                  ) : (
                    <Link className="btn grow" to={comic.series_id ? `/series/${comic.series_id}` : `/comic/${comic.id}`}>
                      {t("Go to series")}
                    </Link>
                  )}
                </div>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function elsewhereText(p: SavedProgress): string {
  return p.percentage != null
    ? t("You read on to {p}% on another device", { p: Math.round(p.percentage * 100) })
    : t("You read on to chapter {n} on another device", { n: p.page + 1 });
}

function TocList({ items, current, onPick, depth = 0 }: { items: NavItem[]; current: NavItem | null; onPick: (href: string) => void; depth?: number }) {
  return (
    <ul className={cx("book-toc-list", depth > 0 && "nested")}>
      {items.map((item, i) => (
        <li key={`${item.id || item.href}-${i}`}>
          <button className={cx("book-toc-item", current && current.href === item.href && "active")} onClick={() => onPick(item.href)}>
            {item.label?.trim() || item.href}
          </button>
          {!!item.subitems?.length && <TocList items={item.subitems} current={current} onPick={onPick} depth={depth + 1} />}
        </li>
      ))}
    </ul>
  );
}
