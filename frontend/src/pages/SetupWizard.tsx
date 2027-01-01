// the first-run setup wizard, shown instead of the app while setup is pending (App.tsx). One
// question per screen; the flow and the Finish body live in setupFlow.ts, the server side in backend/app/api/setup.py.
// Longer explanations sit behind "More". The draft is kept in localStorage without secrets.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, RefreshCw } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ChangeEvent, type FormEvent, type ReactNode } from "react";
import { useNavigate } from "react-router";
import { api, ApiError, serverText, UNAUTHORIZED_EVENT, type OpenRouterModel } from "../api";
import OpenRouterModels from "../components/OpenRouterModels";
import { PaletteTiles, ThemeSwitch } from "../components/PalettePicker";
import { Snippet } from "../components/Snippet";
import Splash, { askAgain } from "../components/Splash";
import { useRun, useToast } from "../components/Toast";
import { LANGS, setLang, t, tn, useLang } from "../i18n";
import { ChatGPTConnect, useChatGPTCallbackLink } from "./admin/AiProviders";
import {
  aiKind, asksWebSearch, changeBack, emptyDraft, finishBody, IN_PLACE_LOSSES, inPlace, KEY_KINDS, KINDS, LOCAL_DEFAULT_URL, nextScreen, OLLAMA_COMPOSE, ocrForLanguage, offersSamples, pastAccount, problems,
  progress, restoreDraft, screens, SECTIONS, step, storable, volumeSnippet, withAnswer, withPrefills,
  type ApiKind, type ChangeFrom, type Draft, type Kind,
} from "../setupFlow";
import WebSearchService, { BraveHowTo, SearxngHowTo } from "../components/WebSearchService";
import { setPreviewPalette, type Palette } from "../theme";
import { KIND_VOTE_MODES, kindVoteLabel } from "../settingsSummary";
import { bytes, cx } from "../util";
import { Toggle } from "../components/SettingControls";
import { WATCH_STYLES } from "../watchStyles";

const DRAFT_KEY = "rl-setup-draft";

interface Prefills {
  ocr_langs: string;
  ocr_available: string[];
  cookie_secure: boolean;
  https_supervised: boolean;
  https_port: number;
  /** the port the app listens on inside the container (the right side of the port mapping) */
  https_listen_port?: number;
  auto_backup_days: number;
  backup_keep: number;
  library_dir: string;
  dump_dir: string;
  trash_dir: string;
  data_dir: string;
  reader_cache_dir: string | null;
  thumbs_dir: string | null;
  comicvine_key_set: boolean;
  allow_registration: boolean;
  libraries: { kind: string; name: string; path: string }[];
  /** where the Articles library goes when the Articles question is answered yes */
  articles_path?: string;
  /** where a Watch later library goes when its experimental question is answered yes */
  watch_later_path?: string;
}

interface LocalConfig {
  id: string;
  name: string;
  model: string;
  download_gb: number;
  min_ram_gb: number;
  vision: boolean;
  good_for: string;
  limits: string;
  status?: "recommended" | "supported" | "not_supported" | "unknown";
  reason?: string;
}

interface SetupStatus {
  done: boolean;
  has_users: boolean;
  user: { id: number; username: string; is_admin: boolean } | null;
  version: string;
  prefills: Prefills | null;
  default_palette: string;
  /** the sample items that ship with the app (services/samples.py): dest is relative to the library of its kind */
  samples?: SampleItem[];
}

interface SampleItem {
  kind: Kind;
  title: string;
  creators: string;
  year: number;
  dest: string;
  size: number;
}

/** Finish's report of the sample items (api/setup.py, services/samples.py) */
interface SamplesReport {
  added: string[];
  present: string[];
  skipped: { title: string; kind: string; reason: string }[];
  errors: { title: string; kind: string; folder: string; error: string }[];
}

interface PathInfo {
  ok: boolean;
  problem: string | null;
  path: string;
  exists: boolean;
  writable: boolean;
  mount: string;
  fstype: string;
  network: boolean;
  disk: "ssd" | "hdd" | "unknown";
  free: number | null;
  in_container: boolean;
  same_fs?: boolean | null;
  suggestions?: { kind: string; name: string; path: string }[];
}

interface Mounts {
  disks: PathInfo[];
  data: PathInfo & { sqlite_warning: boolean };
  library: PathInfo;
  uid: number | null;
  gid: number | null;
}

interface Machine {
  memory: { total: number | null; available: number | null; limited: boolean };
  cpus: number | null;
  gpu: { nvidia: boolean; dri: boolean };
  ram_gb: number | null;
  can_create: boolean;
  configs: LocalConfig[];
}

const KIND_NAMES: Record<Kind, string> = {
  comic: "Comics", manga: "Manga", artbook: "Artbooks", book: "Books", audiobook: "Audiobooks", video: "Videos",
  magazine: "Magazines", podcast: "Podcasts",
};
const KIND_HINTS: Record<Kind, string> = {
  comic: "CBZ, CBR, CB7, PDF: issues, TPBs, omnibuses.",
  manga: "Volumes read right to left.",
  artbook: "Art books, usually PDF.",
  book: "EPUB, PDF, MOBI and other e-books.",
  audiobook: "Folders of audio tracks or single files.",
  video: "Courses and tutorials in folders.",
  magazine: "Magazine issues (EPUB, PDF).",
  podcast: "A folder per podcast; its audio and video files are the episodes.",
};
const API_KINDS: { id: ApiKind; name: string; hint: string }[] = [
  { id: "openai", name: "OpenAI", hint: "GPT models with an API key; can search the web." },
  { id: "anthropic", name: "Anthropic (Claude)", hint: "Claude models with an API key; can search the web." },
  { id: "openrouter", name: "OpenRouter", hint: "One key for hundreds of models, some free; web search paid per search." },
  { id: "foundry", name: "Azure AI Foundry", hint: "Your own Azure OpenAI deployment; no web search of its own (SearXNG or Brave Search can be added)." },
  { id: "chatgpt", name: "ChatGPT subscription (experimental)", hint: "Your ChatGPT Plus/Pro plan instead of a key." },
];
const WEB_SEARCH: Record<string, string> = {
  openai: "This provider can search the web when the model does not know an answer; switch it on and test it later in Admin → Metadata and AI.",
  anthropic: "This provider can search the web when the model does not know an answer; switch it on and test it later in Admin → Metadata and AI.",
  chatgpt: "This provider can search the web when the model does not know an answer; switch it on and test it later in Admin → Metadata and AI.",
  openrouter: "OpenRouter can search the web for any model, paid per search (also with free models); switch it on and test it later in Admin → Metadata and AI.",
  foundry: "This provider has no web search of its own; the next screen offers one (SearXNG or Brave Search).",
  local: "A local model has no web search of its own; the next screen offers one (SearXNG or Brave Search).",
};

function readDraft(): unknown {
  try {
    const raw = localStorage.getItem(DRAFT_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function writeDraft(d: Draft | null) {
  try {
    if (d) localStorage.setItem(DRAFT_KEY, JSON.stringify(storable(d)));
    else localStorage.removeItem(DRAFT_KEY);
  } catch {
    /* storage unavailable */
  }
}

/** the folder the current screen asks for (lib:<kind>, Dump, trash), and the library it must share a
 *  disk with */
function folderOf(d: Draft | null): { path: string; root?: string; screen: boolean; mode?: string } {
  if (!d) return { path: "", screen: false };
  // an in-place library's folder is only read: it must be there and readable, never writable
  if (d.screen.startsWith("lib:")) return { path: d.paths[d.screen.slice(4) as Kind] ?? "", screen: true, mode: d.mode };
  if (d.screen === "dump" || d.screen === "trash")
    return { path: d.screen === "dump" ? d.dumpPath : d.trashPath, root: d.paths[d.kinds[0]], screen: true };
  return { path: "", screen: false };
}

const gb = (n: number | null | undefined) => (n ? `${(n / 1024 ** 3).toFixed(1)} GB` : "?");

/** One question's answers as big radio cards. */
/** 1.4: the hint under each mode of "AI checks what a Dump file is" */
function kindVoteHint(v: (typeof KIND_VOTE_MODES)[number]): string {
  if (v === "always") return t("Every new Dump file outside the hint folders: one short question each.");
  if (v === "unsure") return t("Only files that leave a doubt: PDF and EPUB files of pictures, volumes that may be manga, and files whose sources disagree (recommended).");
  if (v === "click") return t("Only when you press “Ask the AI” on a Dump card.");
  return t("Never; the other sources and your choice decide.");
}

function Choice<T extends string>({ value, onChange, options, label }: { value: T; onChange: (v: T) => void; label: string; options: { value: T; label: string; hint?: string; disabled?: boolean; badge?: ReactNode }[] }) {
  return (
    <div className="setup-choices" role="radiogroup" aria-label={label}>
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={value === o.value}
          disabled={o.disabled}
          className={cx("setup-choice", value === o.value && "active")}
          onClick={() => onChange(o.value)}
        >
          <span className="setup-choice-mark" aria-hidden>{value === o.value && <Check size={14} />}</span>
          <span className="setup-choice-text">
            <span className="strong">{o.label}</span> {o.badge}
            {o.hint && <span className="muted small block">{o.hint}</span>}
          </span>
        </button>
      ))}
    </div>
  );
}

function YesNo({ value, onChange, label, yes, no }: { value: boolean; onChange: (v: boolean) => void; label: string; yes?: string; no?: string }) {
  return (
    <Choice
      label={label}
      value={value ? "yes" : "no"}
      onChange={(v) => onChange(v === "yes")}
      options={[{ value: "yes", label: yes ?? t("Yes") }, { value: "no", label: no ?? t("No") }]}
    />
  );
}

interface PathCheck {
  /** the check's answer for the folder typed now (null: none yet, or it failed) */
  info: PathInfo | null;
  /** the check itself failed (shown, never swallowed) */
  error: string | null;
  /** the answer for the folder typed now has not come yet */
  pending: boolean;
}

