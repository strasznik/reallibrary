// Saved articles: the bookmarklet's window (/save-article, outside the app's layout). The bookmarklet opens it on the
// app's own origin and hands it the page through postMessage (articleBookmarklet.ts); nothing is saved until the user
// presses Save here. Signed out: the sign-in form is shown here and the page received waits in memory.
// EXPERIMENTAL Watch later: on a YouTube video, for an administrator with a Watch later library, the same window offers
// the download (the title, the quality, Save) instead; "Save as an article" stays one click away (watchLater.ts).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { BookmarkPlus, Check, Clapperboard, Loader2 } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError, articleApi, serverText, watchApi, type AuthStatus, type Job, type Library } from "../api";
import { acceptMessage, CLOSE_AFTER_MS, isWebAddress, LONG_SAVE_MS, READY, saveOutcome, siteOf, WAIT_MS, type ReceivedPage } from "../articleBookmarklet";
import { t } from "../i18n";
import { jobMessage } from "../jobMessages";
import { fileDate } from "../util";
import { offersWatchLater, pageTitle, qualityLabel } from "../watchLater";

type Step = "waiting" | "ready" | "saving" | "queued" | "duplicate";

export default function SaveArticle({ signedIn }: { signedIn: boolean }) {
  const params = new URLSearchParams(window.location.search);
  const askedUrl = params.get("url") ?? "";
  const askedTitle = params.get("title") ?? "";
  const [page, setPage] = useState<ReceivedPage | null>(null);
  const [step, setStep] = useState<Step>("waiting");
  const [error, setError] = useState<string | null>(null);
  const [duplicate, setDuplicate] = useState<{ id: number | null; savedAt: string | null } | null>(null);
  const [jobId, setJobId] = useState<number | null>(null);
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
  const { data: auth } = useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status"), enabled: signedIn });
  const { data: libraries } = useQuery({ queryKey: ["libraries"], queryFn: () => api.get<Library[]>("/libraries"), enabled: signedIn });
  const hasArticles = !!libraries?.some((l) => l.kind === "article");
  const watchOffered = signedIn && offersWatchLater(url, !!libraries?.some((l) => l.kind === "watch_later"), !!auth?.user?.is_admin);
  const [asArticle, setAsArticle] = useState(false);
  // a YouTube video for an administrator with a Watch later library: the download form (the page's HTML is not needed)
  const watching = watchOffered && !asArticle && usable;

  const save = async (again = false) => {
    if (!usable) return;
    setStep("saving");
    setError(null);
    try {
      const res = await articleApi.capture({ url, title: title || undefined, html: page?.html || undefined, again });
      setJobId(res.job_id ?? null);
      setStep("queued");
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
            <div className="save-article-title">{(watching ? pageTitle(title) : title) || t("Untitled")}</div>
            <div className="small muted break">{siteOf(url)}</div>
            {page?.origin && (
              <div className="small muted">{t("Sent by the page at {origin}", { origin: page.origin })}</div>
            )}
            <div className="small muted" hidden={watching}>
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
        ) : watching ? (
          <WatchSave url={url} title={pageTitle(title)} waiting={false} canArticle={hasArticles}
                     onArticle={() => setAsArticle(true)} />
        ) : step === "queued" ? (
          <SaveProgress key={jobId} jobId={jobId} onOpen={openArticle} onAgain={() => void save(false)} />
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

/** The page is on its way: the job that saves it, followed until it ends. The window closes by itself only once the page
 *  is saved; why it was not stays here, with another try (the page is still in this window's memory). */
function SaveProgress({ jobId, onOpen, onAgain }: { jobId: number | null; onOpen: (id: number) => void; onAgain: () => void }) {
  const { data: job } = useQuery({
    queryKey: ["job", jobId],
    queryFn: () => api.get<Job>(`/jobs/${jobId}`),
    enabled: jobId !== null,
    refetchInterval: (q) => (saveOutcome(q.state.data?.status) === "saving" ? 1000 : false),
  });
  const outcome = saveOutcome(job?.status);
  const [long, setLong] = useState(jobId === null); // no job to follow: nothing more to wait for here
  useEffect(() => {
    const timer = window.setTimeout(() => setLong(true), LONG_SAVE_MS);
    return () => window.clearTimeout(timer);
  }, []);
  useEffect(() => {
    if (outcome !== "saved") return;
    const timer = window.setTimeout(() => window.close(), CLOSE_AFTER_MS);
    return () => window.clearTimeout(timer);
  }, [outcome]);
  if (outcome === "failed") {
    return (
      <>
        <div className="alert alert-error small" role="alert" data-testid="save-article-failed">
          <b>{t("The page was not saved")}</b>
          {job?.message && <div className="break">{jobMessage(job.message, t, serverText)}</div>}
        </div>
        <div className="row gap-s wrap save-article-buttons">
          <button type="button" className="btn" onClick={() => window.close()}>{t("Close")}</button>
          <button type="button" className="btn btn-primary grow" onClick={onAgain}><BookmarkPlus size={16} /> {t("Try again")}</button>
        </div>
      </>
    );
  }
  if (outcome === "saved") {
    return (
      <div className="alert alert-info row gap-s center-v" role="status" data-testid="save-article-done">
        <Check size={16} /> <span className="grow">{t("Saved")}</span>
        {!!job?.article_id && (
          <button type="button" className="btn btn-small" onClick={() => onOpen(job.article_id!)}>{t("Open it")}</button>
        )}
      </div>
    );
  }
  return (
    <div className="alert alert-info row gap-s center-v" role="status" data-testid="save-article-saving">
      <Loader2 size={16} className="spin" />
      <span className="grow">
        {long
          ? t("Still saving. You can close this window: the server goes on, and the article shows up in the library.")
          : t("Saving the page…")}
      </span>
    </div>
  );
}

/** EXPERIMENTAL Watch later in the bookmarklet's window: the video's title, the quality, Save (the download is a job). */
function WatchSave({ url, title, waiting, canArticle, onArticle }: {
  url: string;
  title: string;
  waiting: boolean;
  canArticle: boolean;
  onArticle: () => void;
}) {
  const { data: info } = useQuery({ queryKey: ["watch-later", "popup"], queryFn: () => watchApi.list({ limit: 1 }) });
  const [quality, setQuality] = useState<number | null>(null);
  const [state, setState] = useState<"ready" | "saving" | "saved" | "duplicate">("ready");
  const [savedId, setSavedId] = useState<number | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const height = quality ?? info?.quality ?? 1080;
  const save = async (again = false) => {
    setState("saving");
    setError(null);
    try {
      const res = await watchApi.save({ url, quality: height, title: title || undefined, again });
      setSavedId(res.id);
      setNote(res.note);
      setState("saved");
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setSavedId(typeof err.data?.existing === "number" ? err.data.existing : null);
        setState("duplicate");
      } else {
        setError(err instanceof ApiError ? err.message : t("Something went wrong."));
        setState("ready");
      }
    }
  };
  const open = (id: number) => {
    const target = `/watch-later/${id}`;
    if (window.opener) window.open(target, "_blank", "noopener");
    else window.location.href = target;
  };
  return (
    <div className="stack-form" data-testid="save-watch">
      <p className="small muted">
        <Clapperboard size={14} /> {t("Save to the YouTube section (experimental): the server downloads this video with yt-dlp.")}
      </p>
      {state === "saved" ? (
        <div className="alert alert-info row gap-s wrap center-v" data-testid="save-watch-done">
          <Check size={16} /> <span className="grow">{t("Downloading… (progress in the jobs panel)")}{note ? ` ${serverText(note)}.` : ""}</span>
          {savedId && <button type="button" className="btn btn-small" onClick={() => open(savedId)}>{t("Open it")}</button>}
        </div>
      ) : state === "duplicate" ? (
        <div className="alert row gap-s wrap center-v">
          <span className="grow">{t("This video is saved already")}</span>
          {savedId && <button type="button" className="btn btn-small" onClick={() => open(savedId)}>{t("Open it")}</button>}
          <button type="button" className="btn btn-small" onClick={() => void save(true)}>{t("Download again")}</button>
        </div>
      ) : (
        <form className="row gap-s wrap save-article-buttons" onSubmit={(e) => { e.preventDefault(); void save(false); }}>
          <select value={height} onChange={(e) => setQuality(Number(e.target.value))} aria-label={t("Quality")} data-testid="save-watch-quality">
            {(info?.qualities ?? [height]).map((q) => <option key={q} value={q}>{qualityLabel(q)}</option>)}
          </select>
          <button type="button" className="btn" onClick={() => window.close()}>{t("Cancel")}</button>
          <button className="btn btn-primary grow" disabled={state === "saving" || waiting} data-testid="save-watch-save">
            {state === "saving" || waiting ? <Loader2 size={16} className="spin" /> : <Clapperboard size={16} />} {t("Save")}
          </button>
        </form>
      )}
      {error && <div className="alert alert-error small">{error}</div>}
      {canArticle && state !== "saved" && (
        <button type="button" className="btn btn-small" onClick={onArticle}>{t("Save the page as an article instead")}</button>
      )}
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
