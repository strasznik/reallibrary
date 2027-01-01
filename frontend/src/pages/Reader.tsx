import { useQuery } from "@tanstack/react-query";
import {
  ArrowLeft,
  ArrowLeftRight,
  BookOpen,
  CircleQuestionMark,
  Columns2,
  GalleryVertical,
  Maximize,
  Minimize,
  RectangleVertical,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type PointerEvent as RPointerEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { api, ApiError, serverText, type ComicSummary } from "../api";
import { knownPlace, useComicPlace, useMoved, useReaderDetail } from "../comicPlace";
import { hideBrokenImage } from "../components/Cards";
import ElsewhereNote from "../components/ElsewhereNote";
import { ProgressBar } from "../components/Progress";
import { useToast } from "../components/Toast";
import { PAGE_DAMAGED, pageIsDamaged } from "../damagedPages";
import { pageUrl } from "../fileAddress";
import { comicTitle, cx } from "../util";
import { t } from "../i18n";
import * as offline from "../offline";
import { resumes } from "../placeKeeper";
import { ButtonKeys, browserKey } from "../readerKeys";
import { Settle } from "../settle";
import { pageOf, spreadsOf } from "../spreads";
import { UserScroll, watchUserScroll } from "../userScroll";

type Mode = "single" | "double" | "vertical";
type Fit = "screen" | "width" | "original";
interface Zoom {
  scale: number;
  x: number;
  y: number;
}

const MODE_LABEL: Record<Mode, string> = { single: "Single page", double: "Double page", vertical: "Vertical scroll" };
const FIT_LABEL: Record<Fit, string> = { screen: "Fit screen", width: "Fit width", original: "Original size" };
const MAX_SCALE = 8;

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

// PDF pages are rendered server-side; ask for a width that suits this screen.
const renderWidth = Math.min(3200, Math.max(1000, Math.round((window.screen.width * (window.devicePixelRatio || 1)) / 400) * 400));
// zoomed-in PDF pages (artbooks!) are re-rendered sharper
const ZOOM_WIDTH = 3200;

function fullscreenElement(): Element | null {
  const d = document as Document & { webkitFullscreenElement?: Element };
  return document.fullscreenElement ?? d.webkitFullscreenElement ?? null;
}
const fullscreenSupported = !!(
  document.documentElement.requestFullscreen ||
  (document.documentElement as HTMLElement & { webkitRequestFullscreen?: () => void }).webkitRequestFullscreen
);

/** Files this page reader opens (the next comic preloaded on the server); e-books open in their own reader. */
const PAGE_READER_FILE = /\.(cbz|cbr|cb7|cbt|zip|rar|7z|tar|pdf)$/i;

export default function Reader() {
  const { id } = useParams();
  const comicId = Number(id);
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  // a comic downloaded to this browser is read from there (no server preparation, works offline)
  const [localRec, setLocalRec] = useState<offline.OfflineComic | null | undefined>(undefined);
  useEffect(() => {
    let alive = true;
    setLocalRec(undefined);
    offline
      .get(comicId)
      .then((r) => alive && setLocalRec(r ?? null))
      .catch(() => alive && setLocalRec(null));
    return () => {
      alive = false;
    };
  }, [comicId]);
  const local = !!localRec;
  const { data: comic, error: comicError } = useReaderDetail(comicId);
  // where the reader is: what is saved and when, and the question when another device read on (placeKeeper.ts)
  const { keeper, elsewhere } = useComicPlace(comicId, comic);
  // the file on the server was replaced after the download (other page count): the stored copy is read, say so
  // (offline the details are the stored ones, so this only shows while the server answers)
  const toast = useToast();
  // (a page count check only: a ComicInfo.xml written into the file changes its size, not its pages)
  const serverPages = comic?.page_count;
  useEffect(() => {
    if (!localRec || serverPages === undefined || localRec.id !== comicId) return;
    if (localRec.detail.page_count !== serverPages)
      toast(t("The copy in this browser differs from the file on the server — download it again to read the current version."));
  }, [localRec, serverPages, comicId, toast]);
  const { data: nextComic } = useQuery({
    queryKey: ["next", comicId],
    queryFn: () => api.get<ComicSummary | null>(`/comics/${comicId}/next`).catch(() => null),
    enabled: !!comic,
    networkMode: "always",
  });

  // first open of a big/solid archive extracts it to the cache — show real progress meanwhile
  const { data: prep, error: prepError } = useQuery({
    queryKey: ["prepare", comicId],
    queryFn: () => api.get<{ state: "ready" | "extracting" | "error"; done: number; total: number; unit: string; error?: string }>(
      `/comics/${comicId}/prepare`,
    ),
    refetchInterval: (q) => (q.state.data?.state === "extracting" ? 400 : false),
    enabled: localRec === null, // not downloaded: the server extracts it for reading
  });
  const ready = local || prep?.state === "ready";
  // pages of a downloaded comic: object URLs made on demand around the current page
  const [localUrls, setLocalUrls] = useState<Record<number, string>>({});
  const localUrlsRef = useRef<Record<number, string>>({});
  const wantLocal = useCallback(
    (from: number, to: number) => {
      if (!localRec) return;
      for (let n = Math.max(0, from); n <= Math.min(localRec.pages.length - 1, to); n++) {
        if (localUrlsRef.current[n]) continue;
        const urls = localUrlsRef.current; // replaced when the comic changes: late pages of the old one are dropped
        urls[n] = "pending";
        offline
          .pageBlob(localRec.id, n)
          .then((b) => {
            if (localUrlsRef.current !== urls) return;
            const url = URL.createObjectURL(b);
            urls[n] = url;
            setLocalUrls((m) => ({ ...m, [n]: url }));
          })
          .catch((err: unknown) => {
            if (localUrlsRef.current !== urls) return;
            delete urls[n]; // "Retry" asks for it again
            setPageErrors((e) => ({ ...e, [n]: err instanceof Error ? err.message : "" }));
            setFailedPages((f) => new Set(f).add(n));
          });
      }
    },
    [localRec],
  );
  useEffect(
    () => () => {
      for (const url of Object.values(localUrlsRef.current)) if (url !== "pending") URL.revokeObjectURL(url);
      localUrlsRef.current = {};
      setLocalUrls({}); // the revoked URLs must not reach the next comic's pages
    },
    [comicId],
  );
  const src = (n: number, w = renderWidth) => (local ? localUrls[n] : pageUrl(comic!, n, w) + bust(n));
  const [loadingPages, setLoadingPages] = useState<Set<number>>(new Set());
  const [failedPages, setFailedPages] = useState<Set<number>>(new Set());
  /** why a page could not be read, when it is known: damaged in the file, a damaged download */
  const [pageErrors, setPageErrors] = useState<Record<number, string>>({});
  // bumped per page on "Retry" so the browser requests the image again
  const [retryNonce, setRetryNonce] = useState<Record<number, number>>({});
  const bust = (n: number) => (retryNonce[n] ? `&r=${retryNonce[n]}` : "");

  const landscape = window.innerWidth > window.innerHeight;
  const [mode, setModeState] = useState<Mode>(() => pref<Mode>("rc-reader-mode", landscape ? "double" : "single"));
  const [fit, setFitState] = useState<Fit>(() => pref<Fit>("rc-reader-fit", "screen"));
  const [dir, setDir] = useState<"ltr" | "rtl">("ltr");
  const [page, setPage] = useState<number | null>(null);
  const [ui, setUi] = useState(true);
  const [ended, setEnded] = useState(false);
  const [zoom, setZoom] = useState<Zoom>({ scale: 1, x: 0, y: 0 });
  const [dragX, setDragX] = useState(0);
  const [aspects, setAspects] = useState<Record<number, number>>({});
  const [isFs, setIsFs] = useState(false);
  const [help, setHelp] = useState(false);
  const vScrolled = useRef(false);
  /** vertical mode: the page to hold on the screen while the pictures above it arrive, until the user scrolls */
  const vHold = useRef<number | null>(null);
  /** vertical mode: the user scrolled since the last page counted as read (userScroll.ts) */
  const vByUser = useRef(false);
  const vScroll = useRef(new UserScroll());
  const [vWidth, setVWidth] = useState(() => Number(pref("rc-reader-vwidth", "100")) || 100);
  const resetZoom = useCallback(() => setZoom({ scale: 1, x: 0, y: 0 }), []);

  const setMode = (m: Mode) => {
    setModeState(m);
    savePref("rc-reader-mode", m);
  };
  const setFit = (f: Fit) => {
    setFitState(f);
    savePref("rc-reader-fit", f);
  };

  // --- initial state from the comic --------------------------------------------------
  // (the reset must be declared before the init effect: effects run in order)
  useEffect(() => {
    setPage(null);
    setEnded(false);
    setAspects({});
    setFailedPages(new Set());
    setPageErrors({});
    setRetryNonce({});
    resetZoom();
    vScrolled.current = false;
    vHold.current = null;
    vByUser.current = false;
  }, [comicId, resetZoom]);

  useEffect(() => {
    // waits for the download check: a downloaded comic has as many pages as were stored
    if (!comic || page !== null || localRec === undefined) return;
    setDir(comic.reading_direction);
    const fromUrl = searchParams.get("page");
    const progress = comic.progress; // the newest place known (offline.ts)
    const total = localRec ? localRec.pages.length : comic.page_count;
    const start = fromUrl !== null ? Number(fromUrl) - 1 : progress && resumes(progress, (progress.page + 1) / total) ? progress.page : 0;
    keeper.open(knownPlace(progress));
    setPage(Math.max(0, Math.min(total - 1, start || 0)));
  }, [comic, page, searchParams, localRec, keeper]);
  // from here on moving counts as reading
  const shownAll = !!comic && page !== null && ready;
  useEffect(() => {
    if (shownAll) keeper.reached();
  }, [shownAll, keeper]);

  const moved = useMoved(keeper, "page", "from");

  // show the toolbars briefly when a comic opens, then get out of the way
  useEffect(() => {
    setUi(true);
    const timer = setTimeout(() => setUi(false), 2500);
    return () => clearTimeout(timer);
  }, [comicId]);

  // a downloaded comic is read from the stored copy: its pages, even when the server file has changed since
  const count = localRec ? localRec.pages.length : (comic?.page_count ?? 0);

  // 0.36: past 80 % of this comic the server extracts the next one ahead (once per comic; it gives way to any
  // other extraction, so it never slows this one down), and "Next" opens without the "Preparing" wait
  const preloaded = useRef<number | null>(null);
  useEffect(() => {
    if (!nextComic || page === null || count < 2 || preloaded.current === nextComic.id) return;
    if ((page + 1) / count < 0.8 || !PAGE_READER_FILE.test(nextComic.file_name) || !navigator.onLine) return;
    preloaded.current = nextComic.id;
    api.get(`/comics/${nextComic.id}/prepare?preload=1`).catch(() => undefined);
  }, [nextComic, page, count]);

  // --- spreads (double page mode) ----------------------------------------------------
  const spreads = useMemo(
    () => spreadsOf(count, mode === "double", (n) => (aspects[n] ?? 0.7) > 1),
    [mode, count, aspects],
  );

  const spreadIndex = useMemo(() => {
    if (page === null) return 0;
    const i = spreads.findIndex((s) => s.includes(page));
    return i < 0 ? 0 : i;
  }, [spreads, page]);
  const current = spreads[spreadIndex] ?? [];
  const lastVisible = current.length ? Math.max(...current) : 0;

  // --- progress ----------------------------------------------------------------------
  // (the vertical mode notes its pages where it scrolls, below)
  useEffect(() => {
    if (page !== null && mode !== "vertical") keeper.at({ page: lastVisible });
  }, [page, lastVisible, mode, keeper]);

  // --- navigation --------------------------------------------------------------------
  const topAlign = useRef(true);
  /** shows a page: the user's turn, or the place read on another device */
  const showPage = useCallback(
    (n: number) => {
      setPage(n);
      topAlign.current = true;
      resetZoom();
    },
    [resetZoom],
  );
  const turnTo = useCallback(
    (n: number) => {
      setAim(null);
      moved();
      showPage(n);
      if (mode !== "vertical") return;
      vScrollTo(n);
      keeper.at({ page: n });
    },
    [moved, showPage, mode, keeper],
  );
  // The page the slider, or an arrow key held down in a PDF, points at while it moves. The pages passed are not shown:
  // the server draws a PDF's pages one after another, and the one the user stops at would come last.
  const [aim, setAim] = useState<number | null>(null);
  const turnLatest = useRef(turnTo);
  turnLatest.current = turnTo;
  const settle = useMemo(() => new Settle<number>((n) => turnLatest.current(n), 150), []);
  const aimAt = (n: number) => {
    setAim(n);
    settle.at(n);
  };
  useEffect(() => {
    setAim(null);
    return () => settle.drop();
  }, [comicId, settle]);
  /** one step of a key; false: an ordinary turn of the page */
  const aimOn = (delta: 1 | -1, held: boolean) => {
    if (aim === null && !(held && comic?.file_ext === ".pdf" && !local)) return false;
    const to = spreads[spreads.findIndex((s) => s.includes(aim ?? page ?? 0)) + delta];
    if (to) aimAt(pageOf(to, delta));
    return true;
  };
  const go = useCallback(
    (delta: 1 | -1) => {
      if (page === null) return;
      if (delta > 0 && spreadIndex >= spreads.length - 1) {
        moved();
        keeper.at({ page: count - 1, completed: true }, "now");
        setEnded(true);
        return;
      }
      if (delta < 0 && spreadIndex <= 0) return;
      turnTo(pageOf(spreads[spreadIndex + delta], delta));
    },
    [page, spreadIndex, spreads, count, moved, keeper, turnTo],
  );
  const next = useCallback(() => go(1), [go]);
  const prev = useCallback(() => go(-1), [go]);
  // physical left/right respect the reading direction
  const left = dir === "rtl" ? next : prev;
  const right = dir === "rtl" ? prev : next;

  // downloaded comic: prepare the pages around the current one (and free far ones)
  useEffect(() => {
    if (!local || page === null) return;
    wantLocal(page - 3, page + (mode === "vertical" ? 12 : 6));
    for (const [k, url] of Object.entries(localUrlsRef.current)) {
      const n = Number(k);
      if (url !== "pending" && (n < page - 25 || n > page + 40)) {
        URL.revokeObjectURL(url);
        delete localUrlsRef.current[n];
        setLocalUrls((m) => {
          const next = { ...m };
          delete next[n];
          return next;
        });
      }
    }
  }, [local, page, mode, wantLocal]);

  // preload neighbours, once the reader stays on a page: those of the pages leafed through are not needed
  useEffect(() => {
    if (!comic || mode === "vertical" || local) return;
    const timer = setTimeout(() => {
      for (const s of [spreads[spreadIndex + 1], spreads[spreadIndex + 2], spreads[spreadIndex - 1]]) {
        for (const n of s ?? []) {
          const img = new Image();
          img.src = pageUrl(comic, n, renderWidth);
        }
      }
    }, 250);
    return () => clearTimeout(timer);
  }, [comic, spreads, spreadIndex, mode, local]);

  // --- zoom / pan geometry -----------------------------------------------------------
  const stageRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);

  const clampZoom = useCallback((z: Zoom): Zoom => {
    const stage = stageRef.current;
    const content = contentRef.current;
    if (!stage || !content) return z;
    const scale = Math.max(1, Math.min(MAX_SCALE, z.scale));
    const maxX = Math.max(0, (content.offsetWidth * scale - stage.clientWidth) / 2);
    const maxY = Math.max(0, (content.offsetHeight * scale - stage.clientHeight) / 2);
    return { scale, x: Math.max(-maxX, Math.min(maxX, z.x)), y: Math.max(-maxY, Math.min(maxY, z.y)) };
  }, []);

  const overflow = () => {
    const stage = stageRef.current;
    const content = contentRef.current;
    if (!stage || !content) return { x: false, y: false };
    return {
      x: content.offsetWidth * zoom.scale > stage.clientWidth + 2,
      y: content.offsetHeight * zoom.scale > stage.clientHeight + 2,
    };
  };

  const onImageError = (n: number) => {
    setLoadingPages((s) => {
      const next = new Set(s);
      next.delete(n);
      return next;
    });
    setFailedPages((s) => (s.has(n) ? s : new Set(s).add(n)));
    const urls = localUrlsRef.current; // (replaced when the comic changes)
    const damaged = () => localUrlsRef.current === urls && setPageErrors((e) => ({ ...e, [n]: PAGE_DAMAGED }));
    if (local) damaged(); // what is stored is no picture
    else void pageIsDamaged(pageUrl(comic!, n, renderWidth)).then((yes) => yes && damaged());
  };
  const retryPage = (n: number) => {
    setFailedPages((s) => {
      const next = new Set(s);
      next.delete(n);
      return next;
    });
    setPageErrors(({ [n]: _, ...rest }) => rest);
    if (local) {
      // a stored page: read it out of the download again (there is no image request to repeat)
      wantLocal(n, n);
      return;
    }
    setLoadingPages((s) => new Set(s).add(n));
    setRetryNonce((r) => ({ ...r, [n]: (r[n] ?? 0) + 1 }));
  };
  const pageError = (n: number) =>
    pageErrors[n] === PAGE_DAMAGED ? (
      <span>{t("This page is damaged")}</span>
    ) : (
      <>
        <span>{t("Could not load page {n}", { n: n + 1 })}</span>
        {pageErrors[n] && <span className="small">{t(pageErrors[n])}</span>}
        <button className="btn btn-small" onClick={() => retryPage(n)}>
          {t("Retry")}
        </button>
      </>
    );

  const onImageLoad = (n: number, img: HTMLImageElement) => {
    const ratio = img.naturalWidth / Math.max(1, img.naturalHeight);
    setAspects((a) => (a[n] === ratio ? a : { ...a, [n]: ratio }));
    if (topAlign.current) {
      topAlign.current = false;
      // tall pages (fit to width) start at the top
      setZoom(clampZoom({ scale: 1, x: 0, y: 1e6 }));
    }
  };

  const zoomAt = useCallback(
    (clientX: number, clientY: number, newScale: number, base: Zoom = zoom) => {
      const stage = stageRef.current;
      if (!stage) return;
      const rect = stage.getBoundingClientRect();
      const cx0 = clientX - rect.left - rect.width / 2;
      const cy0 = clientY - rect.top - rect.height / 2;
      const s = Math.max(1, Math.min(MAX_SCALE, newScale));
      setZoom(
        clampZoom({
          scale: s,
          x: cx0 - ((cx0 - base.x) * s) / base.scale,
          y: cy0 - ((cy0 - base.y) * s) / base.scale,
        }),
      );
    },
    [zoom, clampZoom],
  );

  const zoomBy = (factor: number) => {
    const stage = stageRef.current;
    if (!stage) return;
    const r = stage.getBoundingClientRect();
    zoomAt(r.left + r.width / 2, r.top + r.height / 2, zoom.scale * factor);
  };

  // --- pointer gestures --------------------------------------------------------------
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const gesture = useRef<{
    type: "none" | "pan" | "pinch";
    sx: number;
    sy: number;
    t0: number;
    base: Zoom;
    moved: boolean;
    dist: number;
    mx: number;
    my: number;
  }>({ type: "none", sx: 0, sy: 0, t0: 0, base: { scale: 1, x: 0, y: 0 }, moved: false, dist: 1, mx: 0, my: 0 });
  const lastTap = useRef({ t: 0, x: 0, y: 0 });
  const tapTimer = useRef<number | undefined>(undefined);

  const startPan = (x: number, y: number, moved = false) => {
    gesture.current = { ...gesture.current, type: "pan", sx: x, sy: y, t0: Date.now(), base: zoom, moved };
  };

  const onPointerDown = (e: RPointerEvent) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    stageRef.current?.setPointerCapture(e.pointerId);
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pointers.current.size === 1) startPan(e.clientX, e.clientY);
    else if (pointers.current.size === 2) {
      const [a, b] = [...pointers.current.values()];
      gesture.current = {
        ...gesture.current,
        type: "pinch",
        base: zoom,
        moved: true,
        dist: Math.hypot(a.x - b.x, a.y - b.y) || 1,
        mx: (a.x + b.x) / 2,
        my: (a.y + b.y) / 2,
      };
      setDragX(0);
    }
  };

  const onPointerMove = (e: RPointerEvent) => {
    if (!pointers.current.has(e.pointerId)) return;
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    const g = gesture.current;
    if (g.type === "pinch" && pointers.current.size >= 2) {
      const [a, b] = [...pointers.current.values()];
      const d = Math.hypot(a.x - b.x, a.y - b.y);
      const mx = (a.x + b.x) / 2;
      const my = (a.y + b.y) / 2;
      const stage = stageRef.current!.getBoundingClientRect();
      const cx0 = g.mx - stage.left - stage.width / 2;
      const cy0 = g.my - stage.top - stage.height / 2;
      const s = Math.max(1, Math.min(MAX_SCALE, (g.base.scale * d) / g.dist));
      setZoom(
        clampZoom({
          scale: s,
          x: cx0 - ((cx0 - g.base.x) * s) / g.base.scale + (mx - g.mx),
          y: cy0 - ((cy0 - g.base.y) * s) / g.base.scale + (my - g.my),
        }),
      );
    } else if (g.type === "pan") {
      const dx = e.clientX - g.sx;
      const dy = e.clientY - g.sy;
      if (Math.abs(dx) + Math.abs(dy) > 8) g.moved = true;
      const ov = overflow();
      if (zoom.scale > 1.01 || ov.x || ov.y) {
        setZoom(clampZoom({ ...g.base, x: g.base.x + (ov.x || zoom.scale > 1.01 ? dx : 0), y: g.base.y + dy }));
        if (!ov.x && zoom.scale <= 1.01) setDragX(dx * 0.35);
      } else {
        setDragX(dx * 0.35);
      }
    }
  };

  const handleTap = (x: number, y: number) => {
    const stage = stageRef.current!.getBoundingClientRect();
    const rel = (x - stage.left) / stage.width;
    const now = Date.now();
    if (zoom.scale <= 1.01 && rel < 0.3) return left();
    if (zoom.scale <= 1.01 && rel > 0.7) return right();
    if (now - lastTap.current.t < 300 && Math.hypot(x - lastTap.current.x, y - lastTap.current.y) < 40) {
      window.clearTimeout(tapTimer.current);
      lastTap.current.t = 0;
      if (zoom.scale > 1.01) resetZoom();
      else zoomAt(x, y, 2.5);
      return;
    }
    lastTap.current = { t: now, x, y };
    window.clearTimeout(tapTimer.current);
    tapTimer.current = window.setTimeout(() => setUi((v) => !v), 280);
  };

  const onPointerUp = (e: RPointerEvent, cancelled = false) => {
    if (!pointers.current.has(e.pointerId)) return;
    pointers.current.delete(e.pointerId);
    const g = gesture.current;
    if (g.type === "pinch") {
      if (pointers.current.size === 1) {
        const [p] = [...pointers.current.values()];
        startPan(p.x, p.y, true);
      } else {
        g.type = "none";
        if (zoom.scale < 1.05) resetZoom();
      }
      return;
    }
    if (g.type !== "pan" || pointers.current.size > 0) return;
    g.type = "none";
    setDragX(0);
    if (cancelled) return;
    const dx = e.clientX - g.sx;
    const dy = e.clientY - g.sy;
    if (!g.moved && Date.now() - g.t0 < 400) {
      handleTap(e.clientX, e.clientY);
      return;
    }
    const ov = overflow();
    if (zoom.scale <= 1.01 && !ov.x && Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy) * 1.2) {
      if (dx < 0) right();
      else left();
    }
  };

  // wheel: ctrl+wheel / trackpad pinch zooms, otherwise pan or turn pages
  const wheelAcc = useRef({ v: 0, t: 0, cooldown: 0 });
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage || mode === "vertical") return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      if (e.ctrlKey) {
        zoomAt(e.clientX, e.clientY, zoom.scale * Math.exp(-e.deltaY * 0.01));
        return;
      }
      const ov = overflow();
      if (zoom.scale > 1.01 || ov.y || ov.x) {
        setZoom((z) => clampZoom({ ...z, x: z.x - e.deltaX, y: z.y - e.deltaY }));
        return;
      }
      const now = Date.now();
      const acc = wheelAcc.current;
      if (now < acc.cooldown) return;
      if (now - acc.t > 250) acc.v = 0;
      acc.t = now;
      acc.v += e.deltaY + e.deltaX;
      if (Math.abs(acc.v) > 120) {
        if (acc.v > 0) next();
        else prev();
        acc.v = 0;
        acc.cooldown = now + 350;
      }
    };
    stage.addEventListener("wheel", onWheel, { passive: false });
    return () => stage.removeEventListener("wheel", onWheel);
  });

  // --- keyboard ----------------------------------------------------------------------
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

  const buttonKeys = useRef(new ButtonKeys());
  useEffect(() => {
    const onClick = (e: MouseEvent) => buttonKeys.current.click(e);
    window.addEventListener("click", onClick, true);
    return () => window.removeEventListener("click", onClick, true);
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLSelectElement) return;
      if (buttonKeys.current.presses(e) || browserKey(e)) return;
      if (e.key === "?") {
        e.preventDefault();
        setHelp((v) => !v);
        return;
      }
      if (help) {
        if (e.key === "Escape") setHelp(false);
        return;
      }
      if (mode === "vertical" && ["ArrowUp", "ArrowDown", " ", "PageUp", "PageDown"].includes(e.key)) return;
      switch (e.key) {
        case "ArrowRight":
          if (!aimOn(dir === "rtl" ? -1 : 1, e.repeat)) right();
          break;
        case "ArrowLeft":
          if (!aimOn(dir === "rtl" ? 1 : -1, e.repeat)) left();
          break;
        case " ":
        case "PageDown":
        case "ArrowDown":
          e.preventDefault();
          if (!aimOn(1, e.repeat)) next();
          break;
        case "PageUp":
        case "ArrowUp":
          e.preventDefault();
          if (!aimOn(-1, e.repeat)) prev();
          break;
        case "Home":
          turnTo(0);
          break;
        case "End":
          turnTo(count - 1);
          break;
        case "f":
          toggleFullscreen();
          break;
        case "+":
        case "=":
          zoomBy(1.25);
          break;
        case "-":
          zoomBy(0.8);
          break;
        case "0":
          resetZoom();
          break;
        case "Escape":
          if (!fullscreenElement()) navigate(`/comic/${comicId}`);
          break;
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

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

  // re-clamp after layout changes (rotation, fit change)
  useEffect(() => {
    const onResize = () => setZoom((z) => clampZoom(z));
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, [clampZoom]);
  useEffect(() => {
    topAlign.current = true;
    resetZoom();
  }, [fit, mode, resetZoom]);

  // --- vertical (continuous) mode ------------------------------------------------------
  const vRef = useRef<HTMLDivElement>(null);
  const vScrollTo = (n: number) => {
    vHold.current = n;
    vRef.current?.querySelector<HTMLElement>(`[data-page="${n}"]`)?.scrollIntoView();
  };
  /** the place in vertical mode: the page in the middle, or the end once it was reached */
  const vPlace = (n: number) => {
    const root = vRef.current;
    const atEnd = !!root && root.scrollTop + root.clientHeight >= root.scrollHeight - 4;
    return atEnd ? { page: count - 1, completed: true } : { page: n };
  };
  useEffect(() => {
    // (not before `ready`: the "Preparing" card stands where the pages will be)
    if (mode !== "vertical" || !ready || !vRef.current || page === null) return;
    const root = vRef.current;
    if (!vScrolled.current) {
      vScrolled.current = true;
      vScrollTo(page);
    }
    const io = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) setPage(Number((entry.target as HTMLElement).dataset.page));
        }
      },
      { root, rootMargin: "-50% 0px -50% 0px" },
    );
    root.querySelectorAll("[data-page]").forEach((el) => io.observe(el));
    return () => io.disconnect();
  }, [mode, count, page === null, ready]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (mode !== "vertical") {
      vScrolled.current = false;
      vHold.current = null;
    }
  }, [mode]);
  // the pictures above the start page arrive with other heights than their boxes had
  useEffect(() => {
    if (mode === "vertical" && vHold.current !== null) vScrollTo(vHold.current);
  }, [aspects, mode]);
  // only what the user scrolled to counts as read (userScroll.ts)
  useEffect(() => {
    const root = vRef.current;
    if (mode !== "vertical" || !ready || !root) return;
    const onScroll = () => {
      vHold.current = null;
      vByUser.current = true;
      moved();
      const at = vPlace(0);
      if (at.completed) keeper.at(at, "now");
    };
    // everything fits on the screen: there is nothing to scroll, trying to is the end
    const onTry = () => {
      if (root.scrollHeight <= root.clientHeight + 4) onScroll();
    };
    return watchUserScroll(root, vScroll.current, onScroll, onTry);
  }, [mode, count, page === null, ready, moved, keeper]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (mode !== "vertical" || page === null || !vByUser.current) return;
    vByUser.current = false;
    keeper.at(vPlace(page));
  }, [page, mode, keeper]); // eslint-disable-line react-hooks/exhaustive-deps

  const goElsewhere = () => {
    const there = keeper.goThere();
    if (!there) return;
    showPage(Math.min(there.page, count - 1));
    if (mode === "vertical") vScrollTo(Math.min(there.page, count - 1));
  };

  // --- render --------------------------------------------------------------------------
  if (!comic || page === null || !ready) {
    const fraction = prep && prep.total ? prep.done / prep.total : null;
    const failed = comicError ?? prepError;
    const loadError = prep?.state === "error" ? serverText(prep.error ?? "") : failed ? (failed instanceof ApiError ? failed.message : t("Error")) : null;
    return (
      <div className="reader reader-loading">
        <div className="prepare-card">
          <div className="strong">{comic ? comicTitle(comic) : loadError ? t("Cannot open the comic") : t("Loading…")}</div>
          {loadError ? (
            <div className="warn-text small">{comic ? `${t("Cannot open the comic")}: ${loadError}` : loadError}</div>
          ) : (
            <>
              <div className="small muted">
                {prep?.state === "extracting"
                  ? prep.unit === "bytes"
                    ? t("Preparing for reading… {p}%", { p: Math.round((fraction ?? 0) * 100) })
                    : t("Preparing for reading… {done}/{total} pages", { done: prep.done, total: prep.total })
                  : t("Loading…")}
              </div>
              <ProgressBar value={prep?.state === "extracting" ? fraction : null} />
            </>
          )}
          <button className="btn btn-small" onClick={() => navigate(comic ? `/comic/${comic.id}` : "/")}>
            {t("Back")}
          </button>
        </div>
      </div>
    );
  }

  const shown = dir === "rtl" ? [...current].reverse() : current;
  const pageLabel = aim !== null ? `${aim + 1}` : current.length > 1 ? `${Math.min(...current) + 1}–${Math.max(...current) + 1}` : `${page + 1}`;
  const nextModes: Record<Mode, Mode> = { single: "double", double: "vertical", vertical: "single" };
  const nextFits: Record<Fit, Fit> = { screen: "width", width: "original", original: "screen" };
  const ModeIcon = mode === "single" ? RectangleVertical : mode === "double" ? Columns2 : GalleryVertical;

  return (
    <div className={cx("reader", `fit-${fit}`, `mode-${mode}`, ui && "ui-on")}>
      {mode === "vertical" ? (
        <div className="v-scroll" ref={vRef} onClick={() => setUi((v) => !v)}>
          <div className="v-column" style={{ width: `min(${vWidth}vw, ${vWidth * 9}px)` }}>
            {Array.from({ length: count }, (_, n) => (
              <Fragment key={n}>
                <img
                  data-page={n}
                  src={src(n)}
                  alt={t("Page {n}", { n: n + 1 })}
                  loading={Math.abs(n - page) < 3 ? "eager" : "lazy"}
                  // a page keeps its box while its picture is let go: a browser that does not hold the scroll place
                  // itself would run on through the shrinking pages
                  style={aspects[n] ? { aspectRatio: aspects[n] } : { minHeight: "60vh" }}
                  onLoad={(e) => onImageLoad(n, e.currentTarget)}
                  onError={() => onImageError(n)}
                  draggable={false}
                />
                {failedPages.has(n) && (
                  <div className="page-error static" onClick={(e) => e.stopPropagation()}>
                    {pageError(n)}
                  </div>
                )}
              </Fragment>
            ))}
            {nextComic && (
              <Link className="btn btn-primary v-next" to={`/read/${nextComic.id}`}>
                <BookOpen size={16} /> {t("Next")}: {comicTitle(nextComic)}
              </Link>
            )}
          </div>
        </div>
      ) : (
        <div
          className="stage"
          ref={stageRef}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={(e) => onPointerUp(e)}
          onPointerCancel={(e) => onPointerUp(e, true)}
        >
          <div
            className={cx("spread", `n${shown.length}`)}
            ref={contentRef}
            style={{
              transform: `translate3d(${zoom.x + dragX}px, ${zoom.y}px, 0) scale(${zoom.scale})`,
              transition: gesture.current.type === "none" ? "transform 0.18s ease-out" : "none",
            }}
          >
            {shown.map((n) => (
              <img
                key={`${comic.id}-${n}`}
                src={src(n, comic.file_ext === ".pdf" && zoom.scale > 1.4 ? ZOOM_WIDTH : renderWidth)}
                alt={t("Page {n}", { n: n + 1 })}
                draggable={false}
                onLoad={(e) => {
                  setLoadingPages((s) => {
                    const next = new Set(s);
                    next.delete(n);
                    return next;
                  });
                  onImageLoad(n, e.currentTarget);
                }}
                onError={() => onImageError(n)}
                ref={(img) => {
                  if (img && !img.complete && !loadingPages.has(n)) setLoadingPages((s) => new Set(s).add(n));
                }}
              />
            ))}
          </div>
          {shown.some((n) => loadingPages.has(n)) && (
            <div className="page-loading-indicator">
              <ProgressBar />
            </div>
          )}
          {/* stop the pointer events here so the stage does not capture them and swallow the click */}
          {shown
            .filter((n) => failedPages.has(n))
            .map((n) => (
              <div key={n} className="page-error" onPointerDown={(e) => e.stopPropagation()}>
                {pageError(n)}
              </div>
            ))}
        </div>
      )}

      <div className="reader-top">
        <button className="icon-btn" onClick={() => navigate(`/comic/${comic.id}`)} aria-label={t("Back")}>
          <ArrowLeft size={22} />
        </button>
        <div className="reader-title">
          <div className="clamp-2 strong" title={comicTitle(comic)}>{comicTitle(comic)}</div>
          {comic.title && <div className="ellipsis small muted">{comic.title}</div>}
        </div>
        <button className="icon-btn" title={t(MODE_LABEL[nextModes[mode]])} aria-label={t(MODE_LABEL[mode])} onClick={() => setMode(nextModes[mode])}>
          <ModeIcon size={20} />
        </button>
        {mode !== "vertical" ? (
          <button className="icon-btn label-btn" title={t(FIT_LABEL[fit])} onClick={() => setFit(nextFits[fit])}>
            {fit === "screen" ? t("Screen") : fit === "width" ? t("Width") : "1:1"}
          </button>
        ) : (
          <>
            <button className="icon-btn" aria-label={t("Narrower")} onClick={() => { const v = Math.max(30, vWidth - 10); setVWidth(v); savePref("rc-reader-vwidth", String(v)); }}>
              <ZoomOut size={20} />
            </button>
            <button className="icon-btn" aria-label={t("Wider")} onClick={() => { const v = Math.min(100, vWidth + 10); setVWidth(v); savePref("rc-reader-vwidth", String(v)); }}>
              <ZoomIn size={20} />
            </button>
          </>
        )}
        <button
          className={cx("icon-btn label-btn", dir === "rtl" && "active")}
          title={dir === "rtl" ? t("Right to left (manga)") : t("Left to right (comics)")}
          onClick={() => setDir(dir === "rtl" ? "ltr" : "rtl")}
        >
          <ArrowLeftRight size={16} /> {dir.toUpperCase()}
        </button>
        {fullscreenSupported && (
          <button className="icon-btn" aria-label={t("Fullscreen")} onClick={toggleFullscreen}>
            {isFs ? <Minimize size={20} /> : <Maximize size={20} />}
          </button>
        )}
        <button className={cx("icon-btn", help && "active")} title={t("Keyboard shortcuts")} aria-label={t("Keyboard shortcuts")} onClick={() => setHelp((v) => !v)}>
          <CircleQuestionMark size={20} />
        </button>
      </div>

      {help && <ShortcutsOverlay onClose={() => setHelp(false)} />}

      {elsewhere && (
        <ElsewhereNote text={t("You read on to page {n} on another device", { n: elsewhere.page + 1 })}
                       onGo={goElsewhere} onStay={() => keeper.stay()} />
      )}

      {mode !== "vertical" && (
        <div className="reader-bottom">
          <span className="small mono">{pageLabel}</span>
          <input
            type="range"
            min={0}
            max={count - 1}
            value={aim ?? page}
            dir={dir}
            onChange={(e) => aimAt(Number(e.target.value))}
            aria-label={t("Page")}
          />
          <span className="small mono">{count}</span>
          <button className="icon-btn" aria-label={t("Zoom out")} onClick={() => zoomBy(0.8)} disabled={zoom.scale <= 1}>
            <ZoomOut size={18} />
          </button>
          <button className="icon-btn" aria-label={t("Zoom in")} onClick={() => zoomBy(1.25)}>
            <ZoomIn size={18} />
          </button>
        </div>
      )}

      {ended && (
        <div className="reader-end" onClick={() => setEnded(false)}>
          <div className="reader-end-card" onClick={(e) => e.stopPropagation()}>
            <div className="eyebrow">{t("The end")}</div>
            <h2>{comicTitle(comic)}</h2>
            {nextComic ? (
              <>
                <p className="muted">{t("Next in the series")}:</p>
                <Link to={`/read/${nextComic.id}`} className="next-up">
                  <img key={nextComic.cover_url} src={nextComic.cover_url} alt="" onError={hideBrokenImage} />
                  <div>
                    <div className="strong">{comicTitle(nextComic)}</div>
                    {nextComic.title && <div className="muted small">{nextComic.title}</div>}
                  </div>
                </Link>
                <Link to={`/read/${nextComic.id}`} className="btn btn-primary btn-block">
                  <BookOpen size={16} /> {t("Read next")}
                </Link>
              </>
            ) : (
              <p className="muted">{t("This is the last item in the series.")}</p>
            )}
            <div className="row gap">
              <button className="btn grow" onClick={() => setEnded(false)}>
                {t("Stay")}
              </button>
              <Link className="btn grow" to={comic.series_id ? `/series/${comic.series_id}` : `/comic/${comic.id}`}>
                {t("Go to series")}
              </Link>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

const KEYS: [string, string][] = [
  ["← →", "Previous / next page (follows the reading direction)"],
  ["Space · PageDown · ↓", "Next page"],
  ["PageUp · ↑", "Previous page"],
  ["Home · End", "First / last page"],
  ["f", "Fullscreen"],
  ["+ · −", "Zoom in / out"],
  ["0", "Reset zoom"],
  ["?", "Show or hide this help"],
  ["Esc", "Back to the comic page"],
];

const GESTURES: [string, string][] = [
  ["Tap left / right edge", "Previous / next page"],
  ["Tap the centre", "Show or hide the toolbars"],
  ["Double tap", "Zoom in / out"],
  ["Pinch", "Zoom"],
  ["Swipe", "Turn the page"],
  ["Mouse wheel", "Turn the page; Ctrl + wheel zooms"],
];

/** "?" overlay: every key and gesture the reader understands. */
function ShortcutsOverlay({ onClose }: { onClose: () => void }) {
  return (
    <div className="reader-help" onClick={onClose} onPointerDown={(e) => e.stopPropagation()}>
      <div className="reader-help-card" role="dialog" aria-label={t("Keyboard shortcuts")} onClick={(e) => e.stopPropagation()}>
        <div className="row center-v">
          <h2 className="grow">{t("Keyboard shortcuts")}</h2>
          <button className="icon-btn" onClick={onClose} aria-label={t("Close")}>
            <X size={20} />
          </button>
        </div>
        <div className="reader-help-cols">
          <div>
            <div className="eyebrow">{t("Keyboard")}</div>
            <dl className="shortcut-list">
              {KEYS.map(([key, text]) => (
                <div key={key}>
                  <dt>
                    <kbd>{key}</kbd>
                  </dt>
                  <dd>{t(text)}</dd>
                </div>
              ))}
            </dl>
          </div>
          <div>
            <div className="eyebrow">{t("Touch and mouse")}</div>
            <dl className="shortcut-list">
              {GESTURES.map(([key, text]) => (
                <div key={key}>
                  <dt>
                    <kbd>{t(key)}</kbd>
                  </dt>
                  <dd>{t(text)}</dd>
                </div>
              ))}
            </dl>
          </div>
        </div>
        <div className="muted small">{t("Press ? or Esc to close.")}</div>
      </div>
    </div>
  );
}
