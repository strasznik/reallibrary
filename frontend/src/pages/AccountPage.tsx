import { useState, type FormEvent } from "react";
import { api, ApiError } from "../api";
import { useUser } from "../App";
import DeviceKeys from "../components/DeviceKeys";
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
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [next2, setNext2] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (next !== next2) return toast(t("New passwords do not match"), "error");
    setBusy(true);
    try {
      await api.post("/auth/password", { current_password: current, new_password: next });
      toast(t("Password changed"), "success");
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
      <DeviceKeys />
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
