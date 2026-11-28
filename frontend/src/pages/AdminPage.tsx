// The Admin panel: the grouped menu, the scroll to "#anchors" and the routes. 0.90: every section's code lives in
// pages/admin/<Section>.tsx, a chunk of its own loaded when the section is first opened.
import { lazy, Suspense, useEffect } from "react";
import { Navigate, NavLink, Route, Routes, useLocation, useNavigate } from "react-router";
import { PageLoading } from "../App";
import { chunk } from "../chunkReload";
import { t } from "../i18n";
import SettingsSearch from "../components/SettingsSearch";
import { ADMIN_GROUPS, ADMIN_REDIRECTS, adminHref, currentSection, movedTo } from "../adminMenu";

const GeneralSettings = lazy(() => chunk(import("./admin/Settings")));
const LibrariesSection = lazy(() => chunk(import("./admin/Libraries")));
const SearchLinksEditor = lazy(() => chunk(import("./admin/SearchLinks")));
const Tools = lazy(() => chunk(import("./admin/Tools")));
const Jobs = lazy(() => chunk(import("./admin/Jobs")));
const DiagnosticsSection = lazy(() => chunk(import("./admin/Diagnostics")));
const Backups = lazy(() => chunk(import("./admin/Backups")));
const Https = lazy(() => chunk(import("./admin/Https")));
const UpdatesSection = lazy(() => chunk(import("./admin/Updates")));
const UsersSection = lazy(() => chunk(import("./admin/Users")));

/** 0.48: the sections in groups, a side menu on a wide screen and a select on a phone (``adminMenu.ts``). */
function AdminMenu() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const current = currentSection(pathname);
  return (
    <>
      <nav className="admin-menu" aria-label={t("Admin panel")}>
        {ADMIN_GROUPS.map((g, n) => (
          <div key={g.label} className="admin-menu-group" role="group" aria-labelledby={`admin-group-${n}`}>
            <div className="admin-menu-heading" id={`admin-group-${n}`}>
              {t(g.label)}
            </div>
            {g.items.map((i) => (
              <NavLink key={i.path} to={adminHref(i.path)} end>
                {t(i.label)}
              </NavLink>
            ))}
          </div>
        ))}
      </nav>
      <div className="admin-menu-select">
        <select aria-label={t("Admin panel")} value={current ?? ""} onChange={(e) => navigate(adminHref(e.target.value))}>
          {ADMIN_GROUPS.map((g) => (
            <optgroup key={g.label} label={t(g.label)}>
              {g.items.map((i) => (
                <option key={i.path} value={i.path}>
                  {t(i.label)}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
      </div>
    </>
  );
}

/** 0.48: "/admin/users#password" and the other joined sections, 0.74: every anchor of a tab other than Settings (the
 *  tools, the settings search's "#set-..." on Libraries, Backups, ...): scrolled to once the element is there and the
 *  content above it stopped moving (its lists load one after another). Settings scrolls to its own anchors (it first
 *  opens the group holding one). An action that moved to Tools (``movedTo``: "/admin/diagnostics#missing", ...) is
 *  redirected there first. */
function useScrollToHash() {
  const { pathname, hash, state } = useLocation();
  const navigate = useNavigate();
  useEffect(() => {
    const moved = movedTo(pathname, hash);
    if (moved) {
      navigate({ pathname: adminHref(moved.path), hash: moved.hash }, { replace: true });
      return;
    }
    const id = decodeURIComponent(hash.slice(1));
    if (!id || currentSection(pathname) === "") return;
    let last: number | null = null;
    let still = 0;
    let tries = 0;
    const timer = window.setInterval(() => {
      tries += 1;
      const el = document.getElementById(id);
      const top = el ? el.getBoundingClientRect().top + window.scrollY : null;
      still = top !== null && top === last ? still + 1 : 0;
      last = top;
      if ((el && still >= 3) || tries > 80) {
        window.clearInterval(timer);
        el?.scrollIntoView({ behavior: "smooth", block: "start" });
        if (el && id.startsWith("set-")) {
          el.classList.add("flash");
          window.setTimeout(() => el.classList.remove("flash"), 2200);
        }
      }
    }, 100);
    return () => window.clearInterval(timer);
  }, [pathname, hash, state, navigate]);
}

export default function AdminPage() {
  useScrollToHash();
  return (
    <div className="page">
      {/* the settings search on every Admin tab (Ctrl+K / Cmd+K / "/" opens the same search from any page) */}
      <div className="admin-head">
        <h1>{t("Admin panel")}</h1>
        <SettingsSearch />
      </div>
      <div className="admin-layout">
        <AdminMenu />
        <div className="admin-content">
          <Suspense fallback={<PageLoading />}>
            <Routes>
              <Route index element={<GeneralSettings />} />
              <Route path="libraries" element={<LibrariesSection />} />
              <Route path="search" element={<SearchLinksEditor />} />
              <Route path="tools" element={<Tools />} />
              <Route path="jobs" element={<Jobs />} />
              <Route path="diagnostics" element={<DiagnosticsSection />} />
              <Route path="backups" element={<Backups />} />
              <Route path="https" element={<Https />} />
              <Route path="updates" element={<UpdatesSection />} />
              <Route path="users" element={<UsersSection />} />
              {Object.entries(ADMIN_REDIRECTS).map(([from, to]) => (
                <Route key={from} path={from} element={<Navigate to={{ pathname: adminHref(to.path), hash: to.hash }} replace />} />
              ))}
            </Routes>
          </Suspense>
        </div>
      </div>
    </div>
  );
}
