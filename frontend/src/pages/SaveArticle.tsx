// Saved articles: the bookmarklet's window (/save-article, outside the app's layout). The bookmarklet opens it on the
// app's own origin and hands it the page through postMessage (articleBookmarklet.ts); nothing is saved until the user
// presses Save here. Signed out: the sign-in form is shown here and the page received waits in memory.
import { useQueryClient } from "@tanstack/react-query";
import { BookmarkPlus, Check, Loader2 } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError, articleApi } from "../api";
import { acceptMessage, isWebAddress, READY, siteOf, WAIT_MS, type ReceivedPage } from "../articleBookmarklet";
import { t } from "../i18n";
import { fileDate } from "../util";

type Step = "waiting" | "ready" | "saving" | "saved" | "duplicate";

export default function SaveArticle({ signedIn }: { signedIn: boolean }) {
  const params = new URLSearchParams(window.location.search);
  const askedUrl = params.get("url") ?? "";
  const askedTitle = params.get("title") ?? "";
  const [page, setPage] = useState<ReceivedPage | null>(null);
  const [step, setStep] = useState<Step>("waiting");
  const [error, setError] = useState<string | null>(null);
  const [duplicate, setDuplicate] = useState<{ id: number | null; savedAt: string | null } | null>(null);
  const [savedId, setSavedId] = useState<number | null>(null);
  const saveButton = useRef<HTMLButtonElement>(null);

  // the page from the bookmarklet: only from the window that opened this one
  useEffect(() => {
    const opener = window.opener;
    const onMessage = (e: MessageEvent) => {
      const got = acceptMessage({ source: e.source, origin: e.origin, data: e.data }, opener);
      if (!got) return;
      setPage(got);
      setStep((s) => (s === "waiting" ? "ready" : s));
    };
    window.addEventListener("message", onMessage);
    // "ready" carries nothing: any origin may hear it (the opener's origin is unknown here); sent a few times in case
    // the bookmarklet's listener came late
    let tries = 0;
    const ping = () => {
      try {
        opener?.postMessage({ type: READY }, "*");
      } catch {
        /* the opener is gone */
      }
    };
    ping();
    const timer = window.setInterval(() => {
      tries += 1;
      if (tries * 500 >= WAIT_MS) {
        window.clearInterval(timer);
        setStep((s) => (s === "waiting" ? "ready" : s)); // no page came: the address alone
        return;
      }
      ping();
    }, 500);
    return () => {
      window.removeEventListener("message", onMessage);
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    if (step === "ready" && signedIn) saveButton.current?.focus();
  }, [step, signedIn]);

  const url = page?.url || askedUrl;
  const title = page?.title || askedTitle;
  const usable = isWebAddress(url);

  const save = async (again = false) => {
    if (!usable) return;
    setStep("saving");
    setError(null);
    try {
      const res = await articleApi.capture({ url, title: title || undefined, html: page?.html || undefined, again });
      setSavedId(res.article_id ?? null);
      setStep("saved");
      window.setTimeout(() => window.close(), 1500);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        const existing = err.data?.existing;
        const savedAt = err.data?.saved_at;
        setDuplicate({ id: typeof existing === "number" ? existing : null, savedAt: typeof savedAt === "string" ? savedAt : null });
        setStep("duplicate");
      } else {
        setError(err instanceof ApiError ? err.message : t("Something went wrong."));
        setStep("ready");
      }
    }
  };

  const openArticle = (id: number) => {
    const target = `/article/${id}`;
    if (window.opener) window.open(target, "_blank", "noopener");
    else window.location.href = target;
  };

  return (
    <div className="save-article">
      <div className="save-article-card">
        <div className="row gap-s center-v save-article-brand">
          <img className="brand-logo" src="/icon-192.png" alt="" width={28} height={28} />
          <b>{t("Save to RealLibrary")}</b>
        </div>
        {!usable ? (
          <p className="alert alert-error">{t("Only web addresses (http or https) can be saved")}</p>
        ) : (
          <div className="save-article-page">
            <div className="save-article-title">{title || t("Untitled")}</div>
            <div className="small muted break">{siteOf(url)}</div>
            {page?.origin && (
              <div className="small muted">{t("Sent by the page at {origin}", { origin: page.origin })}</div>
            )}
            <div className="small muted">
              {step === "waiting"
                ? t("Waiting for the page from your browser…")
                : page?.html
                  ? t("The page as your browser shows it is saved; its pictures are fetched by the server.")
                  : t("Only the address arrived: the server fetches the page itself.")}
            </div>
          </div>
        )}
        {!signedIn ? (
          <InlineSignIn />
        ) : step === "saved" ? (
          <div className="alert alert-info row gap-s center-v" data-testid="save-article-done">
            <Check size={16} /> <span className="grow">{t("Saved")}</span>
            {savedId && (
              <button type="button" className="btn btn-small" onClick={() => openArticle(savedId)}>{t("Open it")}</button>
            )}
          </div>
        ) : step === "duplicate" ? (
          <div className="alert row gap-s wrap center-v">
            <span className="grow">
              {duplicate?.savedAt
                ? t("This page is saved already (saved {date}).", { date: fileDate(duplicate.savedAt) })
                : t("This page is saved already")}
            </span>
            {duplicate?.id && (
              <button type="button" className="btn btn-small" onClick={() => openArticle(duplicate.id!)}>{t("Open it")}</button>
            )}
            <button type="button" className="btn btn-small" onClick={() => void save(true)}>{t("Save again")}</button>
          </div>
        ) : (
          <form
            className="row gap-s wrap save-article-buttons"
            onSubmit={(e) => {
              e.preventDefault();
              void save(false);
            }}
          >
            <button type="button" className="btn" onClick={() => window.close()}>{t("Cancel")}</button>
            <button ref={saveButton} className="btn btn-primary grow" disabled={!usable || step !== "ready"} data-testid="save-article-save">
              {step === "saving" || step === "waiting" ? <Loader2 size={16} className="spin" /> : <BookmarkPlus size={16} />} {t("Save")}
            </button>
          </form>
        )}
        {error && <div className="alert alert-error small">{error}</div>}
      </div>
    </div>
  );
}

/** Signed out: the sign-in form here (the page received stays in this window's memory meanwhile). */
function InlineSignIn() {
  const qc = useQueryClient();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.post("/auth/login", { username, password });
      await qc.invalidateQueries({ queryKey: ["auth"] });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t("Something went wrong."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="stack-form" onSubmit={submit}>
      <p className="small muted">{t("Sign in to save this page.")}</p>
      <label className="field">
        <span>{t("Username")}</span>
        <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" autoFocus required />
      </label>
      <label className="field">
        <span>{t("Password")}</span>
        <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
      </label>
      {error && <div className="alert alert-error small">{error}</div>}
      <button className="btn btn-primary" disabled={busy}>{t("Sign in")}</button>
    </form>
  );
}
