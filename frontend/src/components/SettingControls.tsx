// The controls of the Admin settings (moved out of pages/AdminPage.tsx in 0.74): the settings query with its save, a
// switch row and a number row (both greyed with the reason when they cannot work now), and `reg()`, which gives a
// control its id, label and hint from the settings registry (settingsRegistry.ts: the search and the badges read the
// same texts).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Info } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { api, ApiError, type AiKind, type AiProviderEntry, type Settings } from "../api";
import { t } from "../i18n";
import { entry } from "../settingsRegistry";
import { cx } from "../util";
import { useToast } from "./Toast";

/** A provider card as sent back to the server: `api_key` only when the admin typed a new one. */
// clear_key: true makes the server forget the stored key ("Remove key"); without api_key it keeps it
export type AiProviderInput = Partial<Omit<AiProviderEntry, "kind">> & { kind: AiKind; api_key?: string; clear_key?: boolean };
export type SettingsPatch = Partial<Omit<Settings, "ai_providers">> & { comicvine_api_key?: string; google_books_api_key?: string; ai_providers?: AiProviderInput[] };
/** resolves true when the server stored the patch, false when it refused it (the error is shown as a toast) */
export type SaveSettings = (patch: SettingsPatch) => Promise<boolean>;

export function useSettings() {
  const qc = useQueryClient();
  const toast = useToast();
  const query = useQuery({ queryKey: ["settings"], queryFn: () => api.get<Settings>("/admin/settings") });
  const save: SaveSettings = async (patch) => {
    try {
      const s = await api.put<Settings>("/admin/settings", patch);
      qc.setQueryData(["settings"], s);
      if ("max_upload_gb" in patch) qc.invalidateQueries({ queryKey: ["auth"] }); // the browser checks uploads against it
      if ("series_descriptions_daily" in patch) qc.invalidateQueries({ queryKey: ["series-descriptions"] });
      qc.invalidateQueries({ queryKey: ["search-links"] });
      toast(t("Saved"), "success");
      return true;
    } catch (err) {
      toast(err instanceof ApiError ? err.message : t("Save failed"), "error");
      // 0.74: the page shows what is stored again, not what was typed
      qc.invalidateQueries({ queryKey: ["settings"] });
      return false;
    }
  };
  return { settings: query.data, save };
}

/** 0.74: a control's id ("set-<key>", what the settings search jumps to), label and hint, translated, from the
 *  registry entry of ``key`` in ``section``. */
export function reg(key: string, section: string): { id: string; label: string; hint?: string } {
  const e = entry(key, section);
  return { id: e.anchor, label: t(e.label), hint: e.hint ? t(e.hint) : undefined };
}

/** 0.46: a setting that cannot work with the others as they are: greyed, with the reason under it. It stays
 * editable (the user may prepare it before switching on what it needs). */
export function InactiveReason({ why }: { why?: string }) {
  if (!why) return null;
  return (
    <div className="inactive-reason small">
      <Info size={13} aria-hidden /> {t("Not in effect now: {why}", { why })}
    </div>
  );
}

export function Toggle({
  id,
  label,
  hint,
  checked,
  onChange,
  inactive,
  className,
}: {
  id?: string;
  label: string;
  hint?: ReactNode;
  checked: boolean;
  onChange: (v: boolean) => void;
  /** why the switch cannot work now ("" or undefined = it can) */
  inactive?: string;
  className?: string;
}) {
  return (
    <label id={id} className={cx("toggle-row", inactive && "inactive", className)}>
      <div>
        <div className="strong">{label}</div>
        {hint && <div className="muted small">{hint}</div>}
        <InactiveReason why={inactive} />
      </div>
      <input type="checkbox" role="switch" className="switch" checked={checked} onChange={(e) => onChange(e.target.checked)} />
    </label>
  );
}

export function NumberSetting({
  id,
  label,
  hint,
  value,
  onSave,
  suffix,
  inactive,
}: {
  id?: string;
  label: string;
  hint?: ReactNode;
  value: number;
  onSave: (v: number) => unknown;
  suffix?: string;
  /** 0.46: why the value cannot matter now ("" or undefined = it does) */
  inactive?: string;
}) {
  const [v, setV] = useState(String(value));
  // 0.74: after every save the field shows the stored value again (the server clamps a number to its range, or
  // refuses it), also when that value is the one shown before the edit
  const [saved, setSaved] = useState(0);
  useEffect(() => setV(String(value)), [value, saved]);
  return (
    <label id={id} className={cx("toggle-row", inactive && "inactive")}>
      <div>
        <div className="strong">{label}</div>
        {hint && <div className="muted small">{hint}</div>}
        <InactiveReason why={inactive} />
      </div>
      <div className="row gap-s center-v">
        <input
          className="num-input"
          inputMode="numeric"
          value={v}
          onChange={(e) => setV(e.target.value)}
          onBlur={() => {
            // empty or not a number: revert instead of saving 0 / NaN
            const n = v.trim() === "" ? NaN : Number(v);
            if (!Number.isFinite(n)) return setV(String(value));
            const parsed = Math.trunc(n);
            setV(String(parsed));
            if (parsed !== value) Promise.resolve(onSave(parsed)).finally(() => setSaved((n) => n + 1));
          }}
        />
        {suffix && <span className="muted small">{suffix}</span>}
      </div>
    </label>
  );
}

/** A list setting edited as text, one entry per line (saved when the field loses focus): the overlays of the shipped
 *  name-recognition lists. ``builtIn``: the shipped entries the list adds to, shown folded and read only. */
export function ListSetting({
  id,
  label,
  hint,
  value,
  builtIn,
  onSave,
}: {
  id?: string;
  label: string;
  hint?: ReactNode;
  value: string[];
  builtIn?: string[];
  onSave: (v: string[]) => unknown;
}) {
  const text = (value ?? []).join("\n");
  return (
    <div id={id} className="list-setting">
      <div className="strong">{label}</div>
      {hint && <div className="muted small">{hint}</div>}
      <textarea
        key={text}
        rows={Math.min(8, Math.max(3, (value?.length ?? 0) + 1))}
        defaultValue={text}
        aria-label={label}
        onBlur={(e) => {
          const next = e.target.value.split("\n").map((x) => x.trim()).filter(Boolean);
          if (next.join("\n") !== text) void onSave(next);
        }}
      />
      {builtIn && builtIn.length > 0 && (
        <details className="small muted">
          <summary>{t("Built in ({n})", { n: builtIn.length })}</summary>
          <div className="break">{builtIn.join(", ")}</div>
        </details>
      )}
    </div>
  );
}
