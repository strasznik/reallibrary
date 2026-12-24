// The in-app tour: a few cards pointing at the real UI (elements marked data-tour="..."), with Next / Back / Skip,
// Esc to close. It starts by itself once after the setup wizard when the administrator chose it there (the server
// says so: /auth/status tour_pending), and any time from the "?" button in the menu or from My account. The pure
// part (which element, where the card goes) is tour.ts.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router";
import { api, type AuthStatus, type Library } from "../api";
import { useUser } from "../App";
import { t } from "../i18n";
import { doneKey, offScreenVertically, placeCard, position, resolve, spotlight, type Placement, type Rect, type TourStep } from "../tour";

const START_EVENT = "rl-tour-start";

/** opens the tour (from any page; it moves to Home first) */
export function startTour(): void {
  window.dispatchEvent(new Event(START_EVENT));
}

const STEPS: TourStep[] = [
  { id: "welcome", targets: [] },
  { id: "home", targets: ["nav-home", "menu"] },
  { id: "libraries", targets: ["nav-library", "menu"] },
  { id: "search", targets: ["search"] },
  { id: "item", targets: ["recent"], centeredFallback: true },
  { id: "dump", targets: ["nav-dump", "menu"] },
  { id: "admin", targets: ["nav-admin", "menu"] },
  { id: "again", targets: ["tour-help", "menu"] },
];

function texts(id: string, ctx: { libraries: string; dump: string | null }): { title: string; text: string } {
  switch (id) {
    case "welcome":
      return { title: t("Welcome to RealLibrary"), text: t("A short tour: where your things are, how to add files and where to find the settings. Next and Back move, Esc closes.") };
    case "home":
      return { title: t("Home"), text: t("Home shows what you are reading now, what was added lately and what comes next.") };
    case "libraries":
      return {
        title: t("Your libraries"),
        text: ctx.libraries
          ? t("Each kind of file has a library of its own: {names}. Open one to browse its series and authors.", { names: ctx.libraries })
          : t("Each kind of file has a library of its own. Open one to browse its series and authors."),
      };
    case "search":
      return { title: t("Search"), text: t("Search titles, series and authors in every library at once.") };
    case "item":
      return { title: t("Details and the reader"), text: t("Click a cover to see its details: the series, the authors, the files. “Start reading” (or Play) opens the reader, which remembers where you stopped.") };
    case "dump":
      return {
        title: t("Adding files: the Dump"),
        text: ctx.dump
          ? t("New files go into the Dump: upload or drop them on the Dump page, or copy them into the folder {path}. The app proposes where each one belongs; when you accept, it moves the file into the right library.", { path: ctx.dump })
          : t("New files go into the Dump: upload or drop them on the Dump page, or copy them into the Dump folder. The app proposes where each one belongs; when you accept, it moves the file into the right library."),
      };
    case "admin":
      return { title: t("Admin panel"), text: t("Libraries, settings, users, backups, the app's log and updates are in the admin panel.") };
    default:
      return { title: t("That's it"), text: t("You can start this tour again any time with this button, or from My account.") };
  }
}

const rectOf = (name: string): Rect | null => {
  const el = document.querySelector(`[data-tour="${name}"]`);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return { left: r.left, top: r.top, width: r.width, height: r.height };
};

const viewport = () => ({ width: window.innerWidth, height: window.innerHeight });

function remember(userId: number, how: "done" | "skipped") {
  try {
    localStorage.setItem(doneKey(userId), how);
  } catch {
    /* storage unavailable: the server's flag is what starts the tour by itself */
  }
}

