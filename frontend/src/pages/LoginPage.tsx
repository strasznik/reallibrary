import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useLocation, useNavigate } from "react-router";
import { api, ApiError, type AuthStatus } from "../api";
import AppFooter from "../components/AppFooter";
import { LANGS, t, useLang } from "../i18n";
import { cx } from "../util";

export default function LoginPage({ status }: { status: AuthStatus }) {
  const firstRun = !status.has_users;
  const [mode, setMode] = useState<"login" | "register">(firstRun ? "register" : "login");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [password2, setPassword2] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const qc = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const [lang, setLang] = useLang();

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (mode === "register" && password !== password2) {
      setError(t("Passwords do not match."));
      return;
    }
    setBusy(true);
    try {
      await api.post(`/auth/${mode}`, { username, password });
      await qc.invalidateQueries({ queryKey: ["auth"] });
      navigate((location.state as { from?: string } | null)?.from ?? "/", { replace: true });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t("Something went wrong."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="auth-page">
      <form className="auth-card" onSubmit={submit}>
        <div className="auth-brand">
          <img className="brand-logo" src="/icon-192.png" alt="" width={64} height={64} />
          <h1>RealLibrary</h1>
        </div>
        {firstRun && <p className="muted">{t("First run — create the administrator account.")}</p>}
        <label className="field">
          <span>{t("Username")}</span>
          <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" autoFocus required />
        </label>
        <label className="field">
          <span>{t("Password")}</span>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete={mode === "login" ? "current-password" : "new-password"}
            required
          />
        </label>
        {mode === "register" && (
          <label className="field">
            <span>{t("Repeat password")}</span>
            <input type="password" value={password2} onChange={(e) => setPassword2(e.target.value)} autoComplete="new-password" required />
          </label>
        )}
        {error && <div className="alert alert-error">{error}</div>}
        <button className="btn btn-primary btn-block" disabled={busy}>
          {mode === "login" ? t("Sign in") : t("Create account")}
        </button>
        {!firstRun && status.registration_open && (
          <button type="button" className="btn btn-ghost btn-block" onClick={() => setMode(mode === "login" ? "register" : "login")}>
            {mode === "login" ? t("No account? Register") : t("Have an account? Sign in")}
          </button>
        )}
        <div className="segmented small" role="group" aria-label={t("Language")}>
          {LANGS.map((l) => (
            <button key={l.code} type="button" className={cx(lang === l.code && "active")} onClick={() => setLang(l.code)}>
              {l.label}
            </button>
          ))}
        </div>
      </form>
      <AppFooter />
    </div>
  );
}
