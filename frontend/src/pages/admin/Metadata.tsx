// Admin -> Metadata and AI: what fills new items, the AI providers, the online catalogues, the AI's limits and access.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronUp, Plus, Save } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, NavLink, useLocation } from "react-router";
import { api, type AiKind, type AiProviderEntry, type Settings } from "../../api";
import { AI_KIND_LABELS } from "../../components/AiProviderChooser";
import AiUsagePanel from "../../components/AiUsagePanel";
import { McpWarning } from "../../components/McpKeys";
import { Confirm } from "../../components/Modal";
import { ChoiceSetting, Fold, Hint, NumberSetting, reg, SelectSetting, Toggle, useSettings, type AiProviderInput, type SaveSettings } from "../../components/SettingControls";
import { useRun } from "../../components/Toast";
import { locale, t } from "../../i18n";
import { sourceLine, type IsbnSourceState } from "../../isbnLookup";
import { createSerial } from "../../serial";
import { currentPreset, presetChanges, PRESETS, type PresetId } from "../../settingsPresets";
import { entry, SETTINGS } from "../../settingsRegistry";
import { KIND_VOTE_MODES, kindVoteLabel, kindVoteWhyNot, webSearchWhyNot } from "../../settingsSummary";
import { cx } from "../../util";
import { AI_KINDS, AI_KIND_NAMES, AiProviderCard, ExternalSearchCard, externalReady, KEY_KINDS, useChatGPTCallbackLink, WEB_SEARCH_KINDS, webSearchBudgetHint, webSearchMode } from "./AiProviders";

/** a preset change as words: "AI fills new comics, manga and books: on → off" */
function presetValue(v: boolean | string): string {
  if (v === true) return t("on");
  if (v === false) return t("off");
  return v === "comicvine_first" ? t("ComicVine first") : t("AI first");
}

/** "Automatic filling of new items": one choice over the switches of the Technical page
 *  (settingsPresets.ts). Computed from the stored switches; an odd mix is "Custom" and nothing is rewritten. */
function PresetSection({ s, save }: { s: Settings; save: SaveSettings }) {
  const current = currentPreset(s);
  const [pending, setPending] = useState<PresetId | null>(null);
  const plan = pending ? presetChanges(s, pending) : null;
  const noAi = !s.ai_providers.some((p) => p.enabled);
  const e = SETTINGS.find((x) => x.anchor === "set-preset")!;
  return (
    <>
      <div className="panel-title" id={e.anchor}>
        {t(e.label)}
      </div>
      <p className="muted small">{t(e.hint ?? "")}</p>
      <div className="preset-list" role="radiogroup" aria-label={t(e.label)}>
        {PRESETS.map((p) => (
          <button
            key={p.id}
            type="button"
            role="radio"
            aria-checked={current === p.id}
            className={cx("preset", (pending ?? current) === p.id && "active", pending === p.id && "pending")}
            onClick={() => setPending(current === p.id ? null : p.id)}
          >
            <span className="strong">{t(p.label)}</span>
            <span className="muted small">{t(p.hint)}</span>
          </button>
        ))}
        {current === "custom" && (
          <div className={cx("preset custom", !pending && "active")} role="radio" aria-checked="true">
            <span className="strong">{t("Custom")}</span>
            <span className="muted small">
              {t("The detailed switches match none of the choices; nothing was changed.")}{" "}
              <NavLink to="/admin/technical#tech-fill">{t("Show the switches")}</NavLink>
            </span>
          </div>
        )}
      </div>
      {plan && pending && (
        <div className="preset-confirm" role="status">
          {plan.changes.length ? (
            <>
              <div className="strong small">{t("This changes:")}</div>
              <ul className="small">
                {plan.changes.map((c) => (
                  <li key={c.key}>
                    {t(entry(c.key).label)}: {presetValue(c.from)} → <b>{presetValue(c.to)}</b>
                  </li>
                ))}
              </ul>
              <div className="row gap-s wrap">
                <button
                  className="btn btn-primary btn-small"
                  onClick={async () => {
                    if (await save(plan.patch as Partial<Settings>)) setPending(null);
                  }}
                >
                  <Save size={14} /> {t("Apply")}
                </button>
                <button className="btn btn-small" onClick={() => setPending(null)}>
                  {t("Cancel")}
                </button>
              </div>
            </>
          ) : (
            <div className="small">{t("Nothing to change.")}</div>
          )}
        </div>
      )}
      {noAi && current !== "off" && current !== "isbn" && <div className="warn-text small">{t("No AI provider is switched on: the AI fills nothing until you add or switch on one below.")}</div>}
    </>
  );
}