function usePathCheck(path: string, root?: string, enabled = true, mode = "managed"): PathCheck {
  const key = `${path}\u0000${root ?? ""}\u0000${mode}`;
  const [state, setState] = useState<{ key: string; info: PathInfo | null; error: string | null } | null>(null);
  useEffect(() => {
    if (!enabled || !path.trim()) return;
    let live = true;
    const timer = window.setTimeout(() => {
      api
        .post<PathInfo>("/setup/check-path", { path, library_root: root ?? null, mode })
        .then((r) => live && setState({ key, info: r, error: null }))
        .catch((err) => live && setState({ key, info: null, error: err instanceof ApiError ? serverText(err.message) : t("Something went wrong.") }));
    }, 300);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [path, root, key, enabled, mode]);
  if (!enabled || !path.trim()) return { info: null, error: null, pending: false };
  const current = state?.key === key ? state : null;
  return { info: current?.info ?? null, error: current?.error ?? null, pending: !current };
}

/** Next waits for the folder check and stays off while it says the folder cannot be used */
const folderUsable = (c: PathCheck, readOnly = false) => !c.pending && !(c.info && (!c.info.ok || (!readOnly && !c.info.writable)));

/** What a folder check says, in short lines (nothing when all is well). ``readOnly``: an in-place library's folder
 *  (never written to, so a read-only folder is fine). */
function PathNotes({ check, mounts, kind, readOnly }: { check: PathCheck; mounts?: Mounts; kind?: "trash" | "dump"; readOnly?: boolean }) {
  const info = check.info;
  if (check.error) return <div className="alert alert-error small">{t("The folder could not be checked: {reason}", { reason: check.error })}</div>;
  if (!info) return null;
  if (!info.ok) return <div className="alert alert-error small">{serverText(info.problem ?? "")}</div>;
  return (
    <div className="setup-notes small">
      <div className="muted">
        {info.exists ? t("The folder exists.") : t("The folder will be created.")}{" "}
        {readOnly && !info.writable && `${t("Read only: fine, the app only reads this folder.")} `}
        {info.free !== null && t("Free space: {free}", { free: bytes(info.free) })}
        {info.disk !== "unknown" && ` · ${info.disk === "ssd" ? "SSD" : "HDD"}`}
        {info.network && ` · ${t("network share")}`}
      </div>
      {!info.writable && !readOnly && (
        <div className="alert alert-error">
          {t("The app cannot write here. It runs as user {uid}:{gid}: set PUID and PGID in docker-compose to the owner of the folder, or change the folder's owner.", { uid: mounts?.uid ?? "?", gid: mounts?.gid ?? "?" })}
        </div>
      )}
      {info.in_container && (
        <div className="alert alert-warn">
          {t("This folder is inside the container, not on your disk: files there are lost with the next update. Mount a folder of your disk there, then restart the container (docker compose up -d):")}
          <Snippet text={volumeSnippet(info.path)} />
        </div>
      )}
      {kind && info.same_fs === false && (
        <div className="alert alert-warn">
          {kind === "trash"
            ? t("The trash must be on the same disk as your libraries (a move to the trash is then instant and never a copy).")
            : t("The Dump is on another disk than the library: every accept copies the file instead of moving it.")}
        </div>
      )}
    </div>
  );
}

export default function SetupWizard() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const [lang] = useLang();
  useChatGPTCallbackLink(); // the ChatGPT sign-in helper sends the browser back to /admin?chatgpt_callback=…
  const { data: status, errorUpdateCount, refetch: refetchStatus } = useQuery({ queryKey: ["setup-status"], queryFn: () => api.get<SetupStatus>("/setup/status"), refetchInterval: askAgain });
  const [draft, setDraft] = useState<Draft | null>(null);
  // "Change" on the summary: which answer, and the screens there were (Next walks what it adds)
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [restartUrl, setRestartUrl] = useState<string | null>(null);
  // HTTPS chosen but not switched on at Finish (no certificate, or used from the next start)
  const [httpsNote, setHttpsNote] = useState<{ url: string; error: string | null } | null>(null);
  // sample items that could not be added (a read-only folder): shown before the app opens
  const [samplesNote, setSamplesNote] = useState<SamplesReport["errors"] | null>(null);
  // the screen the wizard was on when the administrator's session was gone (back there after sign-in)
  const resume = useRef<string | null>(null);
  const card = useRef<HTMLFormElement>(null);

  useEffect(() => {
    if (!status || draft) return;
    if (status.done) {
      qc.invalidateQueries({ queryKey: ["auth"] });
      return;
    }
    const pre = status.prefills ?? undefined;
    const base = { ...emptyDraft(pre), palette: status.default_palette || "paper" };
    const restored = restoreDraft(readDraft(), base, status.has_users);
    // the OCR default follows the language (English + the chosen one) until the user picks languages themselves
    const d = { ...restored, lang, ocrLangs: ocrForLanguage(restored.ocrLangs, restored.lang, lang, pre?.ocr_langs, pre?.ocr_available) };
    setDraft(d);
    setPreviewPalette(d.palette);
  }, [status, draft, lang, qc]);

  const prefills = status?.prefills;
  useEffect(() => {
    if (prefills && draft && !draft.prefilled) setDraft((d) => d && withPrefills(d, prefills));
  }, [prefills, draft]);

  // the preview ends with the wizard (Finish: the saved palette comes with /auth/status)
  useEffect(() => () => setPreviewPalette(null), []);

  useEffect(() => {
    if (draft) writeDraft(draft);
  }, [draft]);

  // a request that met "not signed in" (the session cookie gone) asks the status again
  useEffect(() => {
    const onUnauthorized = () => void refetchStatus();
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, [refetchStatus]);

  const admin = !!status?.user?.is_admin;
  const list = useMemo(() => (draft ? screens(draft) : []), [draft]);
  const screen = draft?.screen ?? "welcome";

  // past the account question every step needs the administrator signed in (a restored draft whose
  // session is gone): back to the account screen (sign in), then on to where the wizard was
  useEffect(() => {
    if (!status || status.done || !draft || status.user?.is_admin || !pastAccount(draft.screen)) return;
    resume.current = draft.screen;
    setDraft((d) => (d ? { ...d, screen: "account", change: null } : d));
  }, [status, draft]);

  useEffect(() => {
    // focus the first answer of the new question (keyboard and screen readers start there)
    const el = card.current?.querySelector<HTMLElement>("input:not([type=hidden]), select, textarea, [role=radio][aria-checked=true], [role=radio]");
    el?.focus();
    setError(null);
  }, [screen]);

  const { data: mounts } = useQuery({
    queryKey: ["setup-mounts"],
    queryFn: () => api.get<Mounts>("/setup/mounts"),
    enabled: admin && !!draft,
  });

  // the folder screens' check lives here, so Next can wait for it and stay off for an unusable folder
  const folder = folderOf(draft);
  const check = usePathCheck(folder.path, folder.root, admin && folder.screen, folder.mode);

  if (!status || !draft) return <Splash failing={!status && errorUpdateCount > 0} again={refetchStatus} />;
  const set = (patch: Partial<Draft>) => setDraft((d) => (d ? withAnswer(d, patch) : d));
  // "Change" on the summary: which answer, and the screens there were (Next walks what it adds); kept in the draft
  const change = draft.change;
  const setChange = (next: ChangeFrom | null | ((c: ChangeFrom | null) => ChangeFrom | null)) =>
    setDraft((d) => (d ? { ...d, change: typeof next === "function" ? next(d.change) : next } : d));
  const go = (id: string) => {
    if (id === "summary") setChange(null);
    set({ screen: id });
  };
  const next = () => {
    if (resume.current && screen === "account") {
      const to = resume.current;
      resume.current = null;
      return go(to);
    }
    go(nextScreen(list, screen, change));
  };
  const back = () => {
    const to = step(list, screen, -1);
    setChange((c) => changeBack(c, to));
    go(to);
  };
  const p = status.prefills;
  const open = problems(draft, { comicvineKeySet: !!p?.comicvine_key_set });

  const done = async () => {
    await qc.invalidateQueries({ queryKey: ["auth"] });
    navigate("/", { replace: true });
  };

  const finish = async () => {
    if (busy || Object.keys(open).length) return;
    setBusy(true);
    setError(null);
    let https: { restarting: boolean; url: string; error?: string | null } | null = null;
    let sampleErrors: SamplesReport["errors"] = [];
    try {
      const r = await api.post<{ https?: { restarting: boolean; url: string; error?: string | null } | null; samples?: SamplesReport | null }>("/setup/finish", finishBody(draft));
      https = r.https ?? null;
      sampleErrors = r.samples?.errors ?? [];
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 409)) {
        setError(err instanceof ApiError ? serverText(err.message) : t("Something went wrong."));
        setBusy(false);
        return;
      }
      toast(t("The setup was already finished, with the answers another window sent first. Check them in Admin."), "error");
    }
    writeDraft(null);
    if (sampleErrors.length) setSamplesNote(sampleErrors);
    if (https?.restarting) {
      // the app's own certificate: the app restarts on the HTTPS port; the browser follows in a few seconds
      setRestartUrl(https.url);
      window.setTimeout(() => window.location.assign(https!.url), 6000);
      return;
    }
    if (https) {
      // no restart: the certificate could not be made (HTTPS stays off), or it is used from the next start
      setHttpsNote({ url: https.url, error: https.error ? serverText(https.error) : null });
      return;
    }
    if (sampleErrors.length) return; // the note below first, then the app
    await done();
  };

  const samplesAlert = samplesNote && samplesNote.length > 0 && (
    <div className="alert alert-warn" data-testid="setup-samples-errors">
      <p>{t("Some sample items could not be added (the folder cannot be written; details in the app's log):")}</p>
      <ul>
        {samplesNote.map((e, i) => (
          <li key={i} className="break">
            {e.title ? `${e.title}: ` : ""}
            {e.folder ? `${e.folder} · ` : ""}
            {e.error}
          </li>
        ))}
      </ul>
      <p>{t("Everything else is set up. The libraries work without them.")}</p>
    </div>
  );

  if (httpsNote)
    return (
      <div className="setup-page">
        <div className="setup-card">
          <h1>{httpsNote.error ? t("HTTPS is not switched on") : t("HTTPS from the next start")}</h1>
          {httpsNote.error ? (
            <div className="alert alert-error">{t("The certificate could not be made: {reason}. The app stays on plain http; set HTTPS up later in Admin → System → HTTPS.", { reason: httpsNote.error })}</div>
          ) : (
            <p className="setup-lead">{t("The certificate is made. This app does not run under its own start script, so it cannot restart by itself: after the next start of the container it opens at {url}.", { url: httpsNote.url })}</p>
          )}
          <p className="setup-lead">{t("Everything else is set up.")}</p>
          {samplesAlert}
          <button type="button" className="btn btn-primary" onClick={() => void done()}>{t("Open the library")}</button>
        </div>
      </div>
    );

  if (samplesNote && !restartUrl)
    return (
      <div className="setup-page">
        <div className="setup-card">
          <h1>{t("Sample items not added")}</h1>
          {samplesAlert}
          <button type="button" className="btn btn-primary" onClick={() => void done()}>{t("Open the library")}</button>
        </div>
      </div>
    );

  if (restartUrl)
    return (
      <div className="setup-page">
        <div className="setup-card">
          <h1>{t("Switching to HTTPS")}</h1>
          <p className="setup-lead">{t("The app restarts with its own certificate. In a few seconds it opens at {url}; the browser warns about the certificate once: accept it for this address.", { url: restartUrl })}</p>
          {samplesAlert}
          <a className="btn btn-primary" href={restartUrl}>{t("Open {url}", { url: restartUrl })}</a>
        </div>
      </div>
    );
  const view = renderScreen();
  const { section, fraction } = progress(list, screen);
  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy || view.canNext === false) return;
    if (view.onNext) {
      setBusy(true);
      try {
        const ok = await view.onNext();
        if (ok === false) return;
      } finally {
        setBusy(false);
      }
    }
    if (screen === "summary") return;
    next();
  };

  return (
    <div className="setup-page">
      <header className="setup-head">
        <div className="setup-brand">
          <img src="/icon-192.png" alt="" width={32} height={32} />
          <span className="strong">RealLibrary</span>
        </div>
        <ol className="setup-sections" aria-label={t("Setup progress")}>
          {SECTIONS.map((s) => (
            <li key={s.id} className={cx(s.id === section && "active")} aria-current={s.id === section ? "step" : undefined}>
              {t(s.label)}
            </li>
          ))}
        </ol>
        <div className="setup-bar" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(fraction * 100)}>
          <span style={{ width: `${Math.round(fraction * 100)}%` }} />
        </div>
      </header>
      <form className="setup-card" ref={card} onSubmit={onSubmit} key={screen} data-screen={screen}>
        <h1>{view.title}</h1>
        {view.text && <p className="setup-lead">{view.text}</p>}
        {view.body}
        {view.more && (
          <details className="setup-more">
            <summary>{t("More")}</summary>
            {view.more}
          </details>
        )}
        {error && <div className="alert alert-error">{error}</div>}
        <div className="setup-nav">
          {screen !== "welcome" && (
            <button type="button" className="btn btn-ghost" onClick={back} disabled={busy}>
              {t("Back")}
            </button>
          )}
          <span className="grow" />
          {change && screen !== "summary" && (
            <button type="button" className="btn btn-ghost" onClick={() => go("summary")}>
              {t("Back to the summary")}
            </button>
          )}
          {screen === "summary" ? (
            <button type="button" className="btn btn-primary" onClick={finish} disabled={busy || Object.keys(open).length > 0}>
              {busy ? <RefreshCw size={16} className="spin" /> : t("Finish and open the library")}
            </button>
          ) : (
            <button type="submit" className="btn btn-primary" disabled={busy || view.canNext === false}>
              {view.nextLabel ?? t("Next step")}
            </button>
          )}
        </div>
      </form>
    </div>
  );

  function renderScreen(): { title: string; text?: string; body?: ReactNode; more?: ReactNode; canNext?: boolean; nextLabel?: string; onNext?: () => Promise<boolean | void> } {
    const d = draft!;
    const id = screen;
    if (id === "welcome")
      return {
        title: t("Welcome to RealLibrary"),
        text: t("Your comics, manga, books, audiobooks and courses in one library at home. A few questions and it is ready."),
        body: (
          <div className="segmented" role="group" aria-label={t("Language")}>
            {LANGS.map((l) => (
              <button key={l.code} type="button" className={cx(lang === l.code && "active")}
                      onClick={() => { setLang(l.code); set({ lang: l.code, ocrLangs: ocrForLanguage(d.ocrLangs, d.lang, l.code, p?.ocr_langs, p?.ocr_available) }); }}>
                {l.label}
              </button>
            ))}
          </div>
        ),
        more: (
          <>
            <p>{t("RealLibrary organises and plays your own files; it downloads no comics, books, audio or video (unless you turn on the experimental YouTube section further on). Optional lookups fetch only metadata, covers and, when you ask, subtitles of video lessons.")}</p>
            <p>{t("The language you choose here also names the folders the app writes for your own notes and files, the tags the AI gives books and the starting list of book types. It stays for this library; the app's own language can be switched any time.")}</p>
            <p>{t("RealLibrary does not change your files unless you ask it to: by itself it does not edit, rename in place, convert or overwrite them. It moves files into place and catalogues them.")}</p>
            <p>{t("New files go into the Dump, an inbox: drop files there, the app proposes the library, series and name, you accept, and the file moves to its folder unchanged, byte for byte.")}</p>
            <p>{t("Removing something moves it to the trash; nothing is deleted unless you empty the trash.")}</p>
            <p>{t("Moving from another RealLibrary? Finish this setup, then restore your backup in Admin → System → Backups (Upload a backup, then Restore); it replaces these settings and libraries.")}</p>
          </>
        ),
      };
    if (id === "palette")
      return {
        title: t("Choose colours you like"),
        text: t("You see the choice at once. Everyone can change it later in their account."),
        body: (
          <>
            <PaletteTiles value={d.palette as Palette} label={t("Colours")} onChange={(v) => { set({ palette: v }); setPreviewPalette(v); }} />
            <div className="row gap-s center-v mt">
              <span className="small muted">{t("Light or dark")}</span>
              <ThemeSwitch />
            </div>
          </>
        ),
      };
    if (id === "account") return accountScreen();
    if (id === "registration")
      return {
        title: t("May other people create accounts?"),
        text: t("For family members or flatmates. You can change this any time in Admin → Users."),
        body: <YesNo label={t("May other people create accounts?")} value={d.allowRegistration} onChange={(v) => set({ allowRegistration: v })} yes={t("Yes, from the sign-in page")} no={t("No, only me for now")} />,
      };
    if (id === "storage")
      return {
        title: t("Where do you keep your files?"),
        text: t("Hard drives are cheap but slow to wake up; an SSD makes covers and reading quick."),
        body: (
          <>
            <Choice
              label={t("Where do you keep your files?")}
              value={d.storage}
              onChange={(v) => set({ storage: v })}
              options={[
                { value: "all_ssd", label: t("Everything is on an SSD (or I am not sure)"), hint: t("Covers and the reader cache stay with the app's data.") },
                { value: "hdd_with_ssd_cache", label: t("The collection is on a hard drive, and I have an SSD for the cache"), hint: t("Covers and pages being read come from the SSD; the hard drive can sleep.") },
              ]}
            />
            {mounts?.data.sqlite_warning && (
              <div className="alert alert-warn small">{t("The app's data folder is on a network share. Its database (SQLite) can break there: put the data folder on a local disk.")}</div>
            )}
          </>
        ),
        more: <DiskList mounts={mounts} />,
      };
    if (id === "reader_disk" || id === "thumbs_disk") {
      const reader = id === "reader_disk";
      const value = reader ? d.readerMount : d.thumbsMount;
      return {
        title: reader ? t("Which disk holds the reader cache?") : t("Which disk holds covers and page previews?"),
        text: reader ? t("Pages are unpacked there while you read; it can be emptied any time.") : t("Covers are made once from your files and kept; an SSD shows them instantly."),
        body: (
          <Choice
            label={reader ? t("Which disk holds the reader cache?") : t("Which disk holds covers and page previews?")}
            value={value}
            onChange={(v) => set(reader ? { readerMount: v } : { thumbsMount: v })}
            options={[
              { value: "", label: t("The app's data folder"), hint: mounts ? `${mounts.data.path} · ${t("{free} free", { free: mounts.data.free !== null ? bytes(mounts.data.free) : "?" })}` : undefined },
              ...(mounts?.disks ?? []).map((m) => ({
                value: m.path,
                label: m.path,
                hint: [m.disk !== "unknown" ? (m.disk === "ssd" ? "SSD" : "HDD") : null, m.fstype, m.free !== null ? t("{free} free", { free: bytes(m.free) }) : null, m.writable ? null : t("not writable")].filter(Boolean).join(" · "),
                disabled: !m.writable,
              })),
            ]}
          />
        ),
        more: <p>{t("Not listed? Mount the SSD folder into the container in docker-compose (volumes) and restart it:")}<Snippet text={volumeSnippet(reader ? "/reader-cache" : "/thumbs")} /></p>,
      };
    }
    if (id === "mode") return modeScreen();
    if (id === "kinds") return kindsScreen();
    if (id.startsWith("lib:")) return libScreen(id.slice(4) as Kind);
    if (id === "articles")
      return {
        title: t("Turn on Articles?"),
        text: t("A read-later section for web pages: save a page (by its address, with a button in your browser, or by dropping a Markdown or MHTML file into its folder), read it here, download it as EPUB, send it to a Kindle or read it on an e-reader."),
        body: (
          <>
            <YesNo label={t("Turn on Articles?")} value={d.articles} onChange={(v) => set({ articles: v })} yes={t("Yes, turn on Articles")} no={t("No, not now")} />
            {d.articles && (
              <>
                <Toggle
                  className="mt"
                  label={t("Fetch saved pages and their pictures")}
                  hint={t("The server then fetches a page and its pictures only when someone saves one; never its links, never again later.")}
                  checked={d.articleFetch}
                  onChange={(v) => set({ articleFetch: v })}
                />
                {p?.articles_path && <p className="small muted">{t("Folder: {path} (with an Inbox folder for dropped files)", { path: p.articles_path })}</p>}
              </>
            )}
          </>
        ),
        more: <p>{t("Not now: nothing is made. An administrator can add an Articles library later in Admin → Libraries.")}</p>,
      };
    if (id === "watch_later")
      return {
        title: t("Turn on the YouTube section? (experimental)"),
        text: t("A section for YouTube videos you want to watch later: an administrator saves a video (its address, or a button in the browser) and the server downloads it with yt-dlp, with its subtitles; you watch it here, take notes and can have the AI summarise it."),
        body: (
          <>
            <div className="alert small" data-testid="setup-watch-warning">
              <b>{t("Experimental.")}</b>{" "}
              {t("Downloading videos from YouTube with yt-dlp may be against YouTube's terms of service and, depending on the video and where you live, the law. Check both: you are responsible for using it. It needs frequent updates of the app (YouTube changes often).")}
            </div>
            <YesNo label={t("Turn on the YouTube section? (experimental)")} value={d.watchLater} onChange={(v) => set({ watchLater: v })}
                   yes={t("Yes, I understand: turn it on")} no={t("No, not now")} />
            {d.watchLater && (
              <>
                <div className="mt">
                  <div className="strong">{t("List style")}</div>
                  <div className="segmented small" role="radiogroup" aria-label={t("List style")}>
                    {WATCH_STYLES.map((x) => (
                      <button key={x.id} type="button" role="radio" aria-checked={d.watchStyle === x.id}
                              className={cx(d.watchStyle === x.id && "active")} onClick={() => set({ watchStyle: x.id })}>
                        {t(x.label)}
                      </button>
                    ))}
                  </div>
                  <p className="small muted">{t(WATCH_STYLES.find((x) => x.id === d.watchStyle)?.hint ?? "")}</p>
                </div>
                {p?.watch_later_path && <p className="small muted">{t("Folder: {path}", { path: p.watch_later_path })}</p>}
              </>
            )}
          </>
        ),
        more: <p>{t("Not now: nothing is made and nothing is downloaded. An administrator can add a YouTube library later in Admin → Libraries.")}</p>,
      };
    if (id === "dump") return folderScreen("dump");
    if (id === "trash") return folderScreen("trash");
    if (id === "polling")
      return {
        title: t("Check network folders for changes regularly?"),
        text: t("A network share does not tell the app about new files. The app can look for changes every 10 minutes instead."),
        body: <YesNo label={t("Check network folders for changes regularly?")} value={d.polling} onChange={(v) => set({ polling: v })} yes={t("Yes, check regularly")} no={t("No, I press “Scan for changes” myself")} />,
      };
    if (id === "scan")
      return {
        title: t("Read the files that are already there?"),
        text: t("Reading a big collection takes a while and keeps the disks busy."),
        body: <YesNo label={t("Read the files that are already there?")} value={d.scanNow} onChange={(v) => set({ scanNow: v })} yes={t("Yes, start now")} no={t("Tonight (at 3:00)")} />,
      };
    if (id === "ai_type")
      return {
        title: t("Should an AI help fill in the details?"),
        text: t("An AI can read names and covers and propose series, numbers and descriptions. In the Dump you confirm what it proposes."),
        body: (
          <>
          <Choice
            label={t("Should an AI help fill in the details?")}
            value={d.aiType}
            onChange={(v) => set({ aiType: v })}
            options={[
              { value: "none", label: t("No AI for now"), hint: t("Everything works without it; you can add one later.") },
              { value: "api", label: t("An online service"), hint: t("OpenAI, Anthropic, OpenRouter, Azure or your ChatGPT plan.") },
              { value: "local", label: t("My own AI at home"), hint: t("Ollama or LM Studio; nothing leaves your network.") },
            ]}
          />
          {d.aiType !== "none" && (
            <>
              <p className="strong">{t("When should the AI check what a Dump file is (a book, a comic, a manga)?")}</p>
              <Choice
                label={t("When should the AI check what a Dump file is (a book, a comic, a manga)?")}
                value={d.aiKindVote}
                onChange={(v) => set({ aiKindVote: v })}
                options={KIND_VOTE_MODES.map((v) => ({ value: v, label: kindVoteLabel(v, t), hint: kindVoteHint(v) }))}
              />
              <Toggle
                className="mt"
                label={t("Fill in what is missing in new items by itself")}
                hint={t("The AI writes into new comics, manga and books without asking, and every new file is a request to it, which a paid service charges for. It fills in the title, date, publisher, description, writers and artists, for a book also its series and language, where they are missing or only guessed from the file name. It never changes a field you edited. Off: the AI only proposes.")}
                checked={d.aiFill}
                onChange={(v) => set({ aiFill: v })}
              />
            </>
          )}
          </>
        ),
        more: <p>{t("What is sent to the AI: the file name, the folder, the page count, the metadata already known and, if you allow it, the cover image.")}</p>,
      };
    if (id === "ai_provider")
      return {
        title: t("Which service?"),
        body: (
          <Choice
            label={t("Which service?")}
            value={d.apiKind}
            onChange={(v) => set({ apiKind: v, ai: { kind: v, base_url: "", model: "", api_key: "" } })}
            options={API_KINDS.map((k) => ({ value: k.id, label: t(k.name), hint: t(k.hint) }))}
          />
        ),
        onNext: async () => {
          if (draft!.ai.kind !== draft!.apiKind) set({ ai: { kind: draft!.apiKind, base_url: "", model: "", api_key: "" } });
        },
      };
    if (id === "local_mode")
      return {
        title: t("Do you already have a local AI?"),
        body: (
          <Choice
            label={t("Do you already have a local AI?")}
            value={d.localMode}
            onChange={(v) => set({ localMode: v })}
            options={[
              { value: "have", label: t("I already have one"), hint: t("Ollama, LM Studio or another OpenAI-compatible server.") },
              { value: "create", label: t("Create one for me"), hint: t("The app checks this machine and suggests a model; you add one service to docker-compose.") },
            ]}
          />
        ),
        onNext: async () => {
          if (draft!.localMode === "have" && draft!.ai.kind !== "local") set({ ai: { kind: "local", base_url: LOCAL_DEFAULT_URL, model: "", api_key: "" } });
        },
      };
    if (id === "ai_connect") return connectScreen();
    if (id === "local_machine") return machineScreen();
    if (id === "local_compose") return composeScreen();
    if (id === "local_pull") return pullScreen();
    if (id === "src_comicvine") return sourceKeyScreen("comicvine");
    if (id === "src_books")
      return {
        title: t("Look up books by ISBN?"),
        text: t("Books with an ISBN (or magazines with an ISSN) get descriptions, publishers and covers from Biblioteka Narodowa and Open Library. No key needed."),
        body: <YesNo label={t("Look up books by ISBN?")} value={d.books} onChange={(v) => set({ books: v })} />,
        more: <p>{t("Only the ISBN or ISSN is sent to data.bn.org.pl and openlibrary.org.")}</p>,
      };
    if (id === "src_google") return sourceKeyScreen("google");
    if (id === "web_search") return webSearchScreen();
    if (id === "web_connect") return webConnectScreen();
    if (id === "extras")
      return {
        title: t("Set up extras now?"),
        text: t("HTTPS, sending books to a Kindle, e-readers, backups and OCR languages. Each has good defaults and can be set later in the admin panel."),
        body: <YesNo label={t("Set up extras now?")} value={d.extras} onChange={(v) => set({ extras: v })} yes={t("Yes, show them")} no={t("Later")} />,
      };
    if (id === "x_https") return httpsScreen();
    if (id === "x_kindle") return kindleScreen();
    if (id === "x_readers") return readersScreen();
    if (id === "x_backups") return backupsScreen();
    if (id === "x_ocr") return ocrScreen();
    if (id === "tour")
      return {
        title: t("Show you around after the setup?"),
        text: t("A short tour of the app when it opens: your libraries, search, the reader, how to add files and where the settings are. You can start it again any time from the menu."),
        body: <YesNo label={t("Show you around after the setup?")} value={d.tour} onChange={(v) => set({ tour: v })} yes={t("Yes, show me around")} no={t("No, thanks")} />,
      };
    if (id === "samples") return samplesScreen();
    if (id === "src_covers")
      return {
        title: t("Find covers for audiobooks online?"),
        text: t("Audiobooks without a cover get one from a matching book or from the iTunes catalogue."),
        body: <YesNo label={t("Find covers for audiobooks online?")} value={d.covers} onChange={(v) => set({ covers: v })} />,
        more: <p>{t("Videos: subtitles by speech recognition (Whisper) can be set up later in Admin → Libraries.")}</p>,
      };
    return summaryScreen();
  }

  function accountScreen() {
    if (status!.user?.is_admin)
      return {
        title: t("Your administrator account"),
        text: t("Signed in as {name}. This account manages the library.", { name: status!.user.username }),
      };
    return {
      title: status!.has_users ? t("Sign in as the administrator") : t("Create the administrator account"),
      text: status!.has_users
        ? resume.current ? t("Your session has ended; sign in as the administrator to continue the setup where you left it.") : t("The administrator account exists already; sign in to continue the setup.")
        : t("This account manages the library. Use at least 8 characters for the password."),
      body: <AccountForm login={status!.has_users} onDone={async () => { await refetchStatus(); qc.invalidateQueries({ queryKey: ["setup-mounts"] }); next(); }} />,
      canNext: false,
    };
  }

  function modeScreen() {
    const d = draft!;
    return {
      title: t("Should the app organise your files, or leave them exactly as they are?"),
      text: t("This applies to every library made now; each library can be changed later in Admin → Libraries."),
      body: (
        <>
          <div className="setup-notes small">
            <div className="strong">{t("Leaving files in place means doing without:")}</div>
            <ul className="setup-losses">
              {IN_PLACE_LOSSES.map((line) => <li key={line}>{t(line)}</li>)}
            </ul>
          </div>
          <Choice
            label={t("How the app treats your files")}
            value={d.mode}
            onChange={(v) => set({ mode: v })}
            options={[
              { value: "managed", label: t("Organise them (recommended)"), hint: t("New files go through the Dump into tidy folders; removed files go to the trash; metadata files are written next to them.") },
              { value: "in_place", label: t("Leave them in place"), hint: t("Nothing in your folders is created, renamed, moved or deleted. The folders may even be read-only.") },
            ]}
          />
        </>
      ),
      canNext: true,
    };
  }

  function kindsScreen() {
    const d = draft!;
    return {
      title: t("Which kinds of files do you have?"),
      text: t("Each kind gets its own library. More can be added later in Admin → Libraries."),
      body: (
        <>
          <div className="setup-chips" role="group" aria-label={t("Which kinds of files do you have?")}>
            {KINDS.map((k) => {
              const on = d.kinds.includes(k);
              return (
                <button key={k} type="button" aria-pressed={on} className={cx("setup-chip", on && "active")} title={t(KIND_HINTS[k])}
                  onClick={() => set({ kinds: on ? d.kinds.filter((x) => x !== k) : KINDS.filter((x) => x === k || d.kinds.includes(x)) })}>
                  {on && <Check size={14} />} {t(KIND_NAMES[k])}
                </button>
              );
            })}
          </div>
          {mounts?.library.in_container && (
            <div className="alert alert-warn small">
              {t("The collection folder {path} is inside the container, not on your disk. Mount your collection there, then restart the container (docker compose up -d):", { path: mounts.library.path })}
              <Snippet text={volumeSnippet(mounts.library.path)} />
            </div>
          )}
        </>
      ),
      canNext: d.kinds.length > 0,
    };
  }

  function libScreen(kind: Kind) {
    const d = draft!;
    return {
      title: t("Where are your {kind}?", { kind: t(KIND_NAMES[kind]).toLowerCase() }),
      text: inPlace(d)
        ? t("“Next step” takes the folder below. It must exist already: the app only reads it.")
        : t("“Next step” takes the folder below. A folder that does not exist yet is created."),
      body: <LibFolder kind={kind} draft={d} set={set} prefills={p} mounts={mounts} check={check} onNetwork={(v) => { if (!!d.network[kind] !== v) set({ network: { ...d.network, [kind]: v } }); }} />,
      canNext: !!d.paths[kind]?.trim() && folderUsable(check, inPlace(d)),
    };
  }

  function folderScreen(which: "dump" | "trash") {
    const d = draft!;
    const value = which === "dump" ? d.dumpPath : d.trashPath;
    return {
      title: which === "dump" ? t("Where should the Dump be?") : t("Where should the trash be?"),
      text: which === "dump" ? t("The inbox for new files. Put it on the same disk as your libraries.") : t("Removed files wait here until you empty it. It must be on the same disk as a library."),
      body: <FolderField value={value} onChange={(v) => set(which === "dump" ? { dumpPath: v } : { trashPath: v })} check={check} mounts={mounts} which={which} />,
      more: which === "dump" ? <p>{t("Drop files into the Dump (or upload them in the app). The app proposes where each one belongs; nothing moves until you accept. Subfolders like Dump/Manga or Dump/Books tell the app the kind.")}</p> : undefined,
      canNext: !!value.trim() && folderUsable(check),
    };
  }

  function connectScreen() {
    const ai = draft!.ai;
    // an online service needs its key (also after a reload, which never keeps it)
    return { title: t("Connect {name}", { name: providerName(ai.kind) }), body: <AiConnect draft={draft!} set={set} />, canNext: (!!ai.model || ai.kind === "anthropic") && (!KEY_KINDS.includes(ai.kind) || !!ai.api_key.trim()) };
  }

  function machineScreen() {
    return { title: t("Which model should run here?"), body: <MachineStep draft={draft!} set={set} jump={go} />, canNext: !!draft!.localConfig };
  }

  function composeScreen() {
    return { title: t("Add Ollama next to RealLibrary"), text: t("Add this service to your docker-compose.yml and run docker compose up -d. The app checks every few seconds whether it answers."), body: <ComposeStep draft={draft!} set={set} />, more: <OllamaWithoutDocker />, canNext: true };
  }

  function pullScreen() {
    return { title: t("Download the model"), body: <PullStep draft={draft!} set={set} />, canNext: draft!.ai.kind === "local" && !!draft!.ai.model };
  }

  function sourceKeyScreen(which: "comicvine" | "google") {
    const d = draft!;
    const cv = which === "comicvine";
    const on = cv ? d.comicvine : d.google;
    return {
      title: cv ? t("Use ComicVine for comics?") : t("Use Google Books too?"),
      text: cv ? t("ComicVine knows almost every comic: descriptions, creators, story arcs. It needs a free key.") : t("Google Books adds descriptions and covers for books; optional, with your own free key."),
      body: (
        <>
          <YesNo label={cv ? t("Use ComicVine for comics?") : t("Use Google Books too?")} value={on} onChange={(v) => set(cv ? { comicvine: v } : { google: v })} />
          {on && <KeyField which={which} value={cv ? d.comicvineKey : d.googleKey} onChange={(v) => set(cv ? { comicvineKey: v } : { googleKey: v })} envSet={cv && !!p?.comicvine_key_set} />}
        </>
      ),
      // "Yes" needs a key, unless the environment gives ComicVine one (an empty field keeps it)
      canNext: !on || !!(cv ? d.comicvineKey : d.googleKey).trim() || (cv && !!p?.comicvine_key_set),
      more: cv ? (
        <p>{t("Get a key: sign up at comicvine.gamespot.com, then open comicvine.gamespot.com/api and copy your key. The app keeps under ComicVine's hourly limits by itself.")}</p>
      ) : (
        <p>{t("Get a key in the Google Cloud console: create a project, enable the Books API, then create an API key under Credentials.")}</p>
      ),
    };
  }

  function webSearchScreen() {
    const d = draft!;
    return {
      title: t("Should the AI search the web?"),
      text: t("{name} cannot search the web by itself. With a search service the AI can look up what it does not know (a publisher, a year, a description) and shows the pages it used.", { name: aiKindOf(d) === "local" ? t("A local model") : providerName(aiKindOf(d)) }),
      body: (
        <Choice
          label={t("Should the AI search the web?")}
          value={d.webSearch}
          onChange={(v) => set({ webSearch: v })}
          options={[
            { value: "none", label: t("No"), hint: t("The AI answers from what it knows.") },
            { value: "searxng", label: "SearXNG", hint: t("Free, runs on your server next to RealLibrary (one more docker-compose service); it asks public search engines for you.") },
            { value: "brave", label: "Brave Search", hint: t("An online search API with your own key; paid per search after the monthly free credits.") },
          ]}
        />
      ),
      more: <p>{t("What is sent: a short search query the AI writes from the file and series names (never the cover). The results (titles, addresses, short snippets) go to your AI. Searches count towards the daily limit in Admin → Metadata and AI.")}</p>,
    };
  }

  function webConnectScreen() {
    const d = draft!;
    const brave = d.webSearch === "brave";
    return {
      title: brave ? t("Connect Brave Search") : t("Connect SearXNG"),
      text: brave ? t("Paste your Brave Search API key and test it.") : t("Add SearXNG to docker-compose, switch on its JSON format, then test the address."),
      body: (
        <>
          {!brave && <SearxngHowTo />}
          <WebSearchService
            value={{ kind: brave ? "brave" : "searxng", url: d.web.url, api_key: d.web.api_key, max_results: d.web.max_results }}
            onChange={(v) => set({ web: { url: v.url, api_key: v.api_key, max_results: v.max_results } })}
            testPath="/setup/web-search/test"
          />
        </>
      ),
      more: brave ? <BraveHowTo /> : <p>{t("SearXNG elsewhere on your network works too: paste its address. If the test says the JSON format is off, add json under search: formats: in its settings.yml and restart it.")}</p>,
      canNext: brave ? !!d.web.api_key.trim() : !!d.web.url.trim(),
    };
  }

  function httpsScreen() {
    const d = draft!;
    return {
      title: t("How do you open the app?"),
      text: t("HTTPS encrypts the connection. Choose what fits; it can be changed later in Admin → System → HTTPS."),
      body: (
        <>
        <Choice
          label={t("How do you open the app?")}
          value={d.https}
          onChange={(v) => set({ https: v })}
          options={[
            { value: "off", label: t("Plain http at home"), hint: t("Nothing to set up; fine inside your home network.") },
            { value: "self_signed", label: t("The app's own certificate (HTTPS)"), hint: t("The app makes a certificate for this address and switches to port {port}, which the container must publish; browsers warn about it once.", { port: p?.https_port ?? 8443 }) },
            { value: "proxy", label: t("Behind my reverse proxy (it does HTTPS)"), hint: t("Caddy, nginx, Traefik or similar serve the app over https; the sign-in cookie is then sent over https only.") },
          ]}
        />
        {d.https === "self_signed" && (
          <div className="alert alert-warn small">
            {t("In a container: publish port {port} before you press Finish (in docker-compose.yml, under ports:), or the app cannot be opened afterwards.", { port: p?.https_port ?? 8443 })}
            <Snippet text={`ports:\n  - "${p?.https_port ?? 8443}:${p?.https_listen_port ?? 8443}"`} />
          </div>
        )}
        {/* Finish refuses it over plain http (the server's own words) */}
        {d.https === "proxy" && window.location.protocol !== "https:" && (
          <div className="alert alert-warn small">{t("Open the app through its HTTPS address first: over plain http the browser would drop the secure sign-in cookie and nobody could sign in any more.")}</div>
        )}
        </>
      ),
      more: (
        <>
          <p>{t("The app's own certificate: made for the address in your browser now ({host}) and localhost, valid about two years. After Finish the app restarts and opens at the https address. Locked out? docker exec reallibrary python -m app.manage https off && docker restart reallibrary", { host: window.location.hostname })}</p>
          <p>{t("Reverse proxy: also add the proxy's address under Admin → System → HTTPS → Trusted proxies, so the app knows the request came over https.")}</p>
          {!p?.https_supervised && <p className="warn-text">{t("This app does not run under its own start script (python -m app.serve), so it cannot switch to HTTPS by itself; the certificate is made and used at the next start that way.")}</p>}
        </>
      ),
    };
  }

  function kindleScreen() {
    const d = draft!;
    return {
      title: t("Send books to a Kindle by e-mail?"),
      text: t("“Send to Kindle” e-mails a book to your Kindle address; it needs an e-mail account the app can send from (SMTP)."),
      body: (
        <>
          <YesNo label={t("Send books to a Kindle by e-mail?")} value={d.kindle} onChange={(v) => set({ kindle: v })} yes={t("Yes, set up e-mail")} no={t("Not now")} />
          {d.kindle && <SmtpFields draft={d} set={set} />}
        </>
      ),
      more: <p>{t("Add the sender address to the approved list in your Amazon account (Manage Your Content and Devices → Preferences → Personal Document Settings). Each user enters their own Kindle address in My account.")}</p>,
      canNext: !d.kindle || (!!d.smtp.host.trim() && !!d.smtp.from_addr.trim()),
    };
  }

  function readersScreen() {
    return {
      title: t("Read on an e-reader or a reading app?"),
      text: t("KOReader, Panels, Chunky and other apps can browse the library (OPDS) and KOReader can sync how far you read. Create a key for your device now, or later in My account."),
      body: <ReaderKey draft={draft!} set={set} username={status!.user?.username ?? ""} />,
    };
  }

  function backupsScreen() {
    const d = draft!;
    return {
      title: t("How often should the app back up its database?"),
      text: t("A backup is a copy of the database (your library's catalogue, reading progress and settings) in the data folder; your files are not copied."),
      body: (
        <div className="setup-fields">
          <label className="field">
            <span>{t("Back up every (days, 0 = never)")}</span>
            <input type="number" min={0} max={365} value={d.backupDays} onChange={(e) => set({ backupDays: Math.max(0, Number(e.target.value) || 0) })} />
          </label>
          <label className="field">
            <span>{t("Keep the newest backups")}</span>
            <input type="number" min={1} max={365} value={d.backupKeep} onChange={(e) => set({ backupKeep: Math.max(1, Number(e.target.value) || 1) })} />
          </label>
        </div>
      ),
      more: <p>{t("Backups are in the data folder (backups/); copy them to another disk now and then. A backup holds the keys you saved, so keep it private.")}</p>,
    };
  }

  function ocrScreen() {
    const d = draft!;
    const langs = p?.ocr_available ?? ["eng", "pol", "jpn"];
    return {
      title: t("Which languages are your comics in?"),
      text: t("The app reads the small print of a page (OCR) to find what an omnibus collects; it reads only the languages ticked here."),
      body: (
        <div className="setup-chips" role="group" aria-label={t("Which languages are your comics in?")}>
          {langs.map((code) => {
            const on = d.ocrLangs.includes(code);
            return (
              <button key={code} type="button" aria-pressed={on} className={cx("setup-chip", on && "active")}
                onClick={() => set({ ocrLangs: on ? d.ocrLangs.filter((x) => x !== code) : langs.filter((x) => x === code || d.ocrLangs.includes(x)) })}>
                {on && <Check size={14} />} {t(OCR_NAMES[code] ?? code)}
              </button>
            );
          })}
        </div>
      ),
      more: <p>{t("These are the languages installed in this app's image. Fewer languages read faster.")}</p>,
      canNext: d.ocrLangs.length > 0,
    };
  }

  function samplesScreen() {
    const d = draft!;
    // the items a chosen library takes, with where each one would go
    const items = (status!.samples ?? []).filter((s) => d.kinds.includes(s.kind));
    const where = (s: SampleItem) => `${(d.paths[s.kind] ?? "").replace(/\/+$/, "")}/${s.dest}`;
    return {
      title: t("Add a few sample items?"),
      text: t("Free public-domain examples that come with the app, so you can try the library and the reader at once. They are copied into your libraries like any other file; nothing is downloaded, and you can trash them later."),
      body: (
        <>
          <YesNo label={t("Add a few sample items?")} value={d.samples} onChange={(v) => set({ samples: v })} yes={t("Yes, add the samples")} no={t("No, add nothing")} />
          {items.length > 0 && (
            <ul className="setup-notes setup-samples small" data-testid="setup-samples">
              {items.map((s) => (
                <li key={s.title} className="break">
                  <span className="strong">{s.title}</span> <span className="muted">({s.creators}, {s.year}, {bytes(s.size)})</span>
                  <span className="muted block">{where(s)}</span>
                </li>
              ))}
            </ul>
          )}
        </>
      ),
      more: <p>{t("Every sample is free in the United States and in the European Union. Their sources and why they are free are listed in the NOTICE file next to them in the app (backend/app/samples/NOTICE.md). A file already in that place is never replaced.")}</p>,
    };
  }

  function summaryScreen() {
    const d = draft!;
    const change = (screenId: string) => {
      setChange({ from: screenId, known: list.map((s) => s.id) });
      set({ screen: screenId });
    };
    const yes = (v: boolean) => (v ? t("Yes") : t("No"));
    // a row whose answer cannot be saved as it is (a key lost with a reload): marked, its Change goes
    // to the screen that fixes it, Finish waits
    const marks: Record<string, (typeof open)[keyof typeof open]> = { ai_type: open.ai, web_search: open.web, x_kindle: open.smtp, src_comicvine: open.comicvine, src_google: open.google };
    const groups: { title: string; rows: [string, string, string][] }[] = [
      { title: t("Welcome"), rows: [[t("Colours"), t(d.palette.charAt(0).toUpperCase() + d.palette.slice(1)), "palette"]] },
      { title: t("Account"), rows: [[t("Administrator"), status!.user?.username ?? "—", "account"], [t("Others may create accounts"), yes(d.allowRegistration), "registration"]] },
      {
        title: t("Disks"),
        rows: [
          [t("Storage"), d.storage === "all_ssd" ? t("Everything on an SSD") : t("Hard drive + SSD cache"), "storage"],
          ...(d.storage === "hdd_with_ssd_cache" ? ([[t("Reader cache"), d.readerMount || t("The app's data folder"), "reader_disk"], [t("Covers and previews"), d.thumbsMount || t("The app's data folder"), "thumbs_disk"]] as [string, string, string][]) : []),
        ],
      },
      {
        title: t("Libraries"),
        rows: [
          [t("Files"), inPlace(d) ? t("Left in place") : t("Organised by the app"), "mode"],
          ...KINDS.filter((k) => d.kinds.includes(k)).map((k) => [t(KIND_NAMES[k]), d.paths[k] ?? "", `lib:${k}`] as [string, string, string]),
          [t("Articles"), d.articles ? (d.articleFetch ? t("Yes, the server fetches saved pages") : t("Yes, without fetching")) : t("No"), "articles"],
          [t("YouTube (experimental)"), d.watchLater ? t("Yes, style: {style}", { style: t(WATCH_STYLES.find((x) => x.id === d.watchStyle)?.label ?? "") }) : t("No"), "watch_later"],
          ...(inPlace(d) ? (d.articles || d.watchLater ? ([[t("Trash"), d.trashPath, "trash"]] as [string, string, string][]) : []) : ([[t("Dump"), d.dumpPath, "dump"], [t("Trash"), d.trashPath, "trash"]] as [string, string, string][])),
          [t("Read existing files"), d.scanNow ? t("Now") : t("Tonight (at 3:00)"), "scan"],
        ],
      },
      {
        title: t("AI"),
        rows: [
          [t("AI"), d.aiType === "none" ? t("No AI for now") : !d.ai.kind ? (d.aiType === "api" ? t("An online service") : t("My own AI at home")) : `${providerName(d.ai.kind)}${d.ai.model ? ` · ${d.ai.model}` : ""}`, "ai_type"],
          ...(d.aiType !== "none" ? ([[t("Fills in new items by itself"), yes(d.aiFill), "ai_type"]] as [string, string, string][]) : []),
          ...(asksWebSearch(d) ? ([[t("Web search"), d.webSearch === "none" ? t("No") : d.webSearch === "brave" ? "Brave Search" : `SearXNG · ${d.web.url}`, "web_search"]] as [string, string, string][]) : []),
        ],
      },
      {
        title: t("Sources"),
        rows: [
          ["ComicVine", yes(d.comicvine), "src_comicvine"],
          [t("Books by ISBN"), yes(d.books), "src_books"],
          ["Google Books", yes(d.google), "src_google"],
          [t("Audiobook covers"), yes(d.covers), "src_covers"],
        ],
      },
      {
        title: t("Extras"),
        rows: d.extras
          ? [
              ["HTTPS", d.https === "off" ? t("Plain http at home") : d.https === "self_signed" ? t("The app's own certificate (HTTPS)") : t("Behind my reverse proxy (it does HTTPS)"), "x_https"],
              [t("Send to Kindle"), d.kindle ? `${d.smtp.host}${d.smtp.from_addr ? ` · ${d.smtp.from_addr}` : ""}` : t("Not now"), "x_kindle"],
              [t("E-readers"), d.readerKeyName ? t("Key created for {name}", { name: d.readerKeyName }) : t("Later"), "x_readers"],
              [t("Backups"), d.backupDays ? `${tn(d.backupDays, "every day", "every {n} days")}, ${tn(d.backupKeep, "keep the newest backup", "keep the newest {n}")}` : t("Never"), "x_backups"],
              [t("OCR languages"), d.ocrLangs.map((c) => t(OCR_NAMES[c] ?? c)).join(", "), "x_ocr"],
            ]
          : [[t("Extras"), t("Later"), "extras"]],
      },
      {
        title: t("First steps"),
        rows: [
          [t("Tour of the app"), yes(d.tour), "tour"],
          ...(offersSamples(d) ? ([[t("Sample items"), yes(d.samples), "samples"]] as [string, string, string][]) : []),
        ],
      },
    ];
    return {
      title: t("Ready?"),
      text: t("Everything below can be changed later in the admin panel."),
      body: (
        <>
          {Object.keys(open).length > 0 && <div className="alert alert-warn">{t("Some answers need you again (marked below): a key is never kept in the browser, so after a reload it must be typed again.")}</div>}
          <div className="setup-summary">
            {groups.map((g) => (
              <section key={g.title}>
                <h2>{g.title}</h2>
                {g.rows.map(([label, value, target]) => {
                  const mark = marks[target];
                  return (
                    <div key={label} className="setup-summary-row">
                      <span className="muted">{label}</span>
                      <span className="break grow">
                        {value}
                        {mark && <span className="warn-text small setup-summary-mark">{t(mark.text)}</span>}
                      </span>
                      <button type="button" className={cx("btn btn-small", mark ? "btn-primary" : "btn-ghost")} onClick={() => change(mark?.screen ?? target)}>
                        {t("Change")}
                      </button>
                    </div>
                  );
                })}
              </section>
            ))}
          </div>
        </>
      ),
    };
  }
}

