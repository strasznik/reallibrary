// the connection block of the external web search (SearXNG or Brave Search), used by
// Admin -> Metadata and AI ("Web search for providers without their own") and the setup wizard. One block: the address or
// the key, Test (an unsaved config: POST <testPath>), the result with sample titles, and how to set the service up.
import { RefreshCw } from "lucide-react";
import { useState } from "react";
import { api, ApiError, serverText, type WebSearchTest } from "../api";
import { t } from "../i18n";
import { SEARXNG_COMPOSE, SEARXNG_SETTINGS, SEARXNG_URL } from "../setupFlow";
import { cx } from "../util";
import { Snippet } from "./Snippet";

export interface ExternalDraft {
  kind: "searxng" | "brave";
  url: string;
  api_key: string;
  max_results: number;
}

/** How to get a Brave Search API key. Prices change, so the text names none and points at Brave's dashboard. */
export function BraveHowTo() {
  return (
    <>
      <p>
        {t("Sign up at")}{" "}
        <a href="https://api-dashboard.search.brave.com/register" target="_blank" rel="noreferrer">api-dashboard.search.brave.com</a>
        {", "}
        {t("choose the Search plan, then create a key under API Keys and paste it here.")}
      </p>
      <p className="muted">{t("Brave bills per search after its monthly free credits and asks for a card to prevent abuse; see Brave's dashboard for current prices.")}</p>
    </>
  );
}

export function SearxngHowTo({ compose = true }: { compose?: boolean }) {
  return (
    <>
      {compose && (
        <>
          <p>{t("Add this service to your docker-compose.yml next to RealLibrary:")}</p>
          <Snippet text={SEARXNG_COMPOSE} />
        </>
      )}
      <p>{t("SearXNG answers the app only with its JSON format switched on. Create the file searxng/settings.yml next to docker-compose.yml with this content (json under search: formats:), then run docker compose up -d:")}</p>
      <Snippet text={SEARXNG_SETTINGS} />
      <p className="muted">{t("Address inside the same docker-compose: {url}. A SearXNG elsewhere: its own address, e.g. http://192.168.1.20:8888.", { url: SEARXNG_URL })}</p>
    </>
  );
}

export default function WebSearchService({ value, onChange, keySet, keyHint, testPath }: { value: ExternalDraft; onChange: (v: ExternalDraft) => void; keySet?: boolean; keyHint?: string; testPath: string }) {
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState<WebSearchTest | null>(null);
  const set = (patch: Partial<ExternalDraft>) => {
    setResult(null);
    onChange({ ...value, ...patch });
  };
  const test = async () => {
    setTesting(true);
    setResult(null);
    try {
      setResult(await api.post<WebSearchTest>(testPath, value));
    } catch (err) {
      setResult({ ok: false, error: err instanceof ApiError ? err.message : t("Something went wrong."), count: 0, titles: [] });
    } finally {
      setTesting(false);
    }
  };
  const brave = value.kind === "brave";
  return (
    <div className="setup-fields web-search-service">
      {brave ? (
        <label className="field">
          <span>{t("Brave Search API key")}</span>
          <input type="password" autoComplete="off" value={value.api_key} onChange={(e) => set({ api_key: e.target.value })}
            placeholder={keySet ? t("Key saved ({hint}) — paste a new one to change it.", { hint: keyHint || t("set") }) : t("Paste the key")} />
        </label>
      ) : (
        <label className="field">
          <span>{t("SearXNG address")}</span>
          <input value={value.url} onChange={(e) => set({ url: e.target.value })} placeholder={SEARXNG_URL} spellCheck={false} autoCapitalize="off" />
        </label>
      )}
      <label className="field">
        <span>{t("Results given to the AI per search")}</span>
        <select value={value.max_results} onChange={(e) => set({ max_results: Number(e.target.value) })}>
          {[3, 5, 8, 10].map((n) => <option key={n} value={n}>{n}</option>)}
        </select>
      </label>
      <div className="row gap-s center-v wrap">
        <button type="button" className="btn" onClick={test} disabled={testing || (brave ? !value.api_key && !keySet : !value.url.trim())}>
          {testing ? <RefreshCw size={16} className="spin" /> : t("Test")}
        </button>
        {result && (
          <span className={cx("small", result.ok ? "ok-text" : "warn-text")} role="status">
            {result.ok ? t("Works — {n} results", { n: result.count }) : serverText(result.error ?? "")}
          </span>
        )}
      </div>
      {result?.ok && result.titles.length > 0 && (
        <ul className="small muted web-search-titles">
          {result.titles.map((title, i) => <li key={i} className="break">{title}</li>)}
        </ul>
      )}
    </div>
  );
}