/** The AI providers' list and what changes it (the order is the priority: 1 = used first). 0.74: every change
 *  waits for the one before it and is built from the list the server has (not from this render's copy, nor from the one
 *  this tab loaded), so a name saved on blur and a click right after it, or another tab, never undo each other. Each
 *  resolves true when it was stored. */
function useAiProviders(s: Settings, save: SaveSettings) {
  const qc = useQueryClient();
  const serial = useRef(createSerial()).current;
  const providers = s.ai_providers;
  // the cards go back without keys: the server keeps a stored key unless a new one is sent
  const change = (edit: (list: AiProviderEntry[]) => AiProviderInput[]): Promise<boolean> =>
    serial(async () => {
      const ok = await save((now) => ({ ai_providers: edit(now.ai_providers) }));
      qc.invalidateQueries({ queryKey: ["auth"] }); // the chooser and the ChatGPT notice bar
      return ok;
    });
  const update = (id: string, patch: Partial<AiProviderInput>) => change((list) => list.map((p) => (p.id === id ? { ...p, ...patch } : p)));
  const move = (id: string, by: -1 | 1) =>
    change((list) => {
      const out: AiProviderInput[] = [...list];
      const i = list.findIndex((p) => p.id === id);
      if (i < 0 || i + by < 0 || i + by >= out.length) return out;
      [out[i], out[i + by]] = [out[i + by], out[i]];
      return out;
    });
  const add = (entry: AiProviderInput) => change((list) => [...list, entry]);
  const remove = (id: string) => change((list) => list.filter((p) => p.id !== id));
  return { providers, update, move, add, remove };
}

/** what a provider row says about its state */
function providerState(p: AiProviderEntry, s: Settings): { text: string; warn?: boolean } {
  if (KEY_KINDS.includes(p.kind) && !p.has_key) return { text: t("no API key"), warn: true };
  const mode = webSearchMode(p); // the web search service (SearXNG / Brave) is a choice too
  if (mode === "external") return externalReady(s.web_search_external) ? { text: t("web search through the web search service") } : { text: t("web search service not set up"), warn: true };
  if (!WEB_SEARCH_KINDS.includes(p.kind)) return { text: p.kind === "local" ? t("no web search (local model)") : t("no web search") };
  if (!p.web_search) return { text: t("web search off") };
  if (p.web_search_ok) return { text: t("web search tested") };
  return p.web_search_checked_at ? { text: t("web search test failed"), warn: true } : { text: t("web search not tested yet"), warn: true };
}

