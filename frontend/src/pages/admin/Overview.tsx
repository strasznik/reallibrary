// Admin, the first page: what works now, what the app does by itself, and which page holds what.
import { useQuery } from "@tanstack/react-query";
import { Info, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, Navigate, NavLink, useLocation } from "react-router";
import { ADMIN_GROUPS, adminHref } from "../../adminMenu";
import { api, type Library, type Settings } from "../../api";
import { useSettings } from "../../components/SettingControls";
import { locale, t } from "../../i18n";
import { presetKeysInUse } from "../../settingsPresets";
import { changedTechnical } from "../../settingsRegistry";
import { automaticWork, settingsSummary, statusChips } from "../../settingsSummary";
import { cx } from "../../util";

/** "What works now": the settings summary as a few chips (a warning stays open, the rest folds into "What the app
 *  does by itself" with the list of automatic jobs, which was "Automatic work"). */
function StatusStrip({ s, autoOpen, onAuto }: { s: Settings; autoOpen: boolean; onAuto: (open: boolean) => void }) {
  const time = (e: number) => new Date(e * 1000).toLocaleString(locale());
  const chips = statusChips(s, t, Date.now() / 1000, time);
  // the libraries the sidebar loads too: lines about a kind without a library stay out
  const { data: libraries } = useQuery({ queryKey: ["libraries"], queryFn: () => api.get<Library[]>("/libraries") });
  const kinds = libraries ? libraries.filter((l) => !l.is_dump).map((l) => l.kind) : undefined;
  const lines = settingsSummary(s, t, time, kinds);
  const warns = lines.filter((l) => l.warn);
  return (
    <section className="panel status-strip" id="status">
      <div className="panel-title">{t("What works now")}</div>
      <div className="status-chips">
        {chips.map((c) => (
          // Link, not NavLink: an anchor of this page would always count as "active"
          <Link key={c.id} to={c.to} className={cx("chip status-chip", c.warn && "warn")}>
            {c.warn && <TriangleAlert size={13} aria-hidden />} {c.text}
          </Link>
        ))}
      </div>
      {warns.length > 0 && (
        <ul className="summary-lines">
          {warns.map((l, i) => (
            <li key={i} className="warn">
              <TriangleAlert size={15} aria-hidden />
              <span>{l.text}</span>
            </li>
          ))}
        </ul>
      )}
      <details id="auto" className="status-more" open={autoOpen} onToggle={(e) => onAuto(e.currentTarget.open)}>
        <summary>{t("What the app does by itself")}</summary>
        {autoOpen && (
          <>
            <ul className="summary-lines">
              {lines
                .filter((l) => !l.warn)
                .map((l, i) => (
                  <li key={i}>
                    <Info size={15} aria-hidden />
                    <span>{l.text}</span>
                  </li>
                ))}
            </ul>
            <AutomaticWorkList s={s} />
          </>
        )}
      </details>
    </section>
  );
}

/** 0.46: every automatic job, what starts it and whether it runs with these settings (read only). */
function AutomaticWorkList({ s }: { s: Settings }) {
  return (
    <ul className="auto-jobs">
      {automaticWork(s, t).map((j) => (
        <li key={j.name}>
          <div className="grow">
            <div className="strong">{j.name}</div>
            <div className="muted small">
              {j.trigger}
              {j.blocked && <span className="warn-inline"> · {t("switched on, but not running: {why}", { why: j.blocked })}</span>}
              {j.where && (
                <>
                  {" · "}
                  <NavLink to={j.where}>{t("set in {tab}", { tab: j.whereLabel ?? "" })}</NavLink>
                </>
              )}
            </div>
          </div>
          <span className={cx("chip", j.on ? "active" : "muted")}>{j.state}</span>
        </li>
      ))}
    </ul>
  );
}

/** What each settings page holds, in a line (the pages of the menu's first group, after the Overview). */
export const PAGE_HOLDS: Record<string, string> = {
  libraries: "Folders and their kinds, naming, book types, videos and subtitles, articles and YouTube.",
  files: "New files and the Dump, OCR, writing metadata into files, cleaning up, the trash, disks.",
  metadata: "What fills new items, the AI providers, ComicVine and Google Books keys.",
  look: "Cover size, colours, previews of inside pages, search links.",
  system: "Backups, HTTPS, e-mail for Kindle, notices of new versions.",
  users: "Accounts, new accounts, the administrator's password.",
};

export default function OverviewSection() {
  const { settings: s } = useSettings();
  const { hash, search, state } = useLocation();
  const [autoOpen, setAutoOpen] = useState(false);
  useEffect(() => {
    if (hash === "#auto") setAutoOpen(true);
  }, [hash, state]);
  // the ChatGPT sign-in helper sends the browser back to /admin?chatgpt_callback=…: the AI providers finish it
  if (new URLSearchParams(search).has("chatgpt_callback")) return <Navigate to={{ pathname: "/admin/metadata", search, hash: "#ai" }} replace />;
  if (!s) return <div className="page-loading" />;
  const changed = changedTechnical(s, presetKeysInUse(s)).length;
  return (
    <div className="settings">
      <StatusStrip s={s} autoOpen={autoOpen} onAuto={setAutoOpen} />
      <nav className="settings-cards" aria-label={t("Settings")}>
        {ADMIN_GROUPS[0].items
          .filter((i) => i.path)
          .map((i) => (
            <Link key={i.path} to={adminHref(i.path)} className="settings-card">
              <span className="strong">{t(i.label)}</span>
              <span className="muted small">{t(PAGE_HOLDS[i.path])}</span>
            </Link>
          ))}
      </nav>
      <p className="muted small">
        <Link to="/admin/technical">{t("Technical settings")}</Link> · {changed > 0 ? t("changed: {n}", { n: changed }) : t("all at their defaults")}.{" "}
        {t("Limits, intervals and fine tuning that almost nobody needs to change.")}
      </p>
    </div>
  );
}
