// Admin -> Settings: the AI provider cards, web search and the ChatGPT sign-in (moved out of pages/AdminPage.tsx in
// 0.90; part of the Settings chunk, pages/admin/Settings.tsx).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronUp, RefreshCw, Save, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import { api, serverText, type AiKind, type AiProviderEntry, type OpenRouterModel, type Settings, type WebSearchExternal, type WebSearchMode } from "../../api";
import WebSearchService, { BraveHowTo, SearxngHowTo, type ExternalDraft } from "../../components/WebSearchService";
import OpenRouterModels from "../../components/OpenRouterModels";
import { AI_KIND_LABELS } from "../../components/AiProviderChooser";
import { Confirm } from "../../components/Modal";
import { useRun, useToast } from "../../components/Toast";
import { t } from "../../i18n";
import { cx, dateTime } from "../../util";
import { webSearchWhyNot } from "../../settingsSummary";
import { isChanged } from "../../settingsRegistry";
import { InactiveReason, NumberSetting, reg, Toggle, type AiProviderInput, type SaveSettings } from "../../components/SettingControls";

// --- AI ------------------------------------------------------------------------------------------

export const AI_KINDS: AiKind[] = ["local", "anthropic", "openai", "openrouter", "foundry", "chatgpt"];

/** 0.43: kinds that can search the web (services/web_search.py); a local model never does */
export const WEB_SEARCH_KINDS: AiKind[] = ["openai", "chatgpt", "anthropic", "openrouter"];
/** kinds that need a key (shown as "no API key" without one) */
export const KEY_KINDS: AiKind[] = ["anthropic", "openai", "foundry", "openrouter"];

/** 0.46: the jobs' shares of the daily web searches (web_search.JOB_SHARES, sent with the settings) */
const SHARE_NAMES: Record<string, string> = {
  ai_fill: "filling in new comics, manga and books",
  fill_after_ban: "the web check of the comics filled while ComicVine was unavailable",
  dump_publishers: "Dump publishers",
  coverage_recalc_ai: "recalculating coverage",
  dump_run_check: "the run check of Dump frames",
  series_run_check: "the run check of library series",
  series_describe: "series descriptions",
};

/** 0.46: the part of the daily web searches each job may use, whole percent (setting
 * web_search_job_shares; the server refuses more than 90% together: at least 10% stay for the user's own requests). 0.74: folded into
 * one line ("default" / "changed") with "Change". */
export function WebSearchShares({ s, save }: { s: Settings; save: SaveSettings }) {
  const [editing, setEditing] = useState(false);
  const shares = s.web_search_job_shares ?? { ai_fill: 60, fill_after_ban: 10, dump_publishers: 5, coverage_recalc_ai: 5, dump_run_check: 5, series_run_check: 5 };
  const rest = 100 - Object.values(shares).reduce((n, v) => n + v, 0);
  const daily = s.web_search_daily ?? 1000;
  const why = webSearchWhyNot(s, t);
  const e = reg("web_search_job_shares", "ai-details");
  const changed = isChanged("web_search_job_shares", s, s.defaults);
  return (
    <>
      <div id={e.id} className={cx("toggle-row", why && "inactive")}>
        <div>
          <div className="strong">
            {e.label}: {changed ? t("changed") : t("default")}
          </div>
          <div className="muted small">{e.hint}</div>
          <InactiveReason why={why} />
        </div>
        <button className="btn btn-small" aria-expanded={editing} onClick={() => setEditing(!editing)}>
          {editing ? t("Close") : t("Change")}
        </button>
      </div>
      {editing && (
        <div className="sub-setting">
          {Object.entries(shares).map(([job, percent]) => (
            <NumberSetting
              key={job}
              label={t("Search limit: {job}", { job: t(SHARE_NAMES[job] ?? job) })}
              hint={t("Percent of the day's web searches (now at most {n} a day).", { n: Math.floor((daily * percent) / 100) })}
              value={percent}
              suffix="%"
              onSave={(v) => save({ web_search_job_shares: { ...shares, [job]: v } })}
              inactive={why}
            />
          ))}
          <p className={cx("muted small", why && "inactive-text")}>
            {t("Your own requests and Dump frames: the remaining {rest}% at least (the jobs together may take at most 90%).", { rest })}
          </p>
        </div>
      )}
    </>
  );
}