const OCR_NAMES: Record<string, string> = { eng: "English", pol: "Polish", jpn: "Japanese", deu: "German", fra: "French", spa: "Spanish", ita: "Italian" };

/** the AI kind for the web search question ("Create one for me": a local model before it is downloaded). */
function aiKindOf(d: Draft): string {
  return aiKind(d) || d.ai.kind;
}

function SmtpFields({ draft, set }: { draft: Draft; set: (p: Partial<Draft>) => void }) {
  const run = useRun();
  const [to, setTo] = useState("");
  const [testing, setTesting] = useState(false);
  const smtp = draft.smtp;
  const setSmtp = (patch: Partial<Draft["smtp"]>) => set({ smtp: { ...smtp, ...patch } });
  const test = async () => {
    setTesting(true);
    await run(() => api.post("/setup/smtp/test", { smtp, to }), t("Test e-mail sent"));
    setTesting(false);
  };
  return (
    <div className="setup-fields">
      <label className="field">
        <span>{t("SMTP server")}</span>
        <input value={smtp.host} onChange={(e) => setSmtp({ host: e.target.value })} placeholder="smtp.example.com" spellCheck={false} autoCapitalize="off" />
      </label>
      <div className="row gap-s wrap">
        <label className="field grow">
          <span>{t("Security")}</span>
          <select value={smtp.security} onChange={(e) => { const v = e.target.value as Draft["smtp"]["security"]; setSmtp({ security: v, port: v === "ssl" ? 465 : v === "starttls" ? 587 : 25 }); }}>
            <option value="starttls">STARTTLS</option>
            <option value="ssl">SSL/TLS</option>
            <option value="none">{t("None")}</option>
          </select>
        </label>
        <label className="field">
          <span>{t("Port")}</span>
          <input type="number" min={1} max={65535} value={smtp.port} onChange={(e) => setSmtp({ port: Number(e.target.value) || 0 })} />
        </label>
      </div>
      <label className="field">
        <span>{t("User name")}</span>
        <input value={smtp.user} onChange={(e) => setSmtp({ user: e.target.value })} autoComplete="off" spellCheck={false} autoCapitalize="off" />
      </label>
      <label className="field">
        <span>{t("Password")}</span>
        <input type="password" value={smtp.password} onChange={(e) => setSmtp({ password: e.target.value })} autoComplete="new-password" />
      </label>
      <label className="field">
        <span>{t("Sender address")}</span>
        <input type="email" value={smtp.from_addr} onChange={(e) => setSmtp({ from_addr: e.target.value })} placeholder="library@example.com" spellCheck={false} autoCapitalize="off" />
      </label>
      <div className="row gap-s wrap center-v">
        <input className="grow" type="email" value={to} onChange={(e) => setTo(e.target.value)} placeholder={t("Send a test e-mail to…")} aria-label={t("Send a test e-mail to…")} />
        <button type="button" className="btn" onClick={test} disabled={testing || !to.trim() || !smtp.host.trim() || !smtp.from_addr.trim()}>
          {testing ? <RefreshCw size={16} className="spin" /> : t("Test")}
        </button>
      </div>
    </div>
  );
}

