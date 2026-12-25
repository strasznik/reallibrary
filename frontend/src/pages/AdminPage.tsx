// The Admin panel: the grouped menu, the scroll to "#anchors" and the routes. 0.90: every section's code lives in
// pages/admin/<Section>.tsx, a chunk of its own loaded when the section is first opened.
import { lazy, Suspense, useEffect } from "react";
import { Navigate, NavLink, Route, Routes, useLocation, useNavigate } from "react-router";
import { PageLoading } from "../App";
import { chunk } from "../chunkReload";
import { t } from "../i18n";
import SettingsSearch from "../components/SettingsSearch";
import { ADMIN_GROUPS, ADMIN_REDIRECTS, adminHref, currentSection, HIDDEN_SECTIONS, movedTo } from "../adminMenu";
import { anchorTarget } from "../settingsRegistry";

const OverviewSection = lazy(() => chunk(import("./admin/Overview")));
const LibrariesSection = lazy(() => chunk(import("./admin/Libraries")));
const FilesSection = lazy(() => chunk(import("./admin/Files")));
const MetadataSection = lazy(() => chunk(import("./admin/Metadata")));
const LookSection = lazy(() => chunk(import("./admin/Look")));
const SystemSection = lazy(() => chunk(import("./admin/System")));
const TechnicalSection = lazy(() => chunk(import("./admin/Technical")));
const Tools = lazy(() => chunk(import("./admin/Tools")));
const Jobs = lazy(() => chunk(import("./admin/Jobs")));
const DiagnosticsSection = lazy(() => chunk(import("./admin/Diagnostics")));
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
        <select aria-label={t("Admin panel")} value={current && !HIDDEN_SECTIONS.includes(current) ? current : ""} onChange={(e) => navigate(adminHref(e.target.value))}>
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

/** An address of a page that became a part of another one. Its own "#anchor" is kept. */
function OldAddress({ path, hash }: { path: string; hash: string }) {
  const at = useLocation();
  return <Navigate to={{ pathname: adminHref(path), hash: at.hash || hash }} state={at.state} replace />;
}

/** Every "#anchor" of the panel: a setting that lives on another page now, or an action that moved to Tools, is opened
 *  there; then the element is scrolled to once it is there and the content above it stopped moving (the lists load one
 *  after another; a folded part opens by itself, see Fold). */
function useScrollToHash() {
  const { pathname, hash, state } = useLocation();
  const navigate = useNavigate();
  useEffect(() => {
    const section = currentSection(pathname);
    if (section === null) return; // an old address: redirected first
    const raw = decodeURIComponent(hash.slice(1));
    const setting = anchorTarget(hash);
    const moved = movedTo(pathname, hash);
    const to = moved ?? (setting && (setting.path !== section || setting.id !== raw) ? { path: setting.path, hash: `#${setting.id}` } : null);
    if (to) {
      navigate({ pathname: adminHref(to.path), hash: to.hash }, { replace: true, state });
      return;
    }
    if (!raw) return;
    let last: number | null = null;
    let still = 0;
    let tries = 0;
    const timer = window.setInterval(() => {
      tries += 1;
      const el = document.getElementById(raw);
      const top = el ? el.getBoundingClientRect().top + window.scrollY : null;
      still = top !== null && top === last ? still + 1 : 0;
      last = top;
      if ((el && still >= 3) || tries > 80) {
        window.clearInterval(timer);
        el?.scrollIntoView({ behavior: "smooth", block: "start" });
        if (el && setting) {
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
              <Route index element={<OverviewSection />} />
              <Route path="libraries" element={<LibrariesSection />} />
              <Route path="files" element={<FilesSection />} />
              <Route path="metadata" element={<MetadataSection />} />
              <Route path="look" element={<LookSection />} />
              <Route path="system" element={<SystemSection />} />
              <Route path="technical" element={<TechnicalSection />} />
              <Route path="tools" element={<Tools />} />
              <Route path="jobs" element={<Jobs />} />
              <Route path="diagnostics" element={<DiagnosticsSection />} />
              <Route path="updates" element={<UpdatesSection />} />
              <Route path="users" element={<UsersSection />} />
              {Object.entries(ADMIN_REDIRECTS).map(([from, to]) => (
                <Route key={from} path={from} element={<OldAddress path={to.path} hash={to.hash} />} />
              ))}
              {/* an address with a typing slip shows the overview, not an empty panel */}
              <Route path="*" element={<Navigate to={adminHref("")} replace />} />
            </Routes>
          </Suspense>
        </div>
      </div>
    </div>
  );
}