export function webSearchBudgetHint(s: Settings): string {
  const base = t("At most this many web searches a day, every provider together (0–1000, default 1000; 0 = never). When they are used up, answers go without a search until midnight.");
  const shares = Object.entries(s.web_search_shares ?? {});
  if (!shares.length) return base;
  const parts = shares.map(([job, share]) => `${t(SHARE_NAMES[job] ?? job)} ${Math.round(share * 100)}%`).join(", ");
  const rest = Math.max(0, 100 - shares.reduce((n, [, share]) => n + Math.round(share * 100), 0));
  return `${base} ${t("Most a job may use: {parts}; at least {rest}% stay for your own requests and Dump frames.", { parts, rest })}`;
}

/** 0.45: kinds with the optional "Reasoning effort" (settings_store.REASONING_KINDS) */
const REASONING_KINDS: AiKind[] = ["openai", "local", "foundry"];

/** 0.43: "Web search" of one provider: the toggle, "Test web search" and its last result, what leaves the LAN. */
function WebSearchSetting({ provider: p, onSave, toggle = true }: { provider: AiProviderEntry; onSave: (patch: Partial<AiProviderInput>) => Promise<boolean>; toggle?: boolean }) {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const [testing, setTesting] = useState(false);
  const test = async () => {
    setTesting(true);
    await run(async () => {
      const res = await api.post<AiProviderEntry>(`/admin/ai/providers/${encodeURIComponent(p.id)}/test-web-search`);
      qc.invalidateQueries({ queryKey: ["settings"] });
      if (res.web_search_ok) toast(t("Web search works"), "success");
      else toast(t("Web search test failed: {error}", { error: serverText(res.web_search_error || "") }), "error");
    });
    setTesting(false);
  };
  return (
    <div className="toggle-row">
      <div>
        <div className="strong">{t("Web search")}</div>
        <div className="muted small">
          {t("Only when the model does not know an answer (a publisher, a year, a description): the same question is asked again with a web search, and the pages it used are shown with what it filled in. A search costs 10–20 times a plain question; the daily limit is below.")}
        </div>
        <div className="muted small">
          {t("Sent to the provider and its search engine: series and file names, years and the metadata already known (never the cover).")}
        </div>
        <div className="small">
          {p.web_search_checked_at
            ? p.web_search_ok
              ? t("Test passed ({when}).", { when: dateTime(p.web_search_checked_at) })
              : t("Test failed ({when}): {error}", { when: dateTime(p.web_search_checked_at), error: serverText(p.web_search_error || "") })
            : t("Not tested yet: web search is used only after a passed test.")}
        </div>
      </div>
      <div className="row gap-s">
        {toggle && (
          <input
            type="checkbox"
            role="switch"
            className="switch"
            checked={!!p.web_search}
            onChange={(e) => onSave({ web_search: e.target.checked })}
            aria-label={t("Web search")}
          />
        )}
        <button className="btn" onClick={test} disabled={testing}>
          {testing ? <RefreshCw size={16} className="spin" /> : t("Test web search")}
        </button>
      </div>
    </div>
  );
}

/** the provider's "web search" choice (web_search.provider_mode on the server: an older entry without the
 *  choice is native when its toggle is on, else off). */
export function webSearchMode(p: AiProviderEntry): WebSearchMode {
  const native = WEB_SEARCH_KINDS.includes(p.kind);
  if (p.web_search_mode === "external" || p.web_search_mode === "off" || (p.web_search_mode === "native" && native)) return p.web_search_mode;
  return native && p.web_search ? "native" : "off";
}