/** 0.74: "AI providers": one compact row per provider; "Edit" opens today's full card. */
function AiProvidersSection({ s, save }: { s: Settings; save: SaveSettings }) {
  const qc = useQueryClient();
  useChatGPTCallbackLink();
  const { hash, key: visit } = useLocation();
  const { providers, update, move, add: addProvider, remove } = useAiProviders(s, save);
  const [kind, setKind] = useState<AiKind>("local");
  const [editing, setEditing] = useState<string | null>(null);
  const [removing, setRemoving] = useState<AiProviderEntry | null>(null);
  const hasChatGPT = providers.some((p) => p.kind === "chatgpt");
  const openedFor = useRef<string | null>(null);
  useEffect(() => {
    // #ai (the ChatGPT sign-in notice): the ChatGPT card opens, once for each click on it. The providers are read again
    // all the time, and a card closed since stays closed
    const card = hash === "#ai" && openedFor.current !== visit && providers.find((p) => p.kind === "chatgpt");
    if (!card) return;
    openedFor.current = visit;
    setEditing((cur) => cur ?? card.id);
  }, [hash, visit, providers]);
  const add = async () => {
    const before = new Set(providers.map((p) => p.id));
    if (!(await addProvider({ kind, label: t(AI_KIND_NAMES[kind]) }))) return;
    const now = qc.getQueryData<Settings>(["settings"])?.ai_providers ?? [];
    setEditing(now.find((p) => !before.has(p.id))?.id ?? null); // the new card opens to fill in
  };
  const e = entry("ai_providers");
  return (
    <section className="panel" id="ai">
      <div className="panel-title" id={e.anchor}>
        {t(e.label)}
      </div>
      <p className="muted small">
        {t(e.hint ?? "")} {t("Automatic work moves to the next one when a provider does not answer.")}
      </p>
      {!providers.length && <p className="strong small">{t("No AI provider yet: AI features are off.")}</p>}
      {providers.length > 0 && !providers.some((p) => p.enabled) && <p className="strong small">{t("All AI providers are switched off: AI features are off.")}</p>}
      <div className="ai-rows">
        {providers.map((p, i) => {
          const state = providerState(p, s);
          return (
            <div key={p.id} className="ai-row-wrap">
              <div className={cx("ai-row", !p.enabled && "ai-provider-off")}>
                <span className="ai-rank" title={t("Priority {n}", { n: i + 1 })}>
                  {i + 1}
                </span>
                {providers.length > 1 && (
                  <span className="row ai-order">
                    <button className="btn btn-small btn-ghost" disabled={i === 0} onClick={() => move(p.id, -1)} aria-label={t("Move up (used earlier)")} title={t("Move up (used earlier)")}>
                      <ChevronUp size={14} />
                    </button>
                    <button className="btn btn-small btn-ghost" disabled={i === providers.length - 1} onClick={() => move(p.id, 1)} aria-label={t("Move down (used later)")} title={t("Move down (used later)")}>
                      <ChevronDown size={14} />
                    </button>
                  </span>
                )}
                <input
                  type="checkbox"
                  role="switch"
                  className="switch"
                  checked={p.enabled}
                  onChange={(ev) => update(p.id, { enabled: ev.target.checked })}
                  aria-label={p.enabled ? t("Provider switched on") : t("Provider switched off")}
                  title={p.enabled ? t("Switched on — click to stop using this AI; its key and model stay saved") : t("Switched off — never used, not even when the others fail; click to use it again")}
                />
                <div className="grow ai-row-text">
                  <div className="strong break">{p.label}</div>
                  <div className="muted small break">
                    {t(AI_KIND_LABELS[p.kind])} · {p.model || (p.kind === "anthropic" ? "claude-opus-5-5" : t("no model chosen"))} ·{" "}
                    <span className={cx(state.warn && "warn-text")}>{state.text}</span>
                  </div>
                </div>
                <button className="btn btn-small" aria-expanded={editing === p.id} onClick={() => setEditing(editing === p.id ? null : p.id)}>
                  {editing === p.id ? t("Close") : t("Edit")}
                </button>
              </div>
              {editing === p.id && (
                <AiProviderCard
                  provider={p}
                  rank={i + 1}
                  onMove={providers.length > 1 ? (by) => move(p.id, by) : undefined}
                  canUp={i > 0}
                  canDown={i < providers.length - 1}
                  onSave={(patch) => update(p.id, patch)}
                  onRemove={() => setRemoving(p)}
                  external={s.web_search_external}
                />
              )}
            </div>
          );
        })}
      </div>
      <div className="row gap-s wrap center-v ai-add">
        <select value={kind} onChange={(ev) => setKind(ev.target.value as AiKind)} aria-label={t("Kind of provider")}>
          {AI_KINDS.map((k) => (
            <option key={k} value={k} disabled={k === "chatgpt" && hasChatGPT}>
              {t(AI_KIND_LABELS[k])}
            </option>
          ))}
        </select>
        <button className="btn" onClick={add} disabled={kind === "chatgpt" && hasChatGPT}>
          <Plus size={16} /> {t("Add provider")}
        </button>
      </div>
      {kind === "anthropic" && <p className="muted small">{t("Claude Pro/Max subscriptions cannot be used by other apps (Anthropic's terms) — use an API key.")}</p>}
      <ExternalSearchCard s={s} save={save} />
      {removing && (
        <Confirm
          title={t("Remove this AI provider?")}
          text={t("“{label}” and its saved key are removed from the settings. Nothing else changes.", { label: removing.label })}
          confirmLabel="Remove"
          danger
          onConfirm={() => remove(removing.id).then((ok) => ok && setEditing(null))}
          onClose={() => setRemoving(null)}
        />
      )}
    </section>
  );
}

