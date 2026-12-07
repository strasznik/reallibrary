// Admin -> Settings, the index of /admin (moved out of pages/AdminPage.tsx in 0.90, a chunk loaded on first use):
// Basic and Advanced (0.74), the search, presets, providers, data sources, reader cache and thumbnails.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronUp, Info, Plus, Save, TriangleAlert } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, NavLink, useLocation } from "react-router";
import { api, type AiKind, type AiProviderEntry, type Library, type Settings, type SystemInfo } from "../../api";
import { AI_KIND_LABELS } from "../../components/AiProviderChooser";
import AiUsagePanel from "../../components/AiUsagePanel";
import { McpWarning } from "../../components/McpKeys";
import SmtpPanel from "../../components/SmtpPanel";
import WatchLaterSettings from "../../components/WatchLaterSettings";
import { Confirm } from "../../components/Modal";
import { useRun, useToast } from "../../components/Toast";
import { locale, t, tn } from "../../i18n";
import { bytes, cx, dateTime, LANGUAGES } from "../../util";
import { aiProvidersWhyNot, automaticWork, booksWhyNot, comicvineWhyNot, KIND_VOTE_MODES, kindVoteLabel, kindVoteWhyNot, orderWhyNot, overwriteWhyNot, settingsSummary, statusChips, webSearchWhyNot } from "../../settingsSummary";
import { currentPreset, presetChanges, PRESETS, type PresetId } from "../../settingsPresets";
import { createSerial } from "../../serial";
import { ADVANCED_GROUPS, anchorTarget, entry, groupStats, SETTINGS, type Section } from "../../settingsRegistry";
import { sourceLine, type IsbnSourceState } from "../../isbnLookup";
import { InactiveReason, ListSetting, NumberSetting, reg, Toggle, useSettings, type AiProviderInput, type SaveSettings } from "../../components/SettingControls";
import { PaletteTiles } from "../../components/PalettePicker";
import { PALETTES, setInstancePalette, type Palette } from "../../theme";
import { AI_KINDS, AI_KIND_NAMES, AiProviderCard, ExternalSearchCard, externalReady, KEY_KINDS, useChatGPTCallbackLink, WEB_SEARCH_KINDS, WebSearchShares, webSearchBudgetHint, webSearchMode } from "./AiProviders";

// --- settings: Basic / Advanced (0.74) ------------------------------------------------------

/** 0.74: whether Advanced is open, remembered per browser */
const ADVANCED_KEY = "rl-admin-advanced";

function readAdvanced(): boolean {
  try {
    return localStorage.getItem(ADVANCED_KEY) === "1";
  } catch {
    return false;
  }
}

function writeAdvanced(open: boolean) {
  try {
    localStorage.setItem(ADVANCED_KEY, open ? "1" : "0");
  } catch {
    /* storage unavailable: the page still works, it only forgets */
  }
}

/** 0.74: "What works now": the settings summary as a few chips (a warning stays open, the rest folds into "What the app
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

/** a preset change as words: "AI fills new comics, manga and books: on → off" */
function presetValue(v: boolean | string): string {
  if (v === true) return t("on");
  if (v === false) return t("off");
  return v === "comicvine_first" ? t("ComicVine first") : t("AI first");
}

/** 0.74: "Automatic filling of new items": one choice over the switches of Data sources - details
 *  (settingsPresets.ts). Computed from the stored switches; an odd mix is "Custom" and nothing is rewritten. */
function PresetSection({ s, save }: { s: Settings; save: SaveSettings }) {
  const current = currentPreset(s);
  const [pending, setPending] = useState<PresetId | null>(null);
  const plan = pending ? presetChanges(s, pending) : null;
  const noAi = !s.ai_providers.some((p) => p.enabled);
  const e = SETTINGS.find((x) => x.anchor === "set-preset")!;
  return (
    <section className="panel" id="auto-fill">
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
              <NavLink to={{ hash: "#sources" }}>{t("Show the switches")}</NavLink>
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
                    {t(entry(c.key, "sources").label)}: {presetValue(c.from)} → <b>{presetValue(c.to)}</b>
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
    </section>
  );
}

/** The AI providers' list and what changes it (the order is the priority: 1 = used first). 0.74: every change
 *  waits for the one before it and is built from the list the server sent last (not from this render's copy), so a
 *  name saved on blur and a click right after it never undo each other. Each resolves true when it was stored. */