/** the instance's search service is set up (SearXNG with an address, Brave with a key). */
export const externalReady = (x?: WebSearchExternal) => !!x && ((x.kind === "searxng" && !!x.url) || (x.kind === "brave" && x.api_key_set));

/** "Web search: the provider's own / the web search service / off" (kinds without their own: the last two). */
function WebSearchChoice({ provider: p, onSave, external }: { provider: AiProviderEntry; onSave: (patch: Partial<AiProviderInput>) => Promise<boolean>; external?: WebSearchExternal }) {
  const native = WEB_SEARCH_KINDS.includes(p.kind);
  const mode = webSearchMode(p);
  const service = external?.kind === "brave" ? "Brave Search" : external?.kind === "searxng" ? "SearXNG" : "";
  return (
    <>
      <div className="toggle-row">
        <div>
          <div className="strong">{t("Web search")}</div>
          <div className="muted small">
            {native
              ? t("The provider's own search, or the web search service set up below (SearXNG or Brave Search), when the model does not know an answer.")
              : t("This provider cannot search the web by itself; it can use the web search service set up below (SearXNG or Brave Search) when the model does not know an answer.")}
          </div>
          {mode === "external" && (
            <div className={cx("small", !externalReady(external) && "warn-text")}>
              {externalReady(external)
                ? t("Uses {service}. Sent to it: a short search query the model writes (series, names, years); the results go to this provider.", { service })
                : t("No web search service is set up yet: set up SearXNG or Brave Search below, until then nothing is searched.")}
            </div>
          )}
        </div>
        <select
          value={mode}
          aria-label={t("Web search")}
          onChange={(e) => {
            const v = e.target.value as WebSearchMode;
            onSave({ web_search_mode: v, web_search: v === "native" });
          }}
        >
          {native && <option value="native">{t("The provider's own search")}</option>}
          <option value="external">{t("The web search service")}</option>
          <option value="off">{t("Off")}</option>
        </select>
      </div>
      {mode === "native" && <WebSearchSetting provider={p} onSave={onSave} toggle={false} />}
    </>
  );
}

/** The short names used as default labels (the server uses the same ones). */
export const AI_KIND_NAMES: Record<AiKind, string> = { anthropic: "Anthropic (Claude)", openai: "OpenAI", local: "Local model", chatgpt: "ChatGPT", foundry: "Azure AI Foundry", openrouter: "OpenRouter" };