/** 0.74: ComicVine in one row: the key's state, "Change key" and "Test". The budgets are technical settings. */
function ComicVineRow({ s, save }: { s: Settings; save: SaveSettings }) {
  const run = useRun();
  const [changing, setChanging] = useState(false);
  const [key, setKey] = useState("");
  const st = s.comicvine_state;
  const until = st?.paused_until ? new Date(st.paused_until * 1000).toLocaleString(locale()) : "";
  const testKey = () => run(() => api.post("/admin/comicvine/test", { api_key: key.trim() || null }), t("The ComicVine key works"));
  const e = entry("comicvine_api_key");
  return (
    <div className="basic-row">
      <div className="toggle-row" id={e.anchor}>
        <div>
          <div className="strong">ComicVine</div>
          <div className="muted small">
            {s.comicvine_api_key_set ? t("Saved key: {hint}.", { hint: s.comicvine_api_key_hint || t("set") }) : t("No key is set.")}{" "}
            {s.comicvine_api_key_set && (s.comicvine_auto ? t("Used automatically.") : t("Used only when you ask."))}
          </div>
          {st?.key_rejected && <div className="warn-text small">{t("ComicVine rejected the API key: nothing is sent until the key is saved again.")}</div>}
          {!st?.key_rejected && until && (
            <div className="warn-text small">
              {st?.reason === "blocked"
                ? t("ComicVine is paused until {time}: it blocked the key for heavy use. Stopped jobs continue by themselves afterwards.", { time: until })
                : t("ComicVine is paused until {time} (request limit). Stopped jobs continue by themselves afterwards.", { time: until })}
            </div>
          )}
        </div>
        <div className="row gap-s">
          {!changing && (
            <button className="btn btn-small" onClick={() => setChanging(true)}>
              {s.comicvine_api_key_set ? t("Change key") : t("Add key")}
            </button>
          )}
          <button className="btn btn-small" onClick={testKey} disabled={!s.comicvine_api_key_set && !key.trim()}>
            {t("Test")}
          </button>
        </div>
      </div>
      {changing && (
        <div className="row gap-s wrap center-v sub-setting">
          <input className="grow" type="password" placeholder={t("Paste a new API key")} value={key} onChange={(ev) => setKey(ev.target.value)} autoComplete="off" aria-label={t("ComicVine API key")} />
          <button
            className="btn btn-primary btn-small"
            disabled={!key.trim()}
            onClick={async () => {
              if (!(await save({ comicvine_api_key: key.trim() }))) return; // a refused key stays in the field
              setKey("");
              setChanging(false);
            }}
          >
            <Save size={14} /> {t("Save key")}
          </button>
          <button className="btn btn-small" onClick={() => (setChanging(false), setKey(""))}>
            {t("Cancel")}
          </button>
          <span className="muted small">
            {t("Get an API key after signing in at")}{" "}
            <a href="https://comicvine.gamespot.com/api/" target="_blank" rel="noreferrer">
              comicvine.gamespot.com/api
            </a>
          </span>
        </div>
      )}
    </div>
  );
}

/** 0.90: each ISBN catalogue's state: OK, paused until when, not asked (keyless Google), items waiting. */
function IsbnSourcesState() {
  const { data } = useQuery({
    queryKey: ["isbn-sources"],
    queryFn: () => api.get<{ sources: IsbnSourceState[] }>("/admin/isbn-sources"),
    staleTime: 30_000,
  });
  if (!data?.sources.length) return null;
  return (
    <ul className="sub-setting muted small isbn-sources" aria-label={t("ISBN catalogues")}>
      {data.sources.map((s) => (
        <li key={s.source} className={cx(s.state === "paused" && "warn-text")}>
          {sourceLine(s, t, locale())}
        </li>
      ))}
    </ul>
  );
}

