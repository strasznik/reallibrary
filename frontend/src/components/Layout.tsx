import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Copy,
  HardDriveDownload,
  House,
  Inbox,
  ListOrdered,
  LogOut,
  Menu,
  Monitor,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  Sun,
  Tags,
  NotebookPen,
  Trash2,
  UserRound,
  X,
  Map as MapIcon,
  FileWarning,
  BookMarked,
  CircleHelp,
  ListChecks,
} from "lucide-react";
import { lazy, Suspense, useEffect, useRef, useState, type ReactNode } from "react";
import { NavLink, Outlet, useLocation } from "react-router";
import ChunkErrorBoundary from "./ChunkErrorBoundary";
import { api, type AuthStatus, type Badges, type Job, type Library } from "../api";
import { PageLoading, useUser } from "../App";
import { useLang } from "../i18n";
import { useTheme, type ThemeChoice } from "../theme";
import { cx } from "../util";
import { refreshAfterJobs } from "../jobRefresh";
import { DATA_CHANGED_EVENT, refreshAfterDataChange } from "../dataVersion";
import AppFooter from "./AppFooter";
import JobsDock from "./JobsDock";
import RestoreNotice from "./RestoreNotice";
import ServiceAlerts from "./ServiceAlerts";
import LibraryIcon from "./LibraryIcon";
import { TopProgress } from "./Progress";
import { useRun } from "./Toast";
import { t } from "../i18n";
import { chunk } from "../chunkReload";
import { opensPalette } from "../settingsPalette";
import { noticeHidden, withHiddenList, withNoticeHidden, type NoticeId } from "../notices";
import Tour, { startTour } from "./Tour";
import WhatsNew from "./WhatsNew";

const SettingsPalette = lazy(() => chunk(import("./SettingsPalette")));

const THEME_NEXT: Record<ThemeChoice, ThemeChoice> = { system: "light", light: "dark", dark: "system" };
const THEME_LABEL: Record<ThemeChoice, string> = { system: "Theme: system", light: "Theme: light", dark: "Theme: dark" };