interface CreatedKey {
  name: string;
  key?: string;
}

function ReaderKey({ draft, set, username }: { draft: Draft; set: (p: Partial<Draft>) => void; username: string }) {
  const run = useRun();
  const [name, setName] = useState(draft.readerKeyName ? "" : t("My e-reader"));
  const [created, setCreated] = useState<CreatedKey | null>(null);
  const [creating, setCreating] = useState(false);
  const origin = window.location.origin;
  // one key per press (a double click made two, and the first one's secret, shown once, was lost)
  const create = async () => {
    if (creating) return;
    setCreating(true);
    try {
      await run(async () => {
        const k = await api.post<CreatedKey>("/keys", { name: name.trim(), formats: "", lan_only: false });
        setCreated(k);
        set({ readerKeyName: k.name });
      });
    } finally {
      setCreating(false);
    }
  };
  return (
    <div className="setup-fields">
      {draft.readerKeyName && !created && <p className="ok-text small">{t("A key for {name} was created; it is listed in My account → Reading apps.", { name: draft.readerKeyName })}</p>}
      {!created && (
        <div className="row gap-s wrap">
          <input className="grow" value={name} maxLength={128} onChange={(e) => setName(e.target.value)} aria-label={t("Device name")} placeholder={t("Device name, e.g. iPad – Panels")} />
          <button type="button" className="btn" disabled={creating || !name.trim()} onClick={() => void create()}>
            {creating ? <RefreshCw size={16} className="spin" /> : t("Create key")}
          </button>
        </div>
      )}
      {created?.key && (
        <div className="key-reveal">
          <div className="strong">{t("Key for {name} — copy it now, it is shown only once", { name: created.name })}</div>
          <dl className="facts">
            <div><dt>{t("Catalog address (OPDS)")}</dt><dd><code className="break">{`${origin}/opds/`}</code></dd></div>
            <div><dt>{t("Progress sync server (KOReader Sync)")}</dt><dd><code className="break">{`${origin}/kosync`}</code></dd></div>
            <div><dt>{t("Username")}</dt><dd><code>{username}</code></dd></div>
            <div><dt>{t("Password")}</dt><dd><code className="break">{created.key}</code></dd></div>
          </dl>
          <Snippet text={`OPDS: ${origin}/opds/\nKOReader Sync: ${origin}/kosync\n${t("Username")}: ${username}\n${t("Password")}: ${created.key}`} />
          <p className="small muted">{t("KOReader: Settings → System → KOReader Sync (document matching: Binary, then Authenticate). On e-paper readers use http://, not https://: they may refuse a self-signed certificate.")}</p>
        </div>
      )}
    </div>
  );
}