/** the Google Books key of the ISBN lookup, handled like the ComicVine key (never shown again). */
function GoogleBooksKeyRow({ s, save }: { s: Settings; save: SaveSettings }) {
  const run = useRun();
  const qc = useQueryClient();
  const [changing, setChanging] = useState(false);
  const [key, setKey] = useState("");
  // 0.90: one request with the typed key (or the saved one); a refusal says why (key rejected, API off, quota)
  const testKey = () =>
    run(async () => {
      await api.post("/admin/google-books/test", { api_key: key.trim() || null });
      qc.invalidateQueries({ queryKey: ["isbn-sources"] });
    }, t("The Google Books key works"));
  const e = entry("google_books_api_key");
  const isSet = !!s.google_books_api_key_set;
  return (
    <div className="basic-row">
      <div className="toggle-row" id={entry("google_books_api_key").anchor}>
        <div>
          <div className="strong">{t(e.label)}</div>
          <Hint text={e.hint && t(e.hint)} />
          <div className="muted small">
            {isSet ? t("Saved key: {hint}.", { hint: s.google_books_api_key_hint || t("set") }) : t("No key is set.")}
          </div>
        </div>
        <div className="row gap-s">
          {!changing && (
            <button className="btn btn-small" onClick={() => setChanging(true)}>
              {isSet ? t("Change key") : t("Add key")}
            </button>
          )}
          {isSet && !changing && (
            <button className="btn btn-small" onClick={() => save({ google_books_api_key: "" })}>
              {t("Remove key")}
            </button>
          )}
          <button className="btn btn-small" onClick={testKey} disabled={!isSet && !key.trim()}>
            {t("Test")}
          </button>
        </div>
      </div>
      {changing && (
        <div className="row gap-s wrap center-v sub-setting">
          <input className="grow" type="password" placeholder={t("Paste a new API key")} value={key} onChange={(ev) => setKey(ev.target.value)} autoComplete="off" aria-label={t(e.label)} />
          <button
            className="btn btn-primary btn-small"
            disabled={!key.trim()}
            onClick={async () => {
              if (!(await save({ google_books_api_key: key.trim() }))) return; // a refused key stays in the field
              setKey("");
              setChanging(false);
            }}
          >
            <Save size={14} /> {t("Save key")}
          </button>
          <button className="btn btn-small" onClick={() => (setChanging(false), setKey(""))}>
            {t("Cancel")}
          </button>
          <span className="muted small">
            {t("Create a key in the Google Cloud console (APIs & Services -> Credentials) with the Books API switched on:")}{" "}
            <a href="https://console.cloud.google.com/apis/library/books.googleapis.com" target="_blank" rel="noreferrer">
              console.cloud.google.com
            </a>
          </span>
        </div>
      )}
    </div>
  );
}

/** The day's web searches, the AI clients of the users (MCP) and what the AI cost. */
function AiMore({ s, save }: { s: Settings; save: SaveSettings }) {
  const capable = s.ai_providers.some((p) => WEB_SEARCH_KINDS.includes(p.kind) || webSearchMode(p) === "external");
  return (
    <section className="panel" id="ai-more">
      <div className="panel-title">{t("AI limits and access")}</div>
      <NumberSetting
        {...reg("web_search_daily")}
        hint={webSearchBudgetHint(s)}
        value={s.web_search_daily ?? 1000}
        onSave={(v) => save({ web_search_daily: v })}
        inactive={capable ? webSearchWhyNot(s, t) : t("no AI provider can search the web")}
      />
      <Toggle {...reg("mcp_enabled")} checked={!!s.mcp_enabled} onChange={(v) => save({ mcp_enabled: v })} />
      {s.mcp_enabled && (
        <div className="sub-setting">
          <McpWarning />
          <p className="muted small">
            <Link to="/account#ai-clients">{t("Keys: Account → AI clients (MCP)")}</Link> ·{" "}
            <Link to="/admin/diagnostics?log=mcp#logs">{t("What the AI changed: the log")}</Link>
          </p>
        </div>
      )}
    </section>
  );
}

export default function MetadataSection() {
  const { settings: s, save } = useSettings();
  if (!s) return <div className="page-loading" />;
  return (
    <div className="settings">
      <section className="panel" id="auto-fill">
        <PresetSection s={s} save={save} />
        <div className="mt">
          <SelectSetting
            {...reg("ai_kind_vote")}
            value={s.ai_kind_vote ?? "unsure"}
            options={KIND_VOTE_MODES.map((v) => ({ id: v, label: kindVoteLabel(v, t) }))}
            onChange={(v) => save({ ai_kind_vote: v as Settings["ai_kind_vote"] })}
            inactive={kindVoteWhyNot(s, t)}
          />
          <ChoiceSetting setting="description_language_mode" s={s} save={save} />
          <Toggle {...reg("audiobook_web_covers")} checked={s.audiobook_web_covers ?? true} onChange={(v) => save({ audiobook_web_covers: v })} />
        </div>
      </section>
      <AiProvidersSection s={s} save={save} />
      <section className="panel" id="catalogues">
        <div className="panel-title">{t("Online catalogues")}</div>
        <ComicVineRow s={s} save={save} />
        <GoogleBooksKeyRow s={s} save={save} />
        <IsbnSourcesState />
      </section>
      <AiMore s={s} save={save} />
      <Fold id="fold-ai-usage" label={t("AI usage and cost")} holds={["ai-usage"]}>
        {s.ai_providers.length > 0 ? <AiUsagePanel /> : <p className="muted small" id="ai-usage">{t("AI usage and cost appear once an AI provider is set up.")}</p>}
      </Fold>
    </div>
  );
}