export function AiProviderCard({
  provider: p,
  rank,
  onMove,
  canUp,
  canDown,
  onSave,
  onRemove,
  external,
}: {
  provider: AiProviderEntry;
  /** the instance's web search service (Settings), for the provider's "web search" choice */
  external?: WebSearchExternal;
  rank: number;
  onMove?: (by: -1 | 1) => Promise<unknown>;
  canUp: boolean;
  canDown: boolean;
  onSave: (patch: Partial<AiProviderInput>) => Promise<boolean>;
  onRemove: () => void;
}) {
  const toast = useToast();
  const run = useRun();
  const [key, setKey] = useState("");
  const [clearing, setClearing] = useState(false);
  const [models, setModels] = useState<string[] | null>(null);
  const [details, setDetails] = useState<OpenRouterModel[] | null>(null);
  const [loading, setLoading] = useState(false);
  const loadModels = async () => {
    setLoading(true);
    await run(async () => {
      const res = await api.get<{ models: string[]; details?: OpenRouterModel[] }>(`/admin/ai/models?provider=${encodeURIComponent(p.id)}`);
      setModels(res.models);
      setDetails(res.details ?? null);
      toast(t("Connected — {n} models available", { n: res.models.length }), "success");
    });
    setLoading(false);
  };
  const needsKey = KEY_KINDS.includes(p.kind);
  const modelOptions = models && p.model && !models.includes(p.model) ? [p.model, ...models] : models;
  return (
    <div className={cx("ai-provider", !p.enabled && "ai-provider-off")}>
      <div className="row gap-s wrap center-v">
        <span className="ai-rank" title={t("Priority {n}", { n: rank })}>
          {rank}
        </span>
        {onMove && (
          <span className="row ai-order">
            <button className="btn btn-small btn-ghost" disabled={!canUp} onClick={() => onMove(-1)} aria-label={t("Move up (used earlier)")} title={t("Move up (used earlier)")}>
              <ChevronUp size={14} />
            </button>
            <button className="btn btn-small btn-ghost" disabled={!canDown} onClick={() => onMove(1)} aria-label={t("Move down (used later)")} title={t("Move down (used later)")}>
              <ChevronDown size={14} />
            </button>
          </span>
        )}
        <input
          type="checkbox"
          role="switch"
          className="switch"
          checked={p.enabled}
          onChange={(e) => onSave({ enabled: e.target.checked })}
          aria-label={p.enabled ? t("Provider switched on") : t("Provider switched off")}
          title={p.enabled ? t("Switched on — click to stop using this AI; its key and model stay saved") : t("Switched off — never used, not even when the others fail; click to use it again")}
        />
        <span className="fmt">{t(AI_KIND_LABELS[p.kind])}</span>
        <input
          className="grow ai-provider-label"
          defaultValue={p.label}
          aria-label={t("Name shown when choosing")}
          placeholder={t(AI_KIND_NAMES[p.kind])}
          onBlur={(e) => e.target.value.trim() !== p.label && onSave({ label: e.target.value.trim() })}
        />
        {!p.enabled && <span className="muted small nowrap">{t("provider switched off")}</span>}
        <button className="btn btn-small btn-danger-ghost" onClick={onRemove}>
          <Trash2 size={14} /> {t("Remove")}
        </button>
      </div>
      {p.kind === "chatgpt" && <ChatGPTConnect />}
      {p.kind === "foundry" && (
        <label className="toggle-row">
          <div>
            <div className="strong">{t("Endpoint")}</div>
            <div className="muted small">{t("The endpoint of your Azure AI Foundry (Azure OpenAI) resource, e.g. https://<resource>.openai.azure.com — shown in the Azure portal with the keys.")}</div>
          </div>
          <input
            className="num-input wide"
            defaultValue={p.base_url}
            placeholder="https://<resource>.openai.azure.com"
            onBlur={(e) => e.target.value.trim() !== p.base_url && onSave({ base_url: e.target.value.trim() })}
          />
        </label>
      )}
      {(p.kind === "local" || p.kind === "openai") && (
        <label className="toggle-row">
          <div>
            <div className="strong">{t("Server address")}</div>
            <div className="muted small">
              {p.kind === "local"
                ? t("OpenAI-compatible endpoint, e.g. http://host.docker.internal:11434/v1 (Ollama) or http://<pc>:1234/v1 (LM Studio)")
                : t("Leave empty for api.openai.com")}
            </div>
          </div>
          <input
            className="num-input wide"
            defaultValue={p.base_url}
            placeholder={p.kind === "local" ? "http://host.docker.internal:11434/v1" : ""}
            onBlur={(e) => e.target.value.trim() !== p.base_url && onSave({ base_url: e.target.value.trim() })}
          />
        </label>
      )}
      {p.kind !== "chatgpt" && (
        <div className="toggle-row">
          <div>
            <div className="strong">{t("API key")}</div>
            <div className="muted small">
              {p.has_key
                ? t("Key saved ({hint}) — paste a new one to change it.", { hint: p.key_hint || t("set") })
                : needsKey
                  ? t("No key is set.")
                  : t("Usually not needed for a local server.")}
              {p.has_key && (
                <>
                  {" "}
                  <button className="btn btn-small btn-danger-ghost" onClick={() => setClearing(true)}>
                    {t("Remove key")}
                  </button>
                </>
              )}
            </div>
          </div>
          <div className="row gap-s">
            <input type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} placeholder={p.has_key ? t("Change the key") : t("Paste a new API key")} />
            <button
              className="btn"
              disabled={!key.trim()}
              aria-label={t("Save key")}
              onClick={async () => {
                if (await onSave({ api_key: key.trim() })) setKey(""); // a refused key stays in the field
              }}
            >
              <Save size={16} />
            </button>
          </div>
        </div>
      )}
      <div className="toggle-row">
        <div>
          <div className="strong">{p.kind === "foundry" ? t("Deployment") : t("Model")}</div>
          <div className="muted small">
            {p.kind === "anthropic"
              ? t("Empty = claude-opus-5-5.")
              : p.kind === "foundry"
                ? t("The name of your model deployment in the Foundry portal (Deployments).")
                : t("Load the list from the server and pick a model (a vision model can read covers).")}
          </div>
        </div>
        <div className="row gap-s">
          {modelOptions ? (
            <select value={p.model} onChange={(e) => onSave({ model: e.target.value })}>
              <option value="">—</option>
              {modelOptions.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          ) : (
            <input className="num-input wide" defaultValue={p.model} onBlur={(e) => e.target.value.trim() !== p.model && onSave({ model: e.target.value.trim() })} />
          )}
          <button className="btn" onClick={loadModels} disabled={loading} title={t("Checks the connection and lists the models")}>
            {loading ? <RefreshCw size={16} className="spin" /> : t("Test / list models")}
          </button>
        </div>
      </div>
      {details && <OpenRouterModels models={details} value={p.model} onChange={(id) => onSave({ model: id })} />}
      {REASONING_KINDS.includes(p.kind) && (
        <div className="toggle-row">
          <div>
            <div className="strong">{t("How long the model should think")}</div>
            <div className="muted small">
              {t("Optional. How long a reasoning model thinks before it answers; sent only when set, and only models that support it accept it (others answer with an error).")}
            </div>
          </div>
          <select
            value={p.reasoning_effort || ""}
            onChange={(e) => onSave({ reasoning_effort: e.target.value as AiProviderEntry["reasoning_effort"] })}
            aria-label={t("How long the model should think")}
          >
            <option value="">{t("Not set (the model's default)")}</option>
            <option value="low">{t("Low")}</option>
            <option value="medium">{t("Medium")}</option>
            <option value="high">{t("High")}</option>
          </select>
        </div>
      )}
      <WebSearchChoice provider={p} onSave={onSave} external={external} />
      <Toggle
        label={t("Send the cover image")}
        hint={
          p.kind === "local"
            ? t("Lets the AI read the title and number from the cover. Off: only the file name and known data are sent.")
            : t("Lets the AI read the title and number from the cover; the image leaves your network to this provider. Off: only the file name and known data are sent.")
        }
        checked={p.send_cover !== false}
        onChange={(v) => onSave({ send_cover: v })}
      />
      <p className="muted small">
        {p.kind === "local"
          ? webSearchMode(p) === "external"
            ? t("Nothing leaves your network but the web search queries (to the web search service).")
            : t("Nothing leaves your network.")
          : p.kind === "chatgpt"
            ? t("The file name, folder, known metadata and (if enabled) the cover are sent to OpenAI; usage counts against your ChatGPT plan limits.")
            : p.kind === "openrouter"
              ? t("The file name, folder, known metadata and (if enabled) the cover are sent to OpenRouter and the model's provider. Usage is billed from your OpenRouter credits; a web search costs extra per search, also with free models.")
              : t("The file name, folder, known metadata and (if enabled) the cover are sent to the provider. API usage is billed by the provider.")}
      </p>
      {clearing && (
        <Confirm
          title={t("Remove key")}
          text={t("Remove the saved key for {label}? AI calls through it will fail until a new key is pasted.", { label: p.label })}
          confirmLabel="Remove key"
          danger
          onConfirm={() => onSave({ clear_key: true })}
          onClose={() => setClearing(false)}
        />
      )}
    </div>
  );
}

