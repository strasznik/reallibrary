// Admin -> Technical settings: the ones almost nobody changes, one row each, generic by the kind of their value. A row
// that differs from its default says so and can go back. No menu entry: the Overview and the settings search lead here.
import { useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Link } from "react-router";
import type { Settings } from "../../api";
import { Hint, InactiveReason, NumberSetting, reg, SelectSetting, Toggle, useSettings, type SaveSettings, type SettingsPatch } from "../../components/SettingControls";
import { t } from "../../i18n";
import { presetKeysInUse } from "../../settingsPresets";
import { changedTechnical, TECHNICAL_GROUPS, technicalOf, type SettingEntry } from "../../settingsRegistry";
import { aiProvidersWhyNot, booksWhyNot, comicvineWhyNot, orderWhyNot, overwriteWhyNot, webSearchWhyNot } from "../../settingsSummary";
import { cx, LANGUAGES } from "../../util";
import { WATCH_STYLES } from "../../watchStyles";
import { WebSearchShares } from "./AiProviders";

type Options = { id: string; label: string }[];

/** the choices of the settings that hold one word of a list */
function optionsOf(key: string): Options | null {
  switch (key) {
    case "metadata_order":
      return [{ id: "ai_first", label: t("AI first") }, { id: "comicvine_first", label: t("ComicVine first") }];
    case "book_source":
      return [{ id: "filename_ai", label: t("File name + AI") }, { id: "filename", label: t("File name only") }];
    case "auto_ai_language":
      return [{ id: "en", label: t("English") }, { id: "pl", label: t("Polish") }];
    case "default_language":
      return [{ id: "", label: t("Leave unknown") }, ...LANGUAGES.map(([id, name]) => ({ id, label: t(name) }))];
    case "watch_later_style":
      return WATCH_STYLES.map((x) => ({ id: x.id, label: t(x.label) }));
    default:
      return null;
  }
}

const suffixOf = (key: string): string | undefined => {
  if (key === "watch_poll_seconds" || key === "watch_debounce_seconds" || key === "ai_search_timeout") return t("seconds");
  if (key === "cache_expire_days" || key === "forget_missing_after_days") return t("days");
  return key === "watch_later_max_mb" ? "MB" : undefined;
};

/** why the setting changes nothing now ("" = it does) */
function whyNot(key: string, s: Settings): string {
  switch (key) {
    case "metadata_order":
      return orderWhyNot(s, t);
    case "cv_overwrite":
      return overwriteWhyNot(s, t);
    case "auto_ai_fill":
      return s.auto_ai_fill ? aiProvidersWhyNot(s, t) : "";
    case "auto_ai_publishers":
      return s.auto_ai_publishers ? aiProvidersWhyNot(s, t) : "";
    case "auto_ai_run_check":
      return (s.auto_ai_run_check ?? true) ? webSearchWhyNot(s, t) : "";
    case "book_source":
      return booksWhyNot(s, t);
    case "cv_series_descriptions":
    case "track_new_volumes":
      return comicvineWhyNot(s, t);
    case "ai_ask_provider":
      return s.ai_providers.filter((p) => p.enabled).length > 1 ? "" : t("fewer than two AI providers are switched on");
    case "ai_search_timeout":
    case "tag_cleanup_batch":
      return s.ai_providers.length ? "" : t("no AI provider is set up");
    case "watch_poll_seconds":
      return s.watch_enabled && s.watch_force_polling ? "" : t("new files are not noticed by checking the folders");
    case "default_language":
      return s.detect_language_ocr ? "" : t("the detection by OCR is off (only “Detect again” in Tools uses it)");
    default:
      return "";
  }
}

/** what else on screen reads the setting: asked again after a save */
const AFTER: Record<string, string[]> = {
  track_new_volumes: ["home", "series-detail"],
  confirm_tag_delete: ["auth"],
  sort_ignore_articles: ["series", "comics"],
  watch_later_max_mb: ["watch-later", "watch-later-admin"],
  watch_later_style: ["watch-later", "watch-later-admin"],
  watch_later_prompt: ["watch-later", "watch-later-admin"],
};