export default function Layout() {
  const user = useUser();
  const qc = useQueryClient();
  const location = useLocation();
  const [open, setOpen] = useState(false);
  // desktop: the sidebar can shrink to icons only (remembered in this browser)
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem("rc-sidebar") === "icons";
    } catch {
      return false;
    }
  });
  const toggleSidebar = () => {
    setCollapsed((v) => {
      try {
        localStorage.setItem("rc-sidebar", v ? "full" : "icons");
      } catch {
        /* private mode: just not remembered */
      }
      return !v;
    });
  };
  const [theme, setTheme] = useTheme();
  const [lang, setLang] = useLang();
  const run = useRun();

  useEffect(() => setOpen(false), [location.pathname, location.search]);

  // administrators: Ctrl+K / Cmd+K, or "/" outside a text field, opens the settings search from any page (the readers
  // are outside this layout and keep their own keys)
  const [palette, setPalette] = useState(false);
  const paletteOpen = useRef(false);
  paletteOpen.current = palette;
  useEffect(() => {
    if (!user.is_admin) return;
    const onKey = (e: KeyboardEvent) => {
      if (paletteOpen.current) {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") e.preventDefault(); // already open
        return;
      }
      const dialogOpen = !!document.querySelector(".modal-backdrop, .zoom-backdrop, .tour-layer");
      if (!opensPalette(e, e.target as HTMLElement | null, dialogOpen)) return;
      e.preventDefault();
      setOpen(false);
      setPalette(true);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [user.is_admin]);

  const { data: libraries } = useQuery({ queryKey: ["libraries"], queryFn: () => api.get<Library[]>("/libraries") });
  const { data: dumpCount } = useQuery({
    queryKey: ["dump-count"],
    queryFn: () => api.get<{ count: number }>("/dump/count"),
    enabled: user.is_admin,
    refetchInterval: 30_000,
  });
  // 0.36: one poll of SQL counts for the sidebar (was the whole duplicates list, tag suggestions and trash summary)
  const { data: badges } = useQuery({
    queryKey: ["badges"],
    queryFn: () => api.get<Badges>("/admin/badges"),
    enabled: user.is_admin,
    refetchInterval: 60_000,
  });
  const { data: activeJobs } = useQuery({
    queryKey: ["jobs-active"],
    queryFn: () => api.get<Job[]>("/jobs/active"),
    // no interval here: JobsDock polls this same query, a second timer would only double the requests
  });

  // 1.7: an AI client changed items, tags, lists or reading state (MCP): refresh what it can have changed
  useEffect(() => {
    const onChange = () => refreshAfterDataChange(qc);
    window.addEventListener(DATA_CHANGED_EVENT, onChange);
    return () => window.removeEventListener(DATA_CHANGED_EVENT, onChange);
  }, [qc]);

  // When background work finishes, refresh what the user is looking at: 0.36, only what the job types that ran
  // can have changed (jobRefresh.ts), not every query on the screen
  const ranTypes = useRef(new Set<string>());
  useEffect(() => {
    const busy = (activeJobs?.length ?? 0) > 0;
    (activeJobs ?? []).forEach((j) => ranTypes.current.add(j.type));
    if (!busy && ranTypes.current.size > 0) {
      refreshAfterJobs(qc, ranTypes.current);
      ranTypes.current = new Set();
    }
  }, [activeJobs, qc]);

  const logout = async () => {
    if (!(await run(() => api.post("/auth/logout")))) return;
    qc.clear();
    window.location.href = "/login";
  };

  const ThemeIcon = theme === "dark" ? Moon : theme === "light" ? Sun : Monitor;
  const regular = (libraries ?? []).filter((l) => !l.is_dump);

  return (
    <div className={cx("shell", collapsed && "collapsed")}>
      <header className="topbar">
        <button className="icon-btn" aria-label={t("Menu")} onClick={() => setOpen(true)} data-tour="menu">
          <Menu size={22} />
        </button>
        <NavLink to="/" className="brand">
          <img className="brand-logo" src="/logo-96.png" alt="" width={32} height={32} />
          RealLibrary
        </NavLink>
        <button className="icon-btn" aria-label={t(THEME_LABEL[theme])} title={t(THEME_LABEL[theme])} onClick={() => setTheme(THEME_NEXT[theme])}>
          <ThemeIcon size={20} />
        </button>
      </header>

      {open && <div className="scrim" onClick={() => setOpen(false)} />}
      <aside className={cx("sidebar", open && "open")}>
        <div className="sidebar-head">
          <NavLink to="/" className="brand">
            <img className="brand-logo" src="/icon-192.png" alt="" width={64} height={64} />
            <span className="nav-text">RealLibrary</span>
          </NavLink>
          <button className="icon-btn only-mobile" aria-label={t("Close menu")} onClick={() => setOpen(false)}>
            <X size={20} />
          </button>
          <button
            className="icon-btn only-desktop sidebar-toggle"
            onClick={toggleSidebar}
            title={collapsed ? t("Expand the sidebar") : t("Collapse the sidebar to icons")}
            aria-label={collapsed ? t("Expand the sidebar") : t("Collapse the sidebar to icons")}
            aria-expanded={!collapsed}
          >
            {collapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}
          </button>
        </div>
        <nav className="nav">
          <NavLink to="/" end title={t("Home")} data-tour="nav-home">
            <House size={18} /> <span className="nav-text">{t("Home")}</span>
          </NavLink>
          <div className="nav-label">{t("Libraries")}</div>
          {regular.map((lib, i) => (
            <NavLink key={lib.id} to={`/library/${lib.id}`} title={lib.name} data-tour={i === 0 ? "nav-library" : undefined}>
              <LibraryIcon kind={lib.kind} size={18} />
              <span className="grow nav-text">{lib.name}</span>
              <span className="nav-count">{lib.comic_count}</span>
            </NavLink>
          ))}
          <NavLink to="/arcs" title={t("Reading lists")}>
            <ListOrdered size={18} />
            <span className="grow nav-text">{t("Reading lists")}</span>
          </NavLink>
          <NavLink to="/plans" title={t("Reading plans")}>
            <MapIcon size={18} />
            <span className="grow nav-text">{t("Reading plans")}</span>
          </NavLink>
          <NavLink to="/reading" title={t("My reading")}>
            <BookMarked size={18} />
            <span className="grow nav-text">{t("My reading")}</span>
          </NavLink>
          <NavLink to="/lists" title={t("Queue and favourites")}>
            <ListChecks size={18} />
            <span className="grow nav-text">{t("Queue and favourites")}</span>
          </NavLink>
          <NavLink to="/offline" title={t("Downloaded")}>
            <HardDriveDownload size={18} />
            <span className="grow nav-text">{t("Downloaded")}</span>
          </NavLink>
          <NavLink to="/tags" title={t("Tags")}>
            <Tags size={18} />
            <span className="grow nav-text">{t("Tags")}</span>
            {!!badges?.tag_suggestions && <span className="badge-dot">{badges.tag_suggestions}</span>}
          </NavLink>
          {user.is_admin && (
            <>
              <div className="nav-label">{t("Organize")}</div>
              {/* every library in place: no Dump to show (Admin -> Libraries can add one) */}
              {!(libraries && !libraries.some((l) => l.is_dump)) && (
                <NavLink to="/dump" title="Dump" data-tour="nav-dump">
                  <Inbox size={18} />
                  <span className="grow nav-text">Dump</span>
                  {!!dumpCount?.count && <span className="badge-dot">{dumpCount.count}</span>}
                </NavLink>
              )}
              <NavLink to="/duplicates" title={t("Duplicates")}>
                <Copy size={18} />
                <span className="grow nav-text">{t("Duplicates")}</span>
                {!!badges?.duplicates && <span className="badge-dot warn">{badges.duplicates}</span>}
              </NavLink>
              <NavLink to="/trash" title={t("Trash")}>
                <Trash2 size={18} />
                <span className="grow nav-text">{t("Trash")}</span>
                {!!badges?.trash && <span className="nav-count">{badges.trash}</span>}
              </NavLink>
              <NavLink to="/notes" title={t("My notes")}>
                <NotebookPen size={18} />
                <span className="grow nav-text">{t("My notes")}</span>
              </NavLink>
              {!!badges?.unreadable && (
                <NavLink to="/admin/diagnostics#unreadable" title={t("Unreadable files")} end>
                  <FileWarning size={18} />
                  <span className="grow nav-text">{t("Unreadable files")}</span>
                  <span className="badge-dot warn">{badges.unreadable}</span>
                </NavLink>
              )}
              <NavLink to="/admin" title={t("Admin panel")} data-tour="nav-admin">
                <Settings size={18} /> <span className="grow nav-text">{t("Admin panel")}</span>
                <AdminBadge />
              </NavLink>
            </>
          )}
        </nav>

        <div className="sidebar-foot">
          <div className="row gap-s">
            <NavLink to="/account" className="user-chip grow" title={user.username}>
              <UserRound size={16} /> <span className="nav-text">{user.username}</span>
            </NavLink>
            <button className="icon-btn" title={t(THEME_LABEL[theme])} aria-label={t(THEME_LABEL[theme])} onClick={() => setTheme(THEME_NEXT[theme])}>
              <ThemeIcon size={18} />
            </button>
            <button
              className="icon-btn label-btn"
              title={lang === "en" ? "Polski" : "English"}
              aria-label={t("Language")}
              onClick={() => setLang(lang === "en" ? "pl" : "en")}
            >
              {lang.toUpperCase()}
            </button>
            <button className="icon-btn" title={t("Show the tour")} aria-label={t("Show the tour")} onClick={() => { setOpen(false); startTour(); }} data-tour="tour-help">
              <CircleHelp size={18} />
            </button>
            <button className="icon-btn" title={t("Sign out")} aria-label={t("Sign out")} onClick={logout}>
              <LogOut size={18} />
            </button>
          </div>
        </div>
      </aside>

      <main className="content">
        <TopProgress />
        <RestoreNotice />
        <ReaderCacheNotice />
        <ThumbsNotice />
        <UpdatesNotice />
        <AiProblemNotice />
        <NewVersionNotice />
        <ServiceAlerts />
        {/* 0.36: lazily loaded pages (App.tsx) wait here, the sidebar stays */}
        <ChunkErrorBoundary resetKey={location.pathname}>
          <Suspense fallback={<PageLoading />}>
            <Outlet />
          </Suspense>
        </ChunkErrorBoundary>
        <AppFooter />
      </main>
      <JobsDock />
      <Tour libraries={libraries} />
      <WhatsNew />
      {palette && (
        <Suspense fallback={null}>
          <SettingsPalette onClose={() => setPalette(false)} />
        </Suspense>
      )}
    </div>
  );
}


/** One of the admins' notices above the page, with "Hide this notice": hidden for this account (on the server, so on
 *  every device) until the notice says something new (backend services/notices.py). The badge next to "Admin panel"
 *  and Admin -> Updates keep showing everything. */
function NoticeBar({ id, kind, children }: { id: NoticeId; kind: "info" | "warn"; children: ReactNode }) {
  const qc = useQueryClient();
  const hide = async () => {
    qc.setQueryData<AuthStatus>(["auth"], (old) => old && withNoticeHidden(old, id)); // gone at once
    try {
      const res = await api.post<{ hidden: string[] }>("/admin/notices/hide", { id });
      qc.setQueryData<AuthStatus>(["auth"], (old) => old && withHiddenList(old, res.hidden));
    } catch {
      qc.invalidateQueries({ queryKey: ["auth"] }); // not saved: the notice shows again
    }
  };
  return (
    <div className={cx("alert notice-bar notice-hideable", kind === "warn" ? "alert-warn" : "alert-info")} data-notice={id}>
      <div className="notice-text">{children}</div>
      <button className="icon-btn notice-hide" onClick={hide} aria-label={t("Hide this notice")} title={t("Hide this notice")}>
        <X size={18} aria-hidden />
      </button>
    </div>
  );
}

function useAuthStatus() {
  return useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status"), staleTime: 60_000 }).data;
}

/** Admins: the chosen reader cache disk is missing (the app falls back to the data folder). */
function ReaderCacheNotice() {
  const data = useAuthStatus();
  if (!data?.reader_cache_fallback || noticeHidden(data, "reader_cache")) return null;
  return (
    <NoticeBar id="reader_cache" kind="warn">
      {t("The reader cache disk is not available: comics are extracted into the data folder meanwhile, which can be slower unless it is an SSD.")}{" "}
      <NavLink to="/admin">{t("Settings")}</NavLink>
    </NoticeBar>
  );
}


/** Admins: the chosen thumbnails disk is missing (covers and page previews are on it). */
function ThumbsNotice() {
  const data = useAuthStatus();
  if (!data?.thumbs_fallback || noticeHidden(data, "thumbs")) return null;
  return (
    <NoticeBar id="thumbs" kind="warn">
      {t("The thumbnails disk is not available: covers and page previews show again when it returns.")}{" "}
      <NavLink to="/admin">{t("Settings")}</NavLink>
    </NoticeBar>
  );
}


/** Admins: an update left data to fill in, or a job found values waiting for review (Admin -> Updates). */
function UpdatesNotice() {
  const data = useAuthStatus();
  const location = useLocation();
  if (!data?.upgrades_pending || location.pathname.startsWith("/admin/updates") || noticeHidden(data, "updates")) return null;
  if (data.proposals_pending)
    return (
      <NoticeBar id="updates" kind="info">
        {t("{n} values found by the app are waiting for your review.", { n: data.proposals_pending })}{" "}
        <NavLink to="/admin/updates">{t("Review")}</NavLink>
      </NoticeBar>
    );
  if (data.corrections_pending && data.upgrades_pending === 1)
    return (
      <NoticeBar id="updates" kind="info">
        {t("This version reads some stored values better ({n}). Nothing changes until you apply the corrections.", { n: data.corrections_pending })}{" "}
        <NavLink to={{ pathname: "/admin/tools", hash: "#corrections" }}>{t("Review")}</NavLink>
      </NoticeBar>
    );
  return (
    <NoticeBar id="updates" kind="info">
      {t("After the update some comics are missing data the app can fill in.")} <NavLink to="/admin/updates">{t("Fill it in")}</NavLink>
    </NoticeBar>
  );
}

/** Admins: the AI provider cannot work (the experimental ChatGPT sign-in expired, was revoked or is missing). */
function AiProblemNotice() {
  const data = useAuthStatus();
  if (!data?.ai_problem || noticeHidden(data, "ai_problem")) return null;
  return (
    <NoticeBar id="ai_problem" kind="warn">
      {data.ai_problem.at == null
        ? t("AI is set to ChatGPT, but the app is not signed in — AI features will not work until you sign in.")
        : t("The ChatGPT session has expired or was revoked — AI features will not work until you sign in again.")}{" "}
      <NavLink to={{ pathname: "/admin/metadata", hash: "#ai" }}>{data.ai_problem.at == null ? t("Sign in") : t("Sign in again")}</NavLink>
    </NoticeBar>
  );
}

/** 1.3: admins: a newer release of the app (the daily check, Admin -> Settings "Tell me when a new version is out"). */
function NewVersionNotice() {
  const data = useAuthStatus();
  const nv = data?.new_version;
  if (!nv || noticeHidden(data, "new_version")) return null;
  return (
    <NoticeBar id="new_version" kind="info">
      {t("RealLibrary {v} is available (this is {current}).", { v: nv.version, current: data.version })}{" "}
      <a href={nv.url} target="_blank" rel="noreferrer">{t("Release notes")}</a>
    </NoticeBar>
  );
}

function AdminBadge() {
  const { data } = useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status"), staleTime: 60_000 });
  return data?.upgrades_pending ? <span className="badge-dot">{data.upgrades_pending}</span> : null;
}