interface ChatGPTStatus {
  connected: boolean;
  email: string | null;
  client_id: string | null;
  access_valid_until: number | null;
  expires_at: number | null;
  pending: boolean;
  /** the last refresh / API call that failed (cleared by a successful refresh or sign-in) */
  error: { message: string; at: number } | null;
}

const isCallback = (text: string) => text.includes("code=") && text.includes("state=");

/**
 * A one-line Python 3 command (standard library only) for the computer the user signs in on. It listens on
 * 127.0.0.1:1455 (the loopback redirect OpenAI requires), sends the browser that lands on /callback straight back
 * to this admin panel with the address as ?chatgpt_callback=…, shows the address with a Copy button as a fallback,
 * then exits. Shell-safe: single quotes outside, none inside (the origin is stripped of quotes and spaces).
 */
function chatgptHelperCommand(origin: string): string {
  const target = JSON.stringify(origin.replace(/['"\\\s]/g, "") + "/admin?chatgpt_callback=");
  const code = [
    "import http.server as s,urllib.parse as p,html,json,threading as t",
    `O=${target}`,
    // the page the browser lands on: straight back to the admin panel, the address shown as a fallback
    'P=lambda u:"<!doctype html><meta charset=utf-8><title>RealLibrary</title><script>location.replace("+json.dumps(O+p.quote(u,safe=""))+")</script><p>Back to RealLibrary... If nothing happens, copy this address into the admin panel:</p><input id=a size=60 readonly value=\\""+html.escape(u)+"\\"> <button onclick=navigator.clipboard.writeText(a.value)>Copy</button>"',
    // /callback answers with that page and stops the server; anything else (favicon…) is a 404
    'G=lambda r:(r.send_response(200),r.send_header("Content-Type","text/html; charset=utf-8"),r.end_headers(),r.wfile.write(P("http://127.0.0.1:1455"+r.path).encode()),t.Thread(target=v.shutdown).start()) if p.urlparse(r.path).path=="/callback" else r.send_error(404)',
    'v=s.HTTPServer(("127.0.0.1",1455),type("H",(s.BaseHTTPRequestHandler,),{"do_GET":G,"log_message":lambda *a:None}))',
    'print("Waiting for the ChatGPT sign-in on http://127.0.0.1:1455 (Ctrl+C to stop)...")',
    "v.serve_forever()",
  ].join(";");
  return `python3 -c '${code}'`;
}

async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false; // plain HTTP (no clipboard API): the caller asks to copy by hand
  }
}

/** /admin?chatgpt_callback=<callback address>: the helper sent the browser back here; finish the sign-in. */
export function useChatGPTCallbackLink() {
  const [params, setParams] = useSearchParams();
  const run = useRun();
  const qc = useQueryClient();
  const handled = useRef<string | null>(null);
  const callback = params.get("chatgpt_callback");
  useEffect(() => {
    if (!callback || handled.current === callback) return;
    handled.current = callback;
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete("chatgpt_callback");
        return next;
      },
      { replace: true },
    );
    run(() => api.post("/admin/ai/chatgpt/finish", { callback_url: callback }), t("Connected to ChatGPT")).then(() => {
      qc.invalidateQueries({ queryKey: ["chatgpt"] });
      qc.invalidateQueries({ queryKey: ["auth"] });
    });
  }, [callback, setParams, run, qc]);
}

