import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { bookmarklet } from "../articleBookmarklet";
import { api, ApiError, type Library } from "../api";
import { useUser } from "../App";
import DeviceKeys from "../components/DeviceKeys";
import KeysToo from "../components/KeysToo";
import McpKeys from "../components/McpKeys";
import HighlightsPanel from "../components/HighlightsPanel";
import ReaderDelivery from "../components/ReaderDelivery";
import { useToast } from "../components/Toast";
import { LANGS, t, useLang } from "../i18n";
import { PaletteTiles, ThemeSwitch } from "../components/PalettePicker";
import { ownPalette, setOwnPalette, useLook } from "../theme";
import { cx } from "../util";
import { startTour } from "../components/Tour";

export function PasswordForm() {
  const toast = useToast();
  const qc = useQueryClient();
  // the same lists as in the sections below (DeviceKeys, McpKeys)
  const { data: deviceKeys } = useQuery({ queryKey: ["api-keys"], queryFn: () => api.get<unknown[]>("/keys") });
  const { data: aiKeys } = useQuery({ queryKey: ["mcp-keys"], queryFn: () => api.get<{ enabled: boolean; keys: unknown[] }>("/mcp-keys") });
  const [keysToo, setKeysToo] = useState(false);
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [next2, setNext2] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (next !== next2) return toast(t("New passwords do not match"), "error");
    setBusy(true);
    try {
      await api.post("/auth/password", { current_password: current, new_password: next, remove_keys: keysToo });
      toast(t("Password changed"), "success");
      if (keysToo) for (const key of ["api-keys", "mcp-keys", "users"]) qc.invalidateQueries({ queryKey: [key] });
      setKeysToo(false);
      setCurrent("");
      setNext("");
      setNext2("");
    } catch (err) {
      toast(err instanceof ApiError ? err.message : t("Error"), "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="stack-form" onSubmit={submit}>
      <label className="field">
        <span>{t("Current password")}</span>
        <input type="password" value={current} onChange={(e) => setCurrent(e.target.value)} autoComplete="current-password" required />
      </label>
      <label className="field">
        <span>{t("New password (min. 8 characters)")}</span>
        <input type="password" value={next} onChange={(e) => setNext(e.target.value)} autoComplete="new-password" minLength={8} required />
      </label>
      <label className="field">
        <span>{t("Repeat new password")}</span>
        <input type="password" value={next2} onChange={(e) => setNext2(e.target.value)} autoComplete="new-password" required />
      </label>
      <KeysToo devices={deviceKeys?.length ?? 0} ai={aiKeys?.keys.length ?? 0} checked={keysToo} onChange={setKeysToo} />
      <button className="btn btn-primary" disabled={busy}>
        {t("Change password")}
      </button>
    </form>
  );
}

export default function AccountPage() {
  const user = useUser();
  const look = useLook();
  const own = ownPalette();
  const [lang, setLang] = useLang();
  return (
    <div className="page narrow">
      <h1>{t("My account")}</h1>
      <p className="muted">
        {t("Signed in as")} <b>{user.username}</b>
        {user.is_admin && ` (${t("administrator")})`}.
      </p>
      <section className="panel">
        <div className="panel-title">{t("Language")}</div>
        <div className="segmented mb">
          {LANGS.map((l) => (
            <button key={l.code} className={cx(lang === l.code && "active")} onClick={() => setLang(l.code)}>
              {l.label}
            </button>
          ))}
        </div>
        <div className="panel-title">{t("Appearance")}</div>
        <ThemeSwitch />
        <div className="panel-title mt">{t("Colours")}</div>
        <p className="muted small">{t("Kept on this device. The default is chosen by the administrator.")}</p>
        <PaletteTiles value={look.palette} label={t("Colours")} onChange={(p) => setOwnPalette(p)} />
        {own && (
          <button type="button" className="btn btn-small btn-ghost mt" onClick={() => setOwnPalette(null)}>
            {t("Use the default colours")}
          </button>
        )}
      </section>
      <section className="panel">
        <div className="panel-title">{t("Tour")}</div>
        <p className="muted small">{t("A short walk through the app: libraries, search, the reader, adding files and the settings.")}</p>
        <button type="button" className="btn btn-small" onClick={startTour}>
          {t("Show the tour")}
        </button>
      </section>
      <section className="panel">
        <div className="panel-title">{t("Change password")}</div>
        <PasswordForm />
      </section>
      <ReaderDelivery />
      <SaveButtonCard />
      <DeviceKeys />
      <McpKeys />
      <HighlightsPanel />
      <section className="panel">
        <div className="panel-title">{t("On a tablet")}</div>
        <p className="small muted">
          {t(
            "Add the app to your home screen (Safari: Share → “Add to Home Screen”; Chrome: menu → “Install app”). Started from the icon it runs fullscreen. In the reader: tap the left/right edge to turn pages, tap the middle for the menu, swipe to turn, pinch or double-tap to zoom.",
          )}
        </p>
      </section>
    </div>
  );
}

/** Saved articles: the "Save to RealLibrary" button for the browser's bookmarks bar (only with an Articles library, or
 *  a Watch later library for an administrator: on a YouTube video the same window offers the download).
 *  React refuses a ``javascript:`` address in ``href``, so the link gets it through the DOM; a click here does nothing
 *  (the app's own policy would block it anyway): it is meant to be dragged. */
function SaveButtonCard() {
  const toast = useToast();
  const link = useRef<HTMLAnchorElement>(null);
  const { data: libraries } = useQuery({ queryKey: ["libraries"], queryFn: () => api.get<Library[]>("/libraries") });
  const user = useUser();
  const has = !!libraries?.some((l) => l.kind === "article" || (l.kind === "watch_later" && user.is_admin));
  useEffect(() => {
    link.current?.setAttribute("href", bookmarklet(window.location.origin, t("Allow pop-up windows for this site to save it to RealLibrary")));
  }, [has]);
  if (!has) return null;
  return (
    <section className="panel" id="save-button">
      <div className="panel-title">{t("Save to RealLibrary")}</div>
      <p className="small muted">
        {t("Drag this button to your browser's bookmarks bar. On a page you want to keep, press it: a small RealLibrary window opens, shows the page's title, and saves it when you press Save. The page goes as your browser shows it (also one behind a sign-in).")}
      </p>
      <a
        ref={link}
        className="btn btn-primary bookmarklet-link"
        draggable
        onClick={(e) => {
          e.preventDefault();
          toast(t("Drag this button to your bookmarks bar"), "info");
        }}
        data-testid="bookmarklet"
      >
        {t("Save to RealLibrary")}
      </a>
      <p className="small muted mt">{t("The button works for this address of RealLibrary only ({origin}).", { origin: window.location.origin })}</p>
    </section>
  );
}