function providerName(kind: string): string {
  const names: Record<string, string> = { openai: "OpenAI", anthropic: "Anthropic (Claude)", openrouter: "OpenRouter", foundry: "Azure AI Foundry", chatgpt: "ChatGPT", local: t("your local AI") };
  return names[kind] ?? kind;
}

function DiskList({ mounts }: { mounts?: Mounts }) {
  if (!mounts) return null;
  return (
    <>
      <p>{t("The disks the app can see:")}</p>
      <ul className="small">
        {[mounts.data, ...mounts.disks].map((m) => (
          <li key={m.path}>
            <code>{m.path}</code> · {m.fstype || "?"} · {m.disk === "unknown" ? t("SSD or HDD unknown") : m.disk.toUpperCase()} · {m.free !== null ? t("{free} free", { free: bytes(m.free) }) : "?"}
            {m.network && ` · ${t("network share")}`}
            {!m.writable && ` · ${t("not writable")}`}
          </li>
        ))}
      </ul>
    </>
  );
}

function AccountForm({ login, onDone }: { login: boolean; onDone: () => Promise<void> }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [password2, setPassword2] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Enter and the button follow the same rule; a request already sent is never sent twice
  const shortName = username.trim().length === 1;
  const ready = username.trim().length >= 2 && !!password;
  const edit = (fn: (v: string) => void) => (e: ChangeEvent<HTMLInputElement>) => {
    setError(null); // a corrected answer clears the old complaint
    fn(e.target.value);
  };
  const submit = async () => {
    if (busy || !ready) return;
    setError(null);
    if (!login && password !== password2) {
      setError(t("Passwords do not match."));
      return;
    }
    setBusy(true);
    try {
      await api.post(login ? "/auth/login" : "/setup/account", { username, password });
      await onDone();
    } catch (err) {
      setError(err instanceof ApiError ? serverText(err.message) : t("Something went wrong."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="setup-fields" onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); void submit(); } }}>
      <label className="field">
        <span>{t("Username")}</span>
        <input value={username} onChange={edit(setUsername)} autoComplete="username" required />
      </label>
      {shortName && <p className="small muted">{t("The user name needs at least 2 characters.")}</p>}
      <label className="field">
        <span>{t("Password")}</span>
        <input type="password" value={password} onChange={edit(setPassword)} autoComplete={login ? "current-password" : "new-password"} required />
      </label>
      {!login && (
        <label className="field">
          <span>{t("Repeat password")}</span>
          <input type="password" value={password2} onChange={edit(setPassword2)} autoComplete="new-password" required />
        </label>
      )}
      {error && <div className="alert alert-error">{error}</div>}
      <button type="button" className="btn btn-primary" disabled={busy || !ready} onClick={submit}>
        {login ? t("Sign in") : t("Create account")}
      </button>
    </div>
  );
}