/**
 * EXPERIMENTAL — "Sign in with ChatGPT". OpenAI only redirects to an http://127.0.0.1 loopback address, which the
 * server cannot receive: the user pastes the address the browser ends on, or runs the helper that sends it back here.
 */
export function ChatGPTConnect() {
  const run = useRun();
  const toast = useToast();
  const qc = useQueryClient();
  const { data: status } = useQuery({ queryKey: ["chatgpt"], queryFn: () => api.get<ChatGPTStatus>("/admin/ai/chatgpt") });
  const [callback, setCallback] = useState("");
  const [started, setStarted] = useState(false);
  const [busy, setBusy] = useState(false);
  const pasteRef = useRef<HTMLInputElement>(null);
  const helper = chatgptHelperCommand(window.location.origin);
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["chatgpt"] });
    qc.invalidateQueries({ queryKey: ["auth"] }); // the notice bar
  };
  const canPaste = started || !!status?.pending;

  useEffect(() => {
    if (started) pasteRef.current?.focus();
  }, [started]);

  const start = async () => {
    const ok = await run(async () => {
      const res = await api.post<{ authorize_url: string }>("/admin/ai/chatgpt/start");
      window.open(res.authorize_url, "_blank", "noopener");
    });
    if (!ok) return;
    setStarted(true);
    refresh();
  };
  const finish = async (value = callback) => {
    if (busy || !value.trim()) return;
    setBusy(true);
    const ok = await run(() => api.post("/admin/ai/chatgpt/finish", { callback_url: value.trim() }), t("Connected to ChatGPT"));
    setBusy(false);
    if (!ok) return;
    setCallback("");
    setStarted(false);
    refresh();
  };
  const onPaste = (value: string) => {
    setCallback(value);
    if (isCallback(value) && !isCallback(callback)) finish(value); // a whole address pasted: no need to press Connect
  };

  return (
    <div className="chatgpt-box">
      <div className="row gap-s wrap center-v">
        <span className="fmt fmt-experimental">{t("Experimental — to verify")}</span>
        <span className="small">
          {status?.connected
            ? t("Connected as {email}", { email: status.email ?? "?" })
            : t("Not connected")}
        </span>
      </div>
      <p className="small muted">
        {t(
          "Uses your ChatGPT Plus/Pro plan instead of an API key (OpenAI “Sign in with ChatGPT” for self-hosted apps). Not yet tested with a real account — report anything that does not work.",
        )}
      </p>
      {status?.error && (
        <div className="alert alert-warn small">
          {t("The ChatGPT session has expired or was revoked — AI features will not work until you sign in again.")}{" "}
          {t(status.error.message)} ({dateTime(new Date(status.error.at * 1000).toISOString())})
        </div>
      )}
      <p className="small">
        {t(
          "After you approve access, the browser shows “This site can't be reached — 127.0.0.1 refused to connect”. That is expected (OpenAI only sends you back to this computer, and the app runs on another machine): the address bar holds the answer. Copy the whole address and paste it below.",
        )}
      </p>
      <ol className="small steps">
        <li>
          <button className="btn btn-small btn-primary" onClick={start}>
            {status?.connected || status?.error ? t("Sign in again") : t("Sign in with ChatGPT")}
          </button>{" "}
          {t("— a new tab opens; approve access to your plan.")}
        </li>
        <li>
          {t("The tab then ends on an address starting with http://127.0.0.1:1455/callback that does not load. Copy the whole address from the address bar.")}
        </li>
        <li>
          <div className="row gap-s">
            <input
              ref={pasteRef}
              className="grow"
              placeholder="http://127.0.0.1:1455/callback?code=…"
              value={callback}
              onChange={(e) => onPaste(e.target.value)}
              disabled={!canPaste || busy}
              aria-label={t("Address from the address bar")}
            />
            <button className="btn btn-small" disabled={!callback.trim() || busy} onClick={() => finish()}>
              {t("Connect")}
            </button>
          </div>
        </li>
      </ol>
      <details className="chatgpt-helper small">
        <summary>{t("No copying: run a helper on this computer")}</summary>
        <p className="muted">
          {t(
            "Run this in a terminal on the computer you sign in on (macOS and Linux have Python 3) before pressing “Sign in”: it catches the address and brings you back here, then stops.",
          )}
        </p>
        <div className="row gap-s">
          <code className="break grow chatgpt-command">{helper}</code>
          <button
            className="btn btn-small"
            onClick={async () => {
              if (await copyText(helper)) toast(t("Copied"), "success");
              else toast(t("Copy it by hand — the browser blocked the clipboard."), "error");
            }}
          >
            {t("Copy")}
          </button>
        </div>
      </details>
      {status?.connected && (
        <button
          className="btn btn-small btn-danger-ghost"
          onClick={async () => {
            if (await run(() => api.post("/admin/ai/chatgpt/disconnect"))) refresh();
          }}
        >
          {t("Disconnect")}
        </button>
      )}
    </div>
  );
}