function useAiProviders(s: Settings, save: SaveSettings) {
  const qc = useQueryClient();
  const serial = useRef(createSerial()).current;
  const providers = s.ai_providers;
  const latest = () => qc.getQueryData<Settings>(["settings"])?.ai_providers ?? providers;
  // the cards go back without keys: the server keeps a stored key unless a new one is sent
  const change = (edit: (list: AiProviderEntry[]) => AiProviderInput[]): Promise<boolean> =>
    serial(async () => {
      const ok = await save({ ai_providers: edit(latest()) });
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
  const { hash } = useLocation();
  const { providers, update, move, add: addProvider, remove } = useAiProviders(s, save);
  const [kind, setKind] = useState<AiKind>("local");
  const [editing, setEditing] = useState<string | null>(null);
  const [removing, setRemoving] = useState<AiProviderEntry | null>(null);
  const hasChatGPT = providers.some((p) => p.kind === "chatgpt");
  useEffect(() => {
    // /admin#ai (the ChatGPT sign-in notice): the ChatGPT card opens
    if (hash === "#ai") setEditing((cur) => cur ?? providers.find((p) => p.kind === "chatgpt")?.id ?? null);
  }, [hash, providers]);
  const add = async () => {
    const before = new Set(providers.map((p) => p.id));
    if (!(await addProvider({ kind, label: t(AI_KIND_NAMES[kind]) }))) return;
    const now = qc.getQueryData<Settings>(["settings"])?.ai_providers ?? [];
    setEditing(now.find((p) => !before.has(p.id))?.id ?? null); // the new card opens to fill in
  };
  const e = entry("ai_providers", "ai");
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

/** 0.74: ComicVine in one row: the key's state, "Change key" and "Test". The budgets are in Advanced. */
function ComicVineRow({ s, save }: { s: Settings; save: SaveSettings }) {
  const run = useRun();
  const [changing, setChanging] = useState(false);
  const [key, setKey] = useState("");
  const st = s.comicvine_state;
  const until = st?.paused_until ? new Date(st.paused_until * 1000).toLocaleString(locale()) : "";
  const testKey = () => run(() => api.post("/admin/comicvine/test", { api_key: key || null }), t("The ComicVine key works"));
  const e = entry("comicvine_api_key", "comicvine");
  return (
    <div className="basic-row" id="comicvine">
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
          <button className="btn btn-small" onClick={testKey} disabled={!s.comicvine_api_key_set && !key}>
            {t("Test")}
          </button>
        </div>
      </div>
      {changing && (
        <div className="row gap-s wrap center-v sub-setting">
          <input className="grow" type="password" placeholder={t("Paste a new API key")} value={key} onChange={(ev) => setKey(ev.target.value)} autoComplete="off" aria-label={t("ComicVine API key")} />
          <button
            className="btn btn-primary btn-small"
            disabled={!key}
            onClick={async () => {
              if (!(await save({ comicvine_api_key: key }))) return; // a refused key stays in the field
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

/** 0.74: the Basic page: the few settings the user changes (BASIC_SECTIONS); a row that cannot work now is
 *  left out instead of greyed (Advanced keeps the greyed rows with the reason). */
function BasicSettings({ s, save }: { s: Settings; save: SaveSettings }) {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const held = s.held_follow_up;
  const runHeld = () =>
    run(async () => {
      const r = await api.post<{ queued: boolean }>("/admin/follow-up/run", {});
      toast(r.queued ? t("Follow-up jobs queued") : t("Nothing was waiting"), "success");
      qc.invalidateQueries({ queryKey: ["settings"] });
    });
  const cacheGb = Math.max(1, Math.round((s.extract_cache_mb ?? 4096) / 1024));
  return (
    <>
      <PresetSection s={s} save={save} />
      <AiProvidersSection s={s} save={save} />
      <section className="panel basic-panel">
        <ComicVineRow s={s} save={save} />
        <div className="basic-row" id="dump">
          {/* 0.70: the follow-up of Dump accepts (jobs._follow_up) per burst of accepts, or held for the night */}
          <Toggle
            {...reg("dump_accept_follow_up", "dump")}
            hint={t("Duplicates, tags, AI metadata and previews of the accepted files, and new proposals for the other Dump files of the series. Off: an accept only files the comic; the rest runs at night (3:00) or when you start it.")}
            checked={s.dump_accept_follow_up !== false} onChange={(v) => save({ dump_accept_follow_up: v })} />
          {held && (
            <div className="row gap-s wrap center-v sub-setting">
              <span className="muted small">
                {held.comics === null
                  ? t("Follow-up jobs of earlier accepts are waiting for the night.")
                  : t("Follow-up jobs of {n} accepted files are waiting for the night.", { n: held.comics })}
              </span>
              <button className="btn btn-small" onClick={runHeld}>
                {t("Run them now")}
              </button>
            </div>
          )}
        </div>
        <div className="basic-row" id="display">
          <NumberSetting
            {...reg("cover_scale", "display")}
            value={s.cover_scale}
            suffix="%"
            onSave={async (v) => {
              await save({ cover_scale: v });
              qc.invalidateQueries({ queryKey: ["auth"] });
            }}
          />
          <DefaultPalette s={s} save={save} />
          <Toggle
            {...reg("allow_spoilers", "display")}
            checked={s.allow_spoilers}
            onChange={async (v) => {
              await save({ allow_spoilers: v });
              qc.invalidateQueries({ queryKey: ["comic"] });
              qc.invalidateQueries({ queryKey: ["series-detail"] });
            }}
          />
        </div>
        <div className="basic-row" id="trash">
          {/* the same setting as in Libraries -> Trash */}
          <NumberSetting {...reg("trash_retention_days", "trash")} value={s.trash_retention_days} suffix={t("days")} onSave={(v) => save({ trash_retention_days: v })} />
        </div>
        <div className="basic-row" id="reader-cache">
          {/* the same setting as the slider in Advanced -> Disk and cache */}
          <NumberSetting
            {...reg("extract_cache_mb", "reader-cache")}
            value={cacheGb}
            suffix="GB"
            onSave={async (v) => {
              await save({ extract_cache_mb: Math.max(1, v) * 1024 });
              qc.invalidateQueries({ queryKey: ["reader-cache"] });
            }}
          />
        </div>
      </section>
    </>
  );
}

/** the instance's colour palette (everyone without a choice of their own; also the sign-in page). */
function DefaultPalette({ s, save }: { s: Settings; save: SaveSettings }) {
  const qc = useQueryClient();
  const e = reg("default_palette", "display");
  const value = (PALETTES.some((p) => p.id === s.default_palette) ? s.default_palette : "paper") as Palette;
  return (
    <div id={e.id} className="toggle-row toggle-row-block">
      <div>
        <div className="strong">{e.label}</div>
        <div className="muted small">{e.hint}</div>
      </div>
      <PaletteTiles
        value={value}
        label={e.label}
        onChange={async (p) => {
          // shown once saved (a user's own choice still wins on their device); a failed save changes nothing
          if (!(await save({ default_palette: p }))) return;
          setInstancePalette(p);
          qc.invalidateQueries({ queryKey: ["auth"] });
        }}
      />
    </div>
  );
}

/** 0.74: one folded group of Advanced: its name, how many settings it has and how many differ from their default. */
function AdvancedGroup({ group, s, open, onToggle, children }: { group: Section; s: Settings; open: boolean; onToggle: (open: boolean) => void; children: ReactNode }) {
  const { total, changed } = groupStats(group.id, s);
  return (
    <details id={group.id} className="panel adv-group" open={open} onToggle={(e) => onToggle(e.currentTarget.open)}>
      <summary>
        <span className="strong">{t(group.label)}</span>
        <span className="muted small nowrap">{tn(total, "1 setting", "{n} settings")}</span>
        {changed > 0 && (
          <span className="chip changed-badge" title={t("Settings that differ from their default")}>
            {t("changed: {n}", { n: changed })}
          </span>
        )}
      </summary>
      {open && <div className="adv-body">{children}</div>}
    </details>
  );
}

/** 0.46: who fills new comics and books, the AI's automatic fill, the one ComicVine switch, what an automatic
 *  ComicVine match may replace, and (0.74) the two ComicVine-only automatic jobs. */
function DataSources({ s, save }: { s: Settings; save: SaveSettings }) {
  const qc = useQueryClient();
  const order = s.metadata_order ?? "ai_first";
  const book = s.book_source ?? "filename_ai";
  const aiOn = s.auto_ai_fill && s.ai_providers.some((p) => p.enabled);
  const orderReg = reg("metadata_order", "sources");
  const bookReg = reg("book_source", "sources");
  const langReg = reg("auto_ai_language", "sources");
  const modeReg = reg("description_language_mode", "sources");
  const descMode = s.description_language_mode ?? "app";
  const kindReg = reg("ai_kind_vote", "sources");
  const kindVote = s.ai_kind_vote ?? "unsure";
  return (
    <>
      <p className="muted small">
        {t("What fills a new comic, manga or book once it reaches a library. Fields you edited are never changed, and “Match on ComicVine” and “AI assist” stay available for every comic.")}
      </p>
      <div id={orderReg.id} className={cx("toggle-row", orderWhyNot(s, t) && "inactive")}>
        <div>
          <div className="strong">{orderReg.label}</div>
          <div className="muted small">{orderReg.hint}</div>
          {!aiOn && (
            <div className="warn-text small">
              {order === "comicvine_first"
                ? t("No AI fills new comics, manga and books now: ComicVine matches the comics and manga alone (when it is used automatically); books wait for the AI.")
                : t("No AI fills new comics, manga and books now: with “AI first” they wait for one, or choose “ComicVine first” for comics and manga.")}
            </div>
          )}
          <InactiveReason why={orderWhyNot(s, t)} />
        </div>
        <div className="segmented small" role="radiogroup" aria-label={orderReg.label}>
          {(["ai_first", "comicvine_first"] as const).map((v) => (
            <button key={v} type="button" role="radio" aria-checked={order === v} className={cx(order === v && "active")} onClick={() => save({ metadata_order: v })}>
              {v === "ai_first" ? t("AI first") : t("ComicVine first")}
            </button>
          ))}
        </div>
      </div>
      <Toggle className="sub-setting" {...reg("cv_overwrite", "sources")} checked={s.cv_overwrite} onChange={(v) => save({ cv_overwrite: v })} inactive={overwriteWhyNot(s, t)} />
      <Toggle {...reg("auto_ai_fill", "sources")} checked={s.auto_ai_fill} onChange={(v) => save({ auto_ai_fill: v })} inactive={s.auto_ai_fill ? aiProvidersWhyNot(s, t) : ""} />
      <Toggle {...reg("auto_ai_publishers", "sources")} checked={s.auto_ai_publishers} onChange={(v) => save({ auto_ai_publishers: v })} inactive={s.auto_ai_publishers ? aiProvidersWhyNot(s, t) : ""} />
      {/* 1.4: when the AI votes on what a Dump file is (services/dump_kind_check.py) */}
      <div id={kindReg.id} className={cx("toggle-row", kindVoteWhyNot(s, t) && "inactive")}>
        <div>
          <div className="strong">{kindReg.label}</div>
          <div className="muted small">{kindReg.hint}</div>
          <InactiveReason why={kindVoteWhyNot(s, t)} />
        </div>
        <div className="segmented small" role="radiogroup" aria-label={kindReg.label}>
          {KIND_VOTE_MODES.map((v) => (
            <button key={v} type="button" role="radio" aria-checked={kindVote === v} className={cx(kindVote === v && "active")} onClick={() => save({ ai_kind_vote: v })}>
              {kindVoteLabel(v, t)}
            </button>
          ))}
        </div>
      </div>
      <Toggle
        {...reg("auto_ai_run_check", "sources")}
        checked={s.auto_ai_run_check ?? true}
        onChange={(v) => save({ auto_ai_run_check: v })}
        inactive={(s.auto_ai_run_check ?? true) ? webSearchWhyNot(s, t) : ""}
      />
      {/* 0.74: the app's language, or each publication's (services/description_language.py) */}
      <div id={modeReg.id} className="toggle-row">
        <div>
          <div className="strong">{modeReg.label}</div>
          <div className="muted small">{modeReg.hint}</div>
        </div>
        <div className="segmented small" role="radiogroup" aria-label={modeReg.label}>
          {(["app", "publication"] as const).map((v) => (
            <button key={v} type="button" role="radio" aria-checked={descMode === v} className={cx(descMode === v && "active")} onClick={() => save({ description_language_mode: v })}>
              {v === "app" ? t("the app (chosen below)") : t("the publication")}
            </button>
          ))}
        </div>
      </div>
      <label id={langReg.id} className={cx("toggle-row", !s.auto_ai_fill && "inactive")}>
        <div>
          <div className="strong">{langReg.label}</div>
          <div className="muted small">{langReg.hint}</div>
          <InactiveReason why={s.auto_ai_fill ? "" : t("“AI fills new comics, manga and books” is off")} />
        </div>
        <select value={s.auto_ai_language} onChange={(e) => save({ auto_ai_language: e.target.value })}>
          <option value="en">{t("English")}</option>
          <option value="pl">{t("Polish")}</option>
        </select>
      </label>
      <Toggle {...reg("comicvine_auto", "sources")} checked={s.comicvine_auto} onChange={(v) => save({ comicvine_auto: v })} />
      <Toggle {...reg("cv_series_descriptions", "sources")} checked={s.cv_series_descriptions} onChange={(v) => save({ cv_series_descriptions: v })} inactive={comicvineWhyNot(s, t)} />
      <Toggle
        {...reg("track_new_volumes", "sources")}
        checked={s.track_new_volumes}
        inactive={comicvineWhyNot(s, t)}
        onChange={async (v) => {
          await save({ track_new_volumes: v });
          qc.invalidateQueries({ queryKey: ["home"] });
          qc.invalidateQueries({ queryKey: ["series-detail"] });
        }}
      />
      <Toggle
        {...reg("update_check", "sources")}
        checked={s.update_check !== false}
        onChange={async (v) => {
          await save({ update_check: v });
          qc.invalidateQueries({ queryKey: ["auth"] });
        }}
      />
      <Toggle {...reg("article_fetch", "sources")} checked={s.article_fetch !== false} onChange={(v) => save({ article_fetch: v })} />
      <div id={bookReg.id} className={cx("toggle-row", booksWhyNot(s, t) && "inactive")}>
        <div>
          <div className="strong">{bookReg.label}</div>
          <div className="muted small">{bookReg.hint}</div>
          <InactiveReason why={booksWhyNot(s, t)} />
        </div>
        <div className="segmented small" role="radiogroup" aria-label={bookReg.label}>
          {(["filename_ai", "filename"] as const).map((v) => (
            <button key={v} type="button" role="radio" aria-checked={book === v} className={cx(book === v && "active")} onClick={() => save({ book_source: v })}>
              {v === "filename_ai" ? t("File name + AI") : t("File name only")}
            </button>
          ))}
        </div>
      </div>
      <Toggle {...reg("isbn_lookup_auto", "sources")} checked={s.isbn_lookup_auto ?? true} onChange={(v) => save({ isbn_lookup_auto: v })} />
      <IsbnSourcesState />
      <GoogleBooksKeyRow s={s} save={save} />
      <Toggle {...reg("audiobook_web_covers", "sources")} checked={s.audiobook_web_covers ?? true} onChange={(v) => save({ audiobook_web_covers: v })} />
    </>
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
  const e = entry("google_books_api_key", "sources");
  const isSet = !!s.google_books_api_key_set;
  return (
    <div className="basic-row">
      <div className="toggle-row" id={entry("google_books_api_key", "sources").anchor}>
        <div>
          <div className="strong">{e.label}</div>
          <div className="muted small">{e.hint}</div>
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
          <input className="grow" type="password" placeholder={t("Paste a new API key")} value={key} onChange={(ev) => setKey(ev.target.value)} autoComplete="off" aria-label={e.label} />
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

/** 0.74: AI - details: the AI settings beside the providers (Basic), the two daily caps of the tools and the usage. */
function AiDetails({ s, save }: { s: Settings; save: SaveSettings }) {
  const providers = s.ai_providers;
  const enabledCount = providers.filter((p) => p.enabled).length;
  const none = providers.length ? "" : t("no AI provider is set up");
  const capable = providers.some((p) => WEB_SEARCH_KINDS.includes(p.kind));
  return (
    <>
      <Toggle
        {...reg("ai_ask_provider", "ai-details")}
        checked={s.ai_ask_provider}
        onChange={(v) => save({ ai_ask_provider: v })}
        inactive={enabledCount > 1 ? "" : t("fewer than two AI providers are switched on")}
      />
      <NumberSetting {...reg("ai_search_timeout", "ai-details")} value={s.ai_search_timeout ?? 20} suffix={t("seconds")} onSave={(v) => save({ ai_search_timeout: v })} inactive={none} />
      <NumberSetting {...reg("tag_cleanup_batch", "ai-details")} value={s.tag_cleanup_batch ?? 250} onSave={(v) => save({ tag_cleanup_batch: v })} inactive={none} />
      <NumberSetting
        {...reg("web_search_daily", "ai-details")}
        hint={webSearchBudgetHint(s)}
        value={s.web_search_daily ?? 1000}
        onSave={(v) => save({ web_search_daily: v })}
        inactive={capable ? webSearchWhyNot(s, t) : t("no AI provider can search the web")}
      />
      <WebSearchShares s={s} save={save} />
      <NumberSetting {...reg("series_descriptions_daily", "ai-details")} value={s.series_descriptions_daily ?? 100} onSave={(v) => save({ series_descriptions_daily: v })} />
      <NumberSetting {...reg("author_bios_daily", "ai-details")} value={s.author_bios_daily ?? 20} onSave={(v) => save({ author_bios_daily: v })} />
      <Toggle {...reg("mcp_enabled", "ai-details")} checked={!!s.mcp_enabled} onChange={(v) => save({ mcp_enabled: v })} />
      <div className="sub-setting">
        <McpWarning />
        <p className="muted small">
          <Link to="/account#ai-clients">{t("Keys: Account → AI clients (MCP)")}</Link> ·{" "}
          <Link to="/admin/diagnostics?log=mcp#logs">{t("What the AI changed: the log")}</Link>
        </p>
      </div>
      <p className="muted small">{t("Claude Pro/Max subscriptions cannot be used by other apps (Anthropic's terms) — use an API key.")}</p>
      {providers.length > 0 ? <AiUsagePanel /> : <p className="muted small" id="ai-usage">{t("AI usage and cost appear once an AI provider is set up.")}</p>}
    </>
  );
}

/** 0.74: ComicVine - limits (both budgets stay). */
function ComicVineLimits({ s, save }: { s: Settings; save: SaveSettings }) {
  return (
    <>
      <p className="muted small">
        {t("By hand, whenever a key is saved: Match on ComicVine, the ComicVine buttons in the editor and on the series page, describe, releases, Test. Automatically only with “Use ComicVine automatically” (Where the data comes from): “ComicVine first”, ComicVine after the AI, series descriptions, new manga volumes, story arc lists.")}{" "}
        <NavLink to="/admin/diagnostics">{t("Requests in the last hour: Diagnostics")}</NavLink>
      </p>
      <NumberSetting {...reg("comicvine_hourly_total", "comicvine-limits")} value={s.comicvine_hourly_total ?? 150} onSave={(v) => save({ comicvine_hourly_total: v })} />
      <NumberSetting {...reg("comicvine_window_total", "comicvine-limits")} value={s.comicvine_window_total ?? 25} onSave={(v) => save({ comicvine_window_total: v })} />
    </>
  );
}

/** 0.74: Advanced: every other setting in folded groups (ADVANCED_GROUPS), greyed with the reason when it cannot
 *  work now. A group's content is built only while it is open. */
function AdvancedSettings({ s, save, open, onToggle }: { s: Settings; save: SaveSettings; open: Set<string>; onToggle: (id: string, open: boolean) => void }) {
  const qc = useQueryClient();
  const { data: sys } = useQuery({ queryKey: ["system"], queryFn: () => api.get<SystemInfo>("/admin/system"), refetchInterval: 10000 });
  const watcherState: Record<string, string> = {
    watching: sys?.watcher.mode === "polling" ? t("active (polling)") : t("active (file system events)"),
    disabled: t("off"),
    error: `${t("error")}: ${sys?.watcher.error ?? ""}`,
    "no-folders": t("no folders to watch"),
    stopped: t("stopped"),
  };
  const watchOff = s.watch_enabled ? "" : t("“Detect new files automatically” is off");
  const content: Record<string, () => ReactNode> = {
    sources: () => <DataSources s={s} save={save} />,
    "ai-details": () => <AiDetails s={s} save={save} />,
    "comicvine-limits": () => <ComicVineLimits s={s} save={save} />,
    files: () => (
      <>
        <Toggle {...reg("write_sidecars", "files")} checked={s.write_sidecars} onChange={(v) => save({ write_sidecars: v })} />
        <Toggle {...reg("write_comicinfo", "files")} checked={s.write_comicinfo} onChange={(v) => save({ write_comicinfo: v })} />
        <Toggle {...reg("comicinfo_convert", "files")} checked={s.comicinfo_convert} onChange={(v) => save({ comicinfo_convert: v })} />
        <p className="muted small">
          <NavLink to="/admin/tools#comicinfo">{t("Write ComicInfo.xml into every CBZ now: Tools")}</NavLink>
        </p>
        {/* 0.56: the full-text index of books (services/fulltext.py) */}
        <Toggle {...reg("fulltext_index", "files")} checked={s.fulltext_index} onChange={(v) => save({ fulltext_index: v })} />
      </>
    ),
    watch: () => (
      <>
        <p className="muted small">
          {t("Status")}: <b>{sys ? watcherState[sys.watcher.state] ?? sys.watcher.state : "…"}</b>. {t("Last full scan")}: {dateTime(s.last_scan_at)}.{" "}
          <NavLink to="/admin/tools#tool-scan">{t("Scan for changes now: Tools")}</NavLink>
        </p>
        <Toggle {...reg("watch_enabled", "watch")} checked={s.watch_enabled} onChange={(v) => save({ watch_enabled: v })} />
        <Toggle {...reg("watch_force_polling", "watch")} checked={s.watch_force_polling} onChange={(v) => save({ watch_force_polling: v })} inactive={watchOff} />
        <NumberSetting
          {...reg("watch_poll_seconds", "watch")}
          value={s.watch_poll_seconds}
          suffix="s"
          onSave={(v) => save({ watch_poll_seconds: v })}
          inactive={watchOff || (s.watch_force_polling ? "" : t("“Check the folders every so often” is off"))}
        />
        <NumberSetting {...reg("watch_debounce_seconds", "watch")} value={s.watch_debounce_seconds} suffix="s" onSave={(v) => save({ watch_debounce_seconds: v })} />
        <Toggle {...reg("unpack_zips", "watch")} checked={s.unpack_zips} onChange={(v) => save({ unpack_zips: v })} />
        <NumberSetting {...reg("max_upload_gb", "watch")} value={s.max_upload_gb} suffix="GB" onSave={(v) => save({ max_upload_gb: v })} />
      </>
    ),
    cache: () => (
      <>
        <ReaderCachePanel>
          <NumberSetting {...reg("cache_expire_days", "cache")} value={s.cache_expire_days} suffix={t("days")} onSave={(v) => save({ cache_expire_days: v })} />
        </ReaderCachePanel>
        <ThumbsPanel />
        {/* 0.46: the daily maintenance; what it would do now, and doing it by hand: Tools */}
        <div className="settings-subtitle" id="maintenance">
          {t("Daily maintenance")}
        </div>
        <Toggle
          {...reg("auto_disk_cleanup", "cache")}
          hint={
            <>
              {t("Junk, leftover working files and empty folders; a job runs only when there is something to remove.")}{" "}
              <NavLink to="/admin/tools#cleanup">{t("See what would go, or clean up now: Tools")}</NavLink>
            </>
          }
          checked={s.auto_disk_cleanup}
          onChange={(v) => save({ auto_disk_cleanup: v })}
        />
        <Toggle
          className="sub-setting"
          {...reg("auto_tidy_folders", "cache")}
          checked={s.auto_tidy_folders}
          onChange={(v) => save({ auto_tidy_folders: v })}
          inactive={s.auto_disk_cleanup ? "" : t("the daily cleanup is off")}
        />
        <NumberSetting {...reg("forget_missing_after_days", "cache")} value={s.forget_missing_after_days} suffix={t("days")} onSave={(v) => save({ forget_missing_after_days: v })} />
        <p className="muted small">
          <NavLink to="/admin/tools#missing">{t("The files missing now, and forgetting them by hand: Tools")}</NavLink>
        </p>
      </>
    ),
    ocr: () => {
      const langs = reg("ocr_langs", "ocr");
      const fallback = reg("default_language", "ocr");
      return (
        <>
          <Toggle
            {...reg("ocr_enabled", "ocr")}
            hint={sys && !sys.ocr_available ? t("Note: tesseract is not installed in this environment.") : t("Reads “Originally published as …” from the indicia page.")}
            checked={s.ocr_enabled}
            onChange={(v) => save({ ocr_enabled: v })}
          />
          <label id={langs.id} className="toggle-row">
            <div>
              <div className="strong">{langs.label}</div>
              <div className="muted small">{langs.hint}</div>
            </div>
            <input className="num-input wide" defaultValue={s.ocr_langs} onBlur={(e) => e.target.value !== s.ocr_langs && save({ ocr_langs: e.target.value })} />
          </label>
          <Toggle {...reg("detect_language_ocr", "ocr")} checked={s.detect_language_ocr} onChange={(v) => save({ detect_language_ocr: v })} />
          <label id={fallback.id} className={cx("toggle-row", !s.detect_language_ocr && "inactive")}>
            <div>
              <div className="strong">{fallback.label}</div>
              <div className="muted small">{fallback.hint}</div>
              <InactiveReason why={s.detect_language_ocr ? "" : t("the detection by OCR is off (only “Detect again” in Tools uses it)")} />
            </div>
            <select value={s.default_language} onChange={(e) => save({ default_language: e.target.value })}>
              <option value="">{t("Leave unknown")}</option>
              {LANGUAGES.map(([code, name]) => (
                <option key={code} value={code}>
                  {t(name)}
                </option>
              ))}
            </select>
          </label>
          {s.install_language && (
            <div id="install-language" className="toggle-row">
              <div>
                <div className="strong">{t("Install language")}</div>
                <div className="muted small">{t("The language of the folders the app writes for your own notes and files, of the tags the AI gives books and of the starting list of book types. Chosen in the setup wizard; it does not change, so one library never mixes two languages.")}</div>
              </div>
              <span className="strong">{t(LANGUAGES.find(([code]) => code === s.install_language)?.[1] ?? s.install_language)}</span>
            </div>
          )}
        </>
      );
    },
    names: () => (
      <>
        <p className="muted small">{t("The app ships general lists for reading file names and tags. Add what your own files need; the built-in entries stay.")}</p>
        <ListSetting {...reg("extra_shop_suffixes", "names")} value={s.extra_shop_suffixes ?? []} builtIn={s.shipped_lists?.extra_shop_suffixes} onSave={(v) => save({ extra_shop_suffixes: v })} />
        <ListSetting {...reg("extra_source_tags", "names")} value={s.extra_source_tags ?? []} builtIn={s.shipped_lists?.extra_source_tags} onSave={(v) => save({ extra_source_tags: v })} />
        <ListSetting {...reg("extra_scan_words", "names")} value={s.extra_scan_words ?? []} builtIn={s.shipped_lists?.extra_scan_words} onSave={(v) => save({ extra_scan_words: v })} />
        <ListSetting {...reg("extra_tag_markers", "names")} value={s.extra_tag_markers ?? []} builtIn={s.shipped_lists?.extra_tag_markers} onSave={(v) => save({ extra_tag_markers: v })} />
        <ListSetting {...reg("extra_tag_stop_words", "names")} value={s.extra_tag_stop_words ?? []} builtIn={s.shipped_lists?.extra_tag_stop_words} onSave={(v) => save({ extra_tag_stop_words: v })} />
        <ListSetting {...reg("extra_book_tags", "names")} value={s.extra_book_tags ?? []} builtIn={s.shipped_lists?.extra_book_tags} onSave={(v) => save({ extra_book_tags: v })} />
        <ListSetting {...reg("extra_publisher_aliases", "names")} value={s.extra_publisher_aliases ?? []} builtIn={s.shipped_lists?.extra_publisher_aliases} onSave={(v) => save({ extra_publisher_aliases: v })} />
        <ListSetting {...reg("extra_non_publishers", "names")} value={s.extra_non_publishers ?? []} builtIn={s.shipped_lists?.extra_non_publishers} onSave={(v) => save({ extra_non_publishers: v })} />
      </>
    ),
    "display-more": () => (
      <Toggle
        {...reg("confirm_tag_delete", "display-more")}
        checked={s.confirm_tag_delete}
        onChange={async (v) => {
          await save({ confirm_tag_delete: v });
          qc.invalidateQueries({ queryKey: ["auth"] });
        }}
      />
    ),
    email: () => <SmtpPanel />,
    "watch-later": () => <WatchLaterSettings s={s} save={save} />,
  };
  return (
    <div className="adv-groups">
      {ADVANCED_GROUPS.map((g) => (
        <AdvancedGroup key={g.id} group={g} s={s} open={open.has(g.id)} onToggle={(o) => onToggle(g.id, o)}>
          {content[g.id]?.()}
        </AdvancedGroup>
      ))}
    </div>
  );
}

export default function GeneralSettings() {
  const { settings: s, save } = useSettings();
  const { hash, state } = useLocation();
  const [advanced, setAdvanced] = useState(readAdvanced);
  const [open, setOpen] = useState<Set<string>>(() => new Set());
  const [autoOpen, setAutoOpen] = useState(false);
  const loaded = !!s;
  useEffect(() => {
    // an anchor of this page (old section links, the chips, the settings search): open what holds it, then scroll
    const target = loaded ? anchorTarget(hash) : null;
    if (!target) return;
    if (target.view === "advanced") {
      setAdvanced(true);
      writeAdvanced(true);
    }
    if (target.group) setOpen((o) => new Set(o).add(target.group!));
    if (target.auto) setAutoOpen(true);
    let tries = 0;
    const timer = window.setInterval(() => {
      tries += 1;
      const el = document.getElementById(target.id);
      if (!el && tries < 40) return;
      window.clearInterval(timer);
      if (!el) return;
      el.scrollIntoView({ behavior: "smooth", block: "start" });
      el.classList.add("flash");
      window.setTimeout(() => el.classList.remove("flash"), 2200);
    }, 100);
    return () => window.clearInterval(timer);
  }, [hash, loaded, state]);
  if (!s) return <div className="page-loading" />;
  const toggleAdvanced = () => {
    setAdvanced(!advanced);
    writeAdvanced(!advanced);
  };
  return (
    <div className="settings">
      <StatusStrip s={s} autoOpen={autoOpen} onAuto={setAutoOpen} />
      <BasicSettings s={s} save={save} />
      <button className="btn advanced-toggle" aria-expanded={advanced} aria-controls="advanced" onClick={toggleAdvanced}>
        {advanced ? <ChevronUp size={16} /> : <ChevronDown size={16} />} {advanced ? t("Hide advanced settings") : t("Show advanced settings")}
      </button>
      {advanced && (
        <div id="advanced">
          <AdvancedSettings
            s={s}
            save={save}
            open={open}
            onToggle={(id, isOpen) =>
              setOpen((o) => {
                const next = new Set(o);
                if (isOpen) next.add(id);
                else next.delete(id);
                return next;
              })
            }
          />
        </div>
      )}
    </div>
  );
}

interface ReaderCacheDisk {
  mount: string;
  folder: string;
  free: number;
  total: number;
  current: boolean;
  is_data: boolean;
  holds_library: boolean;
  same_disk_as_listed: boolean;
}

interface ReaderCacheState {
  path: string;
  preferred: string | null;
  fallback: boolean;
  source: "admin" | "env" | "default";
  used: number;
  limit_mb: number | null;
  disks: ReaderCacheDisk[];
  /** a move job is queued or running: the old disk stays "in use" until it finishes */
  moving: boolean;
  job_id?: number;
}

const GB = 1024 * 1024 * 1024;

/** A folder the admin can put on another disk (reader cache, thumbnails): the disk list, the move as a job. */
function DiskChoice({
  id,
  kind,
  title,
  description,
  fallbackText,
  confirmTitle,
  confirmText,
  children,
}: {
  /** 0.74: the element id (the settings search jumps to it) */
  id?: string;
  kind: "reader-cache" | "thumbs";
  title: string;
  description: string;
  fallbackText: string;
  confirmTitle: (disk: string) => string;
  confirmText: (folder: string) => string;
  children?: (st: ReaderCacheState) => ReactNode;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [moving, setMoving] = useState<ReaderCacheDisk | null>(null);
  const { data: st } = useQuery({
    queryKey: [kind],
    queryFn: () => api.get<ReaderCacheState>(`/admin/${kind}`),
    refetchInterval: (q) => (q.state.data?.moving ? 5000 : false), // until the move job finishes
  });
  const busy = !!st?.moving;
  const wasBusy = useRef(false);
  useEffect(() => {
    if (wasBusy.current && !busy) qc.invalidateQueries({ queryKey: ["auth"] }); // the fallback notice may change
    wasBusy.current = busy;
  }, [busy, qc]);
  if (!st) return null;
  // called from Confirm, which reports a failure and keeps the dialog open
  const move = async (disk: ReaderCacheDisk) => {
    qc.setQueryData([kind], await api.put<ReaderCacheState>(`/admin/${kind}`, { mount: disk.mount }));
    toast(t("Moving — progress in the jobs panel"));
  };
  const diskName = (d: ReaderCacheDisk) => (d.is_data ? t("Data folder (default)") : d.mount);

  return (
    <section className="panel" id={id}>
      <div className="panel-title">{title}</div>
      <p className="muted small">{description}</p>
      {st.fallback && <div className="alert alert-warn">{fallbackText.replace("{path}", st.preferred ?? "")}</div>}
      {busy && <div className="alert alert-info">{t("Moving — progress in the jobs panel")}</div>}
      <div className="disk-list">
        {st.disks.map((d) => (
          <label key={d.mount} className={cx("disk-option", d.current && "current")}>
            <input type="radio" name={`${kind}-disk`} checked={d.current} disabled={busy} onChange={() => !d.current && setMoving(d)} />
            <div className="grow">
              <div className="strong break">
                {diskName(d)}
                {d.current && <span className="fmt fmt-read"> {t("in use")}</span>}
              </div>
              <div className="muted small break">{d.folder}</div>
              <div className="muted small">
                {t("{free} free of {total}", { free: bytes(d.free), total: bytes(d.total) })}
                {d.holds_library && <span className="warn-text"> · {t("library disk: the HDDs would not rest")}</span>}
                {d.same_disk_as_listed && <span> · {t("same disk as one above")}</span>}
              </div>
            </div>
          </label>
        ))}
      </div>
      <p className="muted small">
        {t("A disk shows up here once it is mounted into the container (one line in docker-compose.yml).")}
      </p>
      {children?.(st)}
      {moving && (
        <Confirm
          title={confirmTitle(diskName(moving))}
          text={confirmText(moving.folder)}
          confirmLabel="Use this disk"
          onConfirm={() => move(moving)}
          onClose={() => setMoving(null)}
        />
      )}
    </section>
  );
}

/** Where comics are extracted for reading (pick a disk) and how much space they may take (slider); ``children``:
 * further settings of the cache (0.46: the expiry). */
function ReaderCachePanel({ children }: { children?: ReactNode }) {
  const qc = useQueryClient();
  const run = useRun();
  const [limitGb, setLimitGb] = useState<number | null>(null);
  const saveLimit = (gb: number) =>
    run(async () => {
      await api.put("/admin/settings", { extract_cache_mb: gb * 1024 });
      qc.invalidateQueries({ queryKey: ["reader-cache"] });
      qc.invalidateQueries({ queryKey: ["settings"] });
    }, t("Saved"));

  return (
    <DiskChoice
      id="set-reader_cache_path"
      kind="reader-cache"
      title={t("Reader cache")}
      description={t("A comic is extracted here once when you open it (with the reader's page thumbnails), so pages load fast and the library disks can sleep while you read. Put it on an SSD if you have one. Everything here is a working copy: it can be deleted at any time.")}
      fallbackText={t("The chosen disk ({path}) is not available. Comics are extracted into the data folder meanwhile; reading can be slower unless that is an SSD. It switches back by itself when the disk returns.")}
      confirmTitle={(disk) => t("Use {disk} for the reader cache?", { disk })}
      confirmText={(folder) => t("A folder {folder} is created there. Copies extracted so far are removed from the old place; comics are extracted again on their next read.", { folder })}
    >
      {(st) => {
        const current = st.disks.find((d) => d.current);
        // the slider goes up to what the chosen disk can hold (what is free + what the cache already uses)
        const maxGb = Math.max(1, Math.floor(((current?.free ?? 0) + st.used) / GB));
        const value = limitGb ?? Math.min(maxGb, Math.max(1, Math.round((st.limit_mb ?? 4096) / 1024)));
        return (
          <>
          <label className="field" id={entry("extract_cache_mb", "cache").anchor}>
            <span>
              {t("Size limit")}: <strong>{value} GB</strong> <span className="muted small">· {t("now used: {used}", { used: bytes(st.used) })}</span>
            </span>
            <input
              type="range"
              min={1}
              max={maxGb}
              step={1}
              value={Math.min(value, maxGb)}
              onChange={(e) => setLimitGb(Number(e.target.value))}
              onMouseUp={() => limitGb !== null && saveLimit(limitGb)}
              onTouchEnd={() => limitGb !== null && saveLimit(limitGb)}
              onKeyUp={() => limitGb !== null && saveLimit(limitGb)}
            />
            <span className="muted small">{t("When the limit is reached, the comics read longest ago are removed from the cache first.")}</span>
          </label>
          {children}
          </>
        );
      }}
    </DiskChoice>
  );
}

/** Where covers and page previews are kept: a separate disk choice; moving carries them over. */
function ThumbsPanel() {
  return (
    <DiskChoice
      id="set-thumbs_path"
      kind="thumbs"
      title={t("Thumbnails (covers and page previews)")}
      description={t("Covers and page previews, built once from your files. Default: the data folder. Pick an SSD if the data folder is not on one.")}
      fallbackText={t("The chosen disk ({path}) is not available. Covers and page previews show again when it returns; they are not rebuilt from your files meanwhile.")}
      confirmTitle={(disk) => t("Use {disk} for thumbnails?", { disk })}
      confirmText={(folder) => t("A folder {folder} is created there and the covers and page previews are moved into it as a job. They keep showing from the old place until the move is done.", { folder })}
    >
      {(st) => <p className="muted small">{t("now used: {used}", { used: bytes(st.used) })}</p>}
    </DiskChoice>
  );
}