function FolderField({ value, onChange, check, mounts, which }: { value: string; onChange: (v: string) => void; check: PathCheck; mounts?: Mounts; which?: "dump" | "trash" }) {
  return (
    <>
      <input className="setup-path" value={value} onChange={(e) => onChange(e.target.value)} spellCheck={false} autoCapitalize="off" aria-label={t("Folder")} />
      <PathNotes check={check} mounts={mounts} kind={which} />
    </>
  );
}

function LibFolder({ kind, draft, set, prefills, mounts, check, onNetwork }: { kind: Kind; draft: Draft; set: (p: Partial<Draft>) => void; prefills: Prefills | null; mounts?: Mounts; check: PathCheck; onNetwork: (v: boolean) => void }) {
  const value = draft.paths[kind] ?? "";
  const info = check.info;
  const root = usePathCheck(prefills?.library_dir ?? "").info;
  const found = (root?.suggestions ?? []).filter((s) => s.kind === kind && s.path !== value);
  const network = info ? info.network : null;
  const report = useRef(onNetwork);
  report.current = onNetwork;
  useEffect(() => {
    if (network !== null) report.current(network);
  }, [network]);
  return (
    <>
      <input className="setup-path" value={value} onChange={(e) => set({ paths: { ...draft.paths, [kind]: e.target.value } })} spellCheck={false} autoCapitalize="off" aria-label={t("Folder")} />
      {found.length > 0 && (
        <div className="row gap-s wrap center-v small">
          <span className="muted">{t("Found:")}</span>
          {found.map((s) => (
            <button key={s.path} type="button" className="btn btn-small" onClick={() => set({ paths: { ...draft.paths, [kind]: s.path } })}>
              {s.path}
            </button>
          ))}
        </div>
      )}
      <PathNotes check={check} mounts={mounts} readOnly={inPlace(draft)} />
      {info?.network && (
        <p className="muted small">
          {inPlace(draft)
            ? t("This folder is on a network share: the app checks it for changes every few hours and at night (Admin → Libraries).")
            : t("This folder is on a network share; the app will ask how to notice new files there.")}
        </p>
      )}
    </>
  );
}