/** a SearXNG address as the server stores it (web_search_external._check_url) */
export const normalUrl = (url: string) => url.trim().replace(/\/+$/, "");

/** Settings -> AI, "Web search for providers without their own": ONE search service
 *  (SearXNG or Brave Search) the providers whose "Web search" is "the web search service" use. The key is never shown
 *  back; an empty key field keeps the saved one. */
export function ExternalSearchCard({ s, save }: { s: Settings; save: SaveSettings }) {
  const x = s.web_search_external ?? { kind: "off", url: "", max_results: 5, api_key_set: false, api_key_hint: "" };
  const [kind, setKind] = useState<"off" | "searxng" | "brave">(x.kind);
  const [draft, setDraft] = useState<ExternalDraft>({ kind: x.kind === "brave" ? "brave" : "searxng", url: x.url, api_key: "", max_results: x.max_results });
  const users = s.ai_providers.filter((p) => webSearchMode(p) === "external").map((p) => p.label);
  const e = reg("web_search_external", "ai");
  // the server stores the address trimmed and without a trailing "/": compared the same way, so Save
  // turns off once saved
  const dirty = kind !== x.kind || (kind !== "off" && (normalUrl(draft.url) !== normalUrl(x.url) || !!draft.api_key || draft.max_results !== x.max_results));
  const submit = async () => {
    if (kind === "off") return save({ web_search_external: { kind: "off" } as unknown as WebSearchExternal });
    const ok = await save({ web_search_external: { ...draft, kind } as unknown as WebSearchExternal });
    if (ok) setDraft((d) => ({ ...d, url: normalUrl(d.url), api_key: "" }));
    return ok;
  };
  return (
    <div className="toggle-row block-row" id={e.id}>
      <div>
        <div className="strong">{e.label}</div>
        <div className="muted small">{e.hint}</div>
        <div className="muted small">
          {users.length
            ? t("Used by: {names}.", { names: users.join(", ") })
            : t("No AI provider uses it yet: choose “The web search service” under Web search in a provider's card.")}
        </div>
        <div className="segmented mt" role="radiogroup" aria-label={e.label}>
          {(["off", "searxng", "brave"] as const).map((k) => (
            <button key={k} type="button" role="radio" aria-checked={kind === k} className={cx(kind === k && "active")}
              onClick={() => { setKind(k); if (k !== "off") setDraft((d) => ({ ...d, kind: k })); }}>
              {k === "off" ? t("Off") : k === "searxng" ? "SearXNG" : "Brave Search"}
            </button>
          ))}
        </div>
        {kind !== "off" && (
          <>
            <WebSearchService value={{ ...draft, kind }} onChange={setDraft} keySet={x.kind === "brave" && x.api_key_set} keyHint={x.api_key_hint} testPath="/admin/web-search/test" />
            <details className="setup-more">
              <summary>{kind === "brave" ? t("Where to get a key") : t("How to set up SearXNG")}</summary>
              {kind === "brave" ? <BraveHowTo /> : <SearxngHowTo />}
            </details>
          </>
        )}
        <div className="row gap-s mt">
          <button type="button" className="btn btn-primary" disabled={!dirty} onClick={submit}>
            <Save size={16} /> {t("Save")}
          </button>
        </div>
      </div>
    </div>
  );
}