export default function Tour({ libraries }: { libraries?: Library[] }) {
  const user = useUser();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const { data: status } = useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status"), staleTime: 60_000 });
  const [open, setOpen] = useState(false);
  const [index, setIndex] = useState(0);
  const [target, setTarget] = useState<string | null>(null);
  const [box, setBox] = useState<{ spot: Rect | null; card: Placement } | null>(null);
  const card = useRef<HTMLDivElement>(null);
  const autoStarted = useRef(false);

  const begin = useCallback(() => {
    if (location.pathname !== "/") navigate("/");
    setIndex(-1); // resolved after Home has rendered (below)
    setOpen(true);
  }, [location.pathname, navigate]);

  useEffect(() => {
    const onStart = () => begin();
    window.addEventListener(START_EVENT, onStart);
    return () => window.removeEventListener(START_EVENT, onStart);
  }, [begin]);

  // chosen in the setup wizard: once, when the app opens
  useEffect(() => {
    if (status?.tour_pending && !autoStarted.current) {
      autoStarted.current = true;
      begin();
    }
  }, [status?.tour_pending, begin]);

  const close = useCallback(
    async (how: "done" | "skipped") => {
      setOpen(false);
      setBox(null);
      remember(user.id, how);
      if (status?.tour_pending) {
        qc.setQueryData<AuthStatus>(["auth"], (old) => old && { ...old, tour_pending: false });
        try {
          await api.post("/auth/tour/done");
        } catch {
          qc.invalidateQueries({ queryKey: ["auth"] });
        }
      }
    },
    [user.id, status?.tour_pending, qc],
  );

  const go = useCallback(
    (from: number, dir: 1 | -1) => {
      const found = resolve(STEPS, from, dir, rectOf, viewport());
      if (!found) {
        if (dir === 1) void close("done");
        return;
      }
      setIndex(found.index);
      setTarget(found.target);
    },
    [close],
  );

  // the first step, once the page under the tour is there (a moment after the move to Home)
  useEffect(() => {
    if (!open || index !== -1 || location.pathname !== "/") return;
    const timer = window.setTimeout(() => go(0, 1), 150);
    return () => window.clearTimeout(timer);
  }, [open, index, location.pathname, go]);

  // place the highlight and the card; again on resize and scroll (the target is found again each time)
  const place = useCallback(() => {
    if (!open || index < 0) return;
    const vp = viewport();
    const rect = target ? rectOf(target) : null;
    const size = { width: 360, height: card.current?.offsetHeight ?? 180 };
    setBox({ spot: rect ? spotlight(rect, vp) : null, card: placeCard(rect, size, vp) });
  }, [open, index, target]);

  useLayoutEffect(() => {
    if (!open || index < 0) return;
    if (target) {
      const rect = rectOf(target);
      if (rect && offScreenVertically(rect, viewport()))
        document.querySelector(`[data-tour="${target}"]`)?.scrollIntoView({ block: "center" });
    }
    place();
    // the card's real height is known after the first paint
    const frame = window.requestAnimationFrame(place);
    return () => window.cancelAnimationFrame(frame);
  }, [open, index, target, place]);

  useEffect(() => {
    if (!open) return;
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => {
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", place, true);
    };
  }, [open, place]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        void close("skipped");
      } else if (e.key === "ArrowRight") go(index + 1, 1);
      else if (e.key === "ArrowLeft") go(index - 1, -1);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, index, go, close]);

  const placed = !!box;
  useEffect(() => {
    if (open && index >= 0 && placed) card.current?.focus();
  }, [open, index, placed]);

  if (!open || index < 0 || !box) return open ? <div className="tour-layer" aria-hidden /> : null;
  const regular = (libraries ?? []).filter((l) => !l.is_dump);
  const dump = (libraries ?? []).find((l) => l.is_dump)?.path ?? null;
  const { title, text } = texts(STEPS[index].id, { libraries: regular.map((l) => l.name).join(", "), dump });
  const vp = viewport();
  const first = resolve(STEPS, index - 1, -1, rectOf, vp) === null;
  const last = resolve(STEPS, index + 1, 1, rectOf, vp) === null;
  const at = position(STEPS, index, rectOf, vp);

  return (
    <div className="tour-layer" data-step={STEPS[index].id}>
      {box.spot ? (
        <div className="tour-spot" style={{ left: box.spot.left, top: box.spot.top, width: box.spot.width, height: box.spot.height }} />
      ) : (
        <div className="tour-dim" />
      )}
      <div
        ref={card}
        className={`tour-card tour-${box.card.mode}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="tour-title"
        aria-describedby="tour-text"
        tabIndex={-1}
        style={{ left: box.card.left, top: box.card.top, width: box.card.width }}
      >
        <div className="muted small">{t("Step {n} of {total}", { n: at.n, total: at.of })}</div>
        <h2 id="tour-title">{title}</h2>
        <p id="tour-text">{text}</p>
        <div className="tour-nav">
          {!last && (
            <button type="button" className="btn btn-ghost btn-small" onClick={() => void close("skipped")}>
              {t("Skip the tour")}
            </button>
          )}
          <span className="grow" />
          {!first && (
            <button type="button" className="btn btn-small" onClick={() => go(index - 1, -1)}>
              {t("Back")}
            </button>
          )}
          <button type="button" className="btn btn-primary btn-small" onClick={() => (last ? void close("done") : go(index + 1, 1))} data-tour-next>
            {last ? t("Done") : t("Next step")}
          </button>
        </div>
      </div>
    </div>
  );
}