/** a longer text with its own Save (the default prompt of the summaries) */
function TextArea({ e, value, onSave }: { e: ReturnType<typeof reg>; value: string; onSave: (v: string) => Promise<boolean> }) {
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <div id={e.id} className="list-setting">
      <div className="strong">{e.label}</div>
      <Hint text={e.hint} />
      <textarea rows={5} value={draft ?? value} maxLength={4000} onChange={(ev) => setDraft(ev.target.value)} placeholder={t("The built-in prompt")} aria-label={e.label} />
      {draft !== null && draft !== value && (
        <div className="row gap-s wrap">
          <button className="btn btn-small btn-primary" onClick={() => void onSave(draft).then((ok) => ok && setDraft(null))}>
            {t("Save")}
          </button>
          <button className="btn btn-small" onClick={() => setDraft(null)}>
            {t("Cancel")}
          </button>
        </div>
      )}
    </div>
  );
}

function Row({ e, s, save, changed }: { e: SettingEntry; s: Settings; save: SaveSettings; changed: boolean }) {
  const qc = useQueryClient();
  if (!e.key) {
    // the language of the install: chosen in the wizard, shown only
    if (!s.install_language) return null;
    return (
      <div id="install-language" className="toggle-row">
        <div>
          <div className="strong">{t(e.label)}</div>
          <Hint text={t(e.hint ?? "")} />
        </div>
        <span className="strong">{t(LANGUAGES.find(([code]) => code === s.install_language)?.[1] ?? s.install_language)}</span>
      </div>
    );
  }
  const key = e.key;
  const r = reg(key);
  const byDefault = s.defaults?.[key];
  const value = (s as unknown as Record<string, unknown>)[key] ?? byDefault;
  const inactive = whyNot(key, s);
  const store = async (v: unknown) => {
    const ok = await save({ [key]: v } as SettingsPatch);
    for (const k of AFTER[key] ?? []) void qc.invalidateQueries({ queryKey: [k] });
    return ok;
  };
  const options = optionsOf(key);
  let control: ReactNode;
  if (key === "web_search_job_shares") control = <WebSearchShares s={s} save={save} />;
  else if (key === "watch_later_prompt") control = <TextArea e={r} value={String(value ?? "")} onSave={store} />;
  else if (options) control = <SelectSetting {...r} value={String(value ?? "")} options={options} onChange={store} inactive={inactive} />;
  else if (typeof value === "boolean") control = <Toggle {...r} checked={value} onChange={store} inactive={inactive} />;
  else if (typeof value === "number") control = <NumberSetting {...r} value={value} suffix={suffixOf(key)} onSave={store} inactive={inactive} />;
  else
    control = (
      <label id={r.id} className={cx("toggle-row", inactive && "inactive")}>
        <div>
          <div className="strong">{r.label}</div>
          <Hint text={r.hint} />
          <InactiveReason why={inactive} />
        </div>
        <input key={String(value ?? "")} className="num-input wide" defaultValue={String(value ?? "")} onBlur={(ev) => ev.target.value !== String(value ?? "") && void store(ev.target.value)} />
      </label>
    );
  return (
    <>
      {control}
      {changed && (
        <div className="changed-line small">
          <span className="chip changed-badge">{t("changed")}</span>
          <button type="button" className="hint-more" aria-label={`${r.label}: ${t("Back to the default")}`} onClick={() => void store(byDefault)}>
            {t("Back to the default")}
          </button>
        </div>
      )}
    </>
  );
}

export default function TechnicalSection() {
  const { settings: s, save } = useSettings();
  if (!s) return <div className="page-loading" />;
  const changed = new Set(changedTechnical(s, presetKeysInUse(s)).map((e) => e.anchor));
  return (
    <div className="settings" id="technical">
      <p className="muted small">
        <Link to="/admin">← {t("Overview")}</Link>
      </p>
      <h2 className="technical-title">{t("Technical settings")}</h2>
      <p className="muted small">{t("Limits, intervals and fine tuning that almost nobody needs to change.")}</p>
      {TECHNICAL_GROUPS.map((g) => (
        <section key={g.id} className="panel" id={g.id}>
          <div className="panel-title">{t(g.label)}</div>
          {technicalOf(g.items, s).map((e) => (
            <Row key={e.anchor} e={e} s={s} save={save} changed={changed.has(e.anchor)} />
          ))}
        </section>
      ))}
    </div>
  );
}