function KeyField({ which, value, onChange, envSet }: { which: "comicvine" | "google"; value: string; onChange: (v: string) => void; envSet: boolean }) {
  const run = useRun();
  const [testing, setTesting] = useState(false);
  const test = async () => {
    setTesting(true);
    await run(() => api.post(which === "comicvine" ? "/admin/comicvine/test" : "/admin/google-books/test", { api_key: value || null }), t("The key works"));
    setTesting(false);
  };
  return (
    <div className="setup-fields">
      <label className="field">
        <span>{t("API key")}</span>
        <div className="row gap-s">
          <input className="grow" type="password" autoComplete="off" value={value} onChange={(e) => onChange(e.target.value)} placeholder={envSet ? t("A key from the environment is set; paste another to replace it") : t("Paste the key")} />
          <button type="button" className="btn" onClick={test} disabled={testing || (!value && !envSet)}>
            {testing ? <RefreshCw size={16} className="spin" /> : t("Test")}
          </button>
        </div>
      </label>
    </div>
  );
}

const keyHelp = (kind: string): ReactNode => ({
  openai: <>{t("Create a key at")} <a href="https://platform.openai.com/api-keys" target="_blank" rel="noreferrer">platform.openai.com/api-keys</a>. {t("Usage is billed by OpenAI per request.")}</>,
  anthropic: <>{t("Create a key in the Anthropic console:")} <a href="https://console.anthropic.com" target="_blank" rel="noreferrer">console.anthropic.com</a> (API Keys). {t("Usage is billed by Anthropic per request.")}</>,
  openrouter: <>{t("Sign in at openrouter.ai, open Keys and create a key:")} <a href="https://openrouter.ai/keys" target="_blank" rel="noreferrer">openrouter.ai/keys</a>. {t("Add credits, or pick a free model (free models have low daily limits).")}</>,
  foundry: <>{t("In the Azure portal open your Azure AI Foundry (Azure OpenAI) resource: the endpoint and the key are under Keys and Endpoint. The deployment name is in the Foundry portal (ai.azure.com) under Deployments.")}</>,
})[kind];

function AiConnect({ draft, set }: { draft: Draft; set: (p: Partial<Draft>) => void }) {
  const ai = draft.ai;
  const [models, setModels] = useState<string[] | null>(null);
  const [details, setDetails] = useState<OpenRouterModel[] | null>(null);
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const setAi = (patch: Partial<Draft["ai"]>) => set({ ai: { ...ai, ...patch } });
  const test = async () => {
    setTesting(true);
    setResult(null);
    try {
      const r = await api.post<{ ok: boolean; models: string[]; details?: OpenRouterModel[]; error?: string }>("/setup/ai/test", { kind: ai.kind, base_url: ai.base_url, api_key: ai.api_key });
      if (r.ok) {
        setModels(r.models);
        setDetails(r.details ?? null);
        setResult({ ok: true, text: t("Connected — {n} models available", { n: r.models.length }) });
      } else setResult({ ok: false, text: serverText(r.error ?? "") });
    } catch (err) {
      setResult({ ok: false, text: err instanceof ApiError ? serverText(err.message) : t("Something went wrong.") });
    } finally {
      setTesting(false);
    }
  };
  const local = ai.kind === "local";
  return (
    <div className="setup-fields">
      {ai.kind === "chatgpt" && <ChatGPTConnect />}
      {local && (
        <>
          <div className="row gap-s wrap">
            <button type="button" className="btn btn-small" onClick={() => setAi({ base_url: "http://host.docker.internal:11434/v1" })}>Ollama</button>
            <button type="button" className="btn btn-small" onClick={() => setAi({ base_url: "http://host.docker.internal:1234/v1" })}>LM Studio</button>
          </div>
          <label className="field">
            <span>{t("Server address")}</span>
            <input value={ai.base_url} onChange={(e) => setAi({ base_url: e.target.value })} spellCheck={false} autoCapitalize="off" />
          </label>
          <details className="setup-more">
            <summary>{t("How to set it up")}</summary>
            <p><b>Ollama:</b> {t("install it from ollama.com, run “ollama pull <model>”, and let it listen on the network (OLLAMA_HOST=0.0.0.0); it uses port 11434. Address: http://host.docker.internal:11434/v1 (the same computer) or http://<computer>:11434/v1.")}</p>
            <p><b>LM Studio:</b> {t("download it from lmstudio.ai, load a model, open the Developer tab, start the server and switch on “Serve on Local Network”; it uses port 1234. Address: http://host.docker.internal:1234/v1 or http://<computer>:1234/v1.")}</p>
          </details>
        </>
      )}
      {ai.kind === "foundry" && (
        <label className="field">
          <span>{t("Endpoint")}</span>
          <input value={ai.base_url} onChange={(e) => setAi({ base_url: e.target.value })} placeholder="https://<resource>.openai.azure.com" spellCheck={false} autoCapitalize="off" />
        </label>
      )}
      {ai.kind !== "chatgpt" && (
        <label className="field">
          <span>{t("API key")}{local && ` (${t("usually not needed")})`}</span>
          <input type="password" autoComplete="off" value={ai.api_key} onChange={(e) => setAi({ api_key: e.target.value })} placeholder={t("Paste the key")} />
        </label>
      )}
      {keyHelp(ai.kind) && <p className="small muted">{keyHelp(ai.kind)}</p>}
      <div className="row gap-s center-v wrap">
        <button type="button" className="btn" onClick={test} disabled={testing}>
          {testing ? <RefreshCw size={16} className="spin" /> : t("Test and list models")}
        </button>
        {result && <span className={cx("small", result.ok ? "ok-text" : "warn-text")}>{result.text}</span>}
      </div>
      {details ? (
        <OpenRouterModels models={details} value={ai.model} onChange={(m) => setAi({ model: m })} />
      ) : ai.kind === "foundry" || !models ? (
        <label className="field">
          <span>{ai.kind === "foundry" ? t("Deployment") : t("Model")}</span>
          <input value={ai.model} onChange={(e) => setAi({ model: e.target.value })} placeholder={ai.kind === "anthropic" ? "claude-opus-5-5" : ""} spellCheck={false} autoCapitalize="off" list="setup-models" />
          {models && (
            <datalist id="setup-models">
              {models.map((m) => <option key={m} value={m} />)}
            </datalist>
          )}
        </label>
      ) : (
        <label className="field">
          <span>{t("Model")}</span>
          <select value={ai.model} onChange={(e) => setAi({ model: e.target.value })}>
            <option value="">—</option>
            {models.map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        </label>
      )}
      <p className="small muted">{t(WEB_SEARCH[ai.kind] ?? WEB_SEARCH.local)}</p>
      <details className="setup-more">
        <summary>{t("What is sent and what it costs")}</summary>
        <p>{t("For each item: the file name, the folder, the page count, the metadata already known and, if you allow it, the cover image. Nothing else from your library.")}</p>
        <p>{local ? t("A local AI costs nothing and nothing leaves your network.") : ai.kind === "chatgpt" ? t("Uses the limits of your ChatGPT plan.") : t("Online services bill per request; filling a big collection can cost a few dollars. Limits and prices are shown in Admin → Metadata and AI.")}</p>
      </details>
    </div>
  );
}

function MachineStep({ draft, set, jump }: { draft: Draft; set: (p: Partial<Draft>) => void; jump: (id: string) => void }) {
  const { data, isLoading } = useQuery({ queryKey: ["setup-machine"], queryFn: () => api.get<Machine>("/setup/machine") });
  if (isLoading || !data) return <p className="muted">{t("Checking this machine…")}</p>;
  const gpu = data.gpu.nvidia || data.gpu.dri;
  return (
    <>
      <p className="setup-lead">
        {t("This machine gives RealLibrary {ram} of memory and {cpus} processor cores; the AI you create runs here too.", { ram: gb(data.memory.total), cpus: data.cpus ?? "?" })}{" "}
        {gpu ? t("A graphics device is visible (it may speed the AI up; inside a container this cannot be certain).") : t("No graphics card detected (inside a container this cannot be certain): the AI runs on the processor, slowly.")}
      </p>
      {data.can_create ? (
        <Choice
          label={t("Which model should run here?")}
          value={draft.localConfig}
          onChange={(v) => set({ localConfig: v })}
          options={data.configs.map((c) => ({
            value: c.id,
            label: `${t(c.name)} · ${c.model}`,
            disabled: c.status === "not_supported",
            badge: c.status === "recommended" ? <span className="fmt">{t("Recommended")}</span> : c.status === "not_supported" ? <span className="fmt warn-text">{t("Not supported")}</span> : null,
            hint: `${reasonText(c, data.ram_gb)} ${t(c.good_for)} ${t(c.limits)} ${t("Download {n} GB.", { n: c.download_gb })}`,
          }))}
        />
      ) : (
        <div className="setup-fallback">
          <p className="strong">{t("This machine has too little memory for a local AI (at least {n} GB).", { n: data.configs[0]?.min_ram_gb ?? 8 })}</p>
          <div className="setup-choices">
            <button type="button" className="setup-choice" onClick={() => { set({ aiType: "api", apiKind: "chatgpt", ai: { kind: "chatgpt", base_url: "", model: "", api_key: "" } }); jump("ai_connect"); }}>
              <span className="setup-choice-text"><span className="strong">{t("Use your ChatGPT subscription (experimental)")}</span></span>
            </button>
            <button type="button" className="setup-choice" onClick={() => { set({ aiType: "api" }); jump("ai_provider"); }}>
              <span className="setup-choice-text"><span className="strong">{t("Use an online service")}</span><span className="muted small block">OpenAI, Anthropic, OpenRouter, Azure AI Foundry</span></span>
            </button>
            <button type="button" className="setup-choice" onClick={() => { set({ localMode: "have", ai: { kind: "local", base_url: "", model: "", api_key: "" } }); jump("ai_connect"); }}>
              <span className="setup-choice-text"><span className="strong">{t("Use a stronger computer of yours")}</span><span className="muted small block">{t("Install Ollama or LM Studio there, open it to the network, download a model, then paste its address here.")}</span></span>
            </button>
          </div>
        </div>
      )}
    </>
  );
}

/** The marking of a local AI configuration in the reader's language (the server sends the same in English). */
function reasonText(c: LocalConfig, have: number | null): string {
  if (c.status === "recommended") return t("Fits in your {have} GB with room for the app and the operating system.", { have: have ?? "?" });
  if (c.status === "supported") return t("Fits in your {have} GB.", { have: have ?? "?" });
  if (c.status === "not_supported") return t("Needs {n} GB, you have {have} GB.", { n: c.min_ram_gb, have: have ?? "?" });
  return t("The memory could not be read.");
}

function OllamaWithoutDocker() {
  return (
    <p>
      {t("Without Docker: install Ollama on this computer from ollama.com, start it with OLLAMA_HOST=0.0.0.0 so the container can reach it, and use the address http://host.docker.internal:11434/v1 below.")}
    </p>
  );
}

interface OllamaStatus {
  reachable: boolean;
  version: string | null;
  models: string[];
  error: string | null;
}

/** the value once it has stopped changing for ``ms`` (a check per address, not per keystroke) */
function useSettled<T>(value: T, ms = 600): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(value), ms);
    return () => window.clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

function ComposeStep({ draft, set }: { draft: Draft; set: (p: Partial<Draft>) => void }) {
  const url = useSettled(draft.ollamaUrl);
  const { data, refetch, isFetching } = useQuery({
    queryKey: ["setup-ollama", url],
    queryFn: () => api.get<OllamaStatus>(`/setup/ollama/status?url=${encodeURIComponent(url)}`),
    refetchInterval: (q) => (q.state.data?.reachable ? false : 5000),
  });
  return (
    <div className="setup-fields">
      <Snippet text={OLLAMA_COMPOSE} />
      <label className="field">
        <span>{t("Ollama address")}</span>
        <input value={draft.ollamaUrl} onChange={(e) => set({ ollamaUrl: e.target.value })} spellCheck={false} autoCapitalize="off" />
      </label>
      <div className="row gap-s center-v">
        <button type="button" className="btn btn-small" onClick={() => refetch()} disabled={isFetching}>
          {isFetching ? <RefreshCw size={14} className="spin" /> : t("Check now")}
        </button>
        <span className={cx("small", data?.reachable ? "ok-text" : "muted")}>
          {data?.reachable ? t("Ollama {v} answers.", { v: data.version ?? "" }) : t("Not answering yet; checking every few seconds.")}
        </span>
      </div>
    </div>
  );
}

interface PullState {
  state: "idle" | "running" | "done" | "error";
  model?: string;
  status?: string;
  completed?: number;
  total?: number;
  error?: string | null;
}

function PullStep({ draft, set }: { draft: Draft; set: (p: Partial<Draft>) => void }) {
  const { data: machine } = useQuery({ queryKey: ["setup-machine"], queryFn: () => api.get<Machine>("/setup/machine") });
  const config = machine?.configs.find((c) => c.id === draft.localConfig);
  const model = config?.model ?? "";
  const { data: ollama } = useQuery({ queryKey: ["setup-ollama", draft.ollamaUrl], queryFn: () => api.get<OllamaStatus>(`/setup/ollama/status?url=${encodeURIComponent(draft.ollamaUrl)}`) });
  // the download's state is asked on arrival too (a reload while it runs shows its progress)
  const { data: pull, refetch: refetchPull } = useQuery({
    queryKey: ["setup-pull"],
    queryFn: () => api.get<PullState>("/setup/ollama/pull"),
    refetchInterval: (q) => (q.state.data?.state === "running" ? 1000 : false),
  });
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
  const start = async () => {
    if (starting) return;
    setStarting(true);
    setStartError(null);
    try {
      const r = await api.post<PullState>("/setup/ollama/pull", { url: draft.ollamaUrl, model });
      // a refusal (another download runs) comes back with its reason
      if (r?.state === "error" && r.error) setStartError(serverText(r.error));
    } catch (err) {
      setStartError(err instanceof ApiError ? serverText(err.message) : t("Something went wrong."));
    } finally {
      setStarting(false);
      void refetchPull();
    }
  };
  const other = pull?.state === "running" && !!pull.model && pull.model !== model;
  const have = !!model && (ollama?.models ?? []).some((m) => m === model || m === `${model}:latest`);
  const done = have || (pull?.state === "done" && pull.model === model);
  useEffect(() => {
    if (done && (draft.ai.kind !== "local" || draft.ai.model !== model)) set({ ai: { kind: "local", base_url: draft.ollamaUrl, model, api_key: "" } });
  }, [done, model, draft.ai, draft.ollamaUrl, set]);
  const percent = pull?.total ? Math.round(((pull.completed ?? 0) / pull.total) * 100) : 0;
  return (
    <div className="setup-fields">
      <p className="setup-lead">{t("The app downloads {model} into your Ollama ({n} GB) and then uses it.", { model, n: config?.download_gb ?? "?" })}</p>
      {done ? (
        <p className="ok-text">{t("{model} is ready.", { model })}</p>
      ) : (
        <>
          <button type="button" className="btn btn-primary" disabled={starting || pull?.state === "running" || !model} onClick={() => void start()}>
            {starting ? <RefreshCw size={16} className="spin" /> : pull?.state === "error" || startError ? t("Try again") : t("Download {model}", { model })}
          </button>
          {startError && <div className="alert alert-error small">{startError}</div>}
          {pull?.state === "running" && (
            <div>
              {other && <p className="small warn-text">{t("{model} is being downloaded now; this one can start when it ends.", { model: pull.model })}</p>}
              <div className="setup-bar big" role="progressbar" aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}><span style={{ width: `${percent}%` }} /></div>
              <p className="small muted">{pull.status} {pull.total ? `· ${bytes(pull.completed ?? 0)} / ${bytes(pull.total)}` : ""}</p>
            </div>
          )}
          {pull?.state === "error" && !startError && (pull.model === model || !pull.model) && <div className="alert alert-error small">{serverText(pull.error ?? "")}</div>}
        </>
      )}
    </div>
  );
}
