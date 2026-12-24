// The controls of the Admin settings (moved out of pages/AdminPage.tsx in 0.74): the settings query with its save, a
// switch row and a number row (both greyed with the reason when they cannot work now), and `reg()`, which gives a
// control its id, label and hint from the settings registry (settingsRegistry.ts: the search and the badges read the
// same texts).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Info } from "lucide-react";
import { useEffect, useId, useState, type InputHTMLAttributes, type ReactNode } from "react";
import { useLocation } from "react-router";
import { api, ApiError, type AiKind, type AiProviderEntry, type Settings } from "../api";
import { t } from "../i18n";
import { splitHint } from "../hintText";
import { textToSave } from "../savedText";
import { currentChoice, shownChoices, type ChoiceKey } from "../settingsChoices";
import { anchorTarget, entry, SETTINGS } from "../settingsRegistry";
import { saveEdit, type Edit } from "../settingsSave";
import { cx } from "../util";
import { useToast } from "./Toast";

/** A provider card as sent back to the server: `api_key` only when the admin typed a new one. */
// clear_key: true makes the server forget the stored key ("Remove key"); without api_key it keeps it
export type AiProviderInput = Partial<Omit<AiProviderEntry, "kind">> & { kind: AiKind; api_key?: string; clear_key?: boolean };
export type SettingsPatch = Partial<Omit<Settings, "ai_providers">> & { comicvine_api_key?: string; google_books_api_key?: string; ai_providers?: AiProviderInput[] };
/** The values to store, or, for a change to one entry of a list or an object, how to make them from the current settings
 *  (settingsSave.ts). Resolves true when the server stored them, false when it refused (the error is shown as a toast). */
export type SaveSettings = (patch: Edit<Settings, SettingsPatch>) => Promise<boolean>;

export function useSettings() {
  const qc = useQueryClient();
  const toast = useToast();
  const query = useQuery({ queryKey: ["settings"], queryFn: () => api.get<Settings>("/admin/settings") });
  const save: SaveSettings = async (patch) => {
    try {
      const s = await saveEdit(patch, {
        shown: query.data,
        latest: () => qc.getQueryData<Settings>(["settings"]),
        load: () => api.get<Settings>("/admin/settings"),
        put: (body) => api.put<Settings>("/admin/settings", body),
        changedElsewhere: (err) => err instanceof ApiError && err.status === 409,
      });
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

/** A control's id ("set-<key>", what the settings search jumps to), label and hint, translated, from the registry entry
 *  of ``key``. */
export function reg(key: string): { id: string; label: string; hint?: string } {
  const e = entry(key);
  return { id: e.anchor, label: t(e.label), hint: e.hint ? t(e.hint) : undefined };
}

/** A setting's hint: its first sentence, the rest after "more" (hintText.ts). Anything but a text is shown as it is. */
export function Hint({ text }: { text?: ReactNode }) {
  const [open, setOpen] = useState(false);
  if (!text) return null;
  if (typeof text !== "string") return <div className="muted small">{text}</div>;
  const { first, rest } = splitHint(text);
  return (
    <div className="muted small setting-hint">
      {first}
      {rest && (
        <>
          {open && ` ${rest}`}{" "}
          {/* a button inside the row's label: it opens the text, the label does not switch the setting */}
          <button type="button" className="hint-more" aria-expanded={open} onClick={(e) => (e.preventDefault(), setOpen(!open))}>
            {open ? t("less") : t("more")}
          </button>
        </>
      )}
    </div>
  );
}

/** A folded part of a settings page: its name and, on the right, a word on its state. The content is built only while
 *  it is open; an address that points into it (its own id, a setting of the section ``id``, or one of ``holds``) opens
 *  it. */
export function Fold({ id, label, note, holds = [], defaultOpen = false, children }: { id: string; label: string; note?: ReactNode; holds?: string[]; defaultOpen?: boolean; children: ReactNode }) {
  const { hash, state } = useLocation();
  const [open, setOpen] = useState(defaultOpen);
  const inside = holds.join(" ");
  useEffect(() => {
    const at = anchorTarget(hash)?.id ?? decodeURIComponent(hash.slice(1));
    if (at && (at === id || inside.split(" ").includes(at) || SETTINGS.some((e) => e.section === id && e.anchor === at))) setOpen(true);
  }, [hash, state, id, inside]);
  return (
    <details id={id} className="panel fold" open={open} onToggle={(e) => e.target === e.currentTarget && setOpen(e.currentTarget.open)}>
      <summary>
        <span className="strong">{label}</span>
        {note && <span className="muted small">{note}</span>}
      </summary>
      {open && <div className="fold-body">{children}</div>}
    </details>
  );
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
        <Hint text={hint} />
        <InactiveReason why={inactive} />
      </div>
      <input type="checkbox" role="switch" className="switch" checked={checked} onChange={(e) => onChange(e.target.checked)} />
    </label>
  );
}

/** One choice of several, as a list. A stored value outside the list keeps an entry of its own until another is picked. */
export function SelectSetting({
  id,
  label,
  hint,
  value,
  options,
  onChange,
  inactive,
  children,
}: {
  id?: string;
  label: string;
  hint?: ReactNode;
  value: string | undefined;
  options: { id: string; label: string }[];
  onChange: (v: string) => unknown;
  inactive?: string;
  /** more under the hint (a warning, a link) */
  children?: ReactNode;
}) {
  const select = useId();
  const known = options.some((o) => o.id === value);
  return (
    <div id={id} className={cx("toggle-row select-row", inactive && "inactive")}>
      <div>
        <label className="strong" htmlFor={select}>
          {label}
        </label>
        <Hint text={hint} />
        {children}
        <InactiveReason why={inactive} />
      </div>
      <select id={select} value={known ? value : "?"} onChange={(e) => onChange(e.target.value)}>
        {!known && (
          <option value="?" disabled>
            {t("Other")}
          </option>
        )}
        {options.map((o) => (
          <option key={o.id} value={o.id}>
            {o.label}
          </option>
        ))}
      </select>
    </div>
  );
}

/** One choice over two stored settings (settingsChoices.ts). */
export function ChoiceSetting({ setting, s, save, ...rest }: { setting: ChoiceKey; s: Settings; save: SaveSettings; hint?: ReactNode; inactive?: string; children?: ReactNode }) {
  const choices = shownChoices(setting, s);
  return (
    <SelectSetting
      {...reg(setting)}
      {...rest}
      value={currentChoice(setting, s)?.id}
      options={choices.map((c) => ({ id: c.id, label: t(c.label) }))}
      onChange={(id) => save(choices.find((c) => c.id === id)!.values)}
    />
  );
}

/** The field of a number: saved when it loses focus (or on Enter), and only when it is another number. */
export function NumberInput({ value, onSave }: { value: number; onSave: (v: number) => unknown }) {
  const [v, setV] = useState(String(value));
  // 0.74: after every save the field shows the stored value again (the server clamps a number to its range, or
  // refuses it), also when that value is the one shown before the edit
  const [saved, setSaved] = useState(0);
  useEffect(() => setV(String(value)), [value, saved]);
  return (
    <input
      className="num-input"
      inputMode="numeric"
      value={v}
      onChange={(e) => setV(e.target.value)}
      onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
      onBlur={() => {
        // empty or not a number: revert instead of saving 0 / NaN
        const n = v.trim() === "" ? NaN : Number(v);
        if (!Number.isFinite(n)) return setV(String(value));
        const parsed = Math.trunc(n);
        setV(String(parsed));
        if (parsed !== value) Promise.resolve(onSave(parsed)).finally(() => setSaved((n) => n + 1));
      }}
    />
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
  return (
    <label id={id} className={cx("toggle-row", inactive && "inactive")}>
      <div>
        <div className="strong">{label}</div>
        <Hint text={hint} />
        <InactiveReason why={inactive} />
      </div>
      <div className="row gap-s center-v">
        <NumberInput value={value} onSave={onSave} />
        {suffix && <span className="muted small">{suffix}</span>}
      </div>
    </label>
  );
}

/** A one-line text, saved when the field loses focus, and only when somebody typed in it (savedText.ts). What the server
 *  refused stays in the field, to be corrected. */
export function SavedInput({ value, onSave, ...input }: { value: string; onSave: (v: string) => unknown } & Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange" | "onBlur">) {
  const [draft, setDraft] = useState<string | null>(null);
  const leave = async () => {
    const next = textToSave(draft, value);
    if (next !== null && (await onSave(next)) === false) return;
    setDraft((now) => (now === draft ? null : now)); // typed on while it was being saved: that stays
  };
  return <input {...input} value={draft ?? value} onChange={(e) => setDraft(e.target.value)} onBlur={() => void leave()} />;
}

/** A list as text, one entry per line, saved when the field loses focus and the list is another one. A list changed
 *  elsewhere is shown at once: what was typed over the older one would take that change back. */
export function ListText({ label, value, rows, onSave }: { label: string; value: string[]; rows: number; onSave: (v: string[]) => unknown }) {
  const text = value.join("\n");
  return (
    <textarea
      key={text}
      rows={rows}
      defaultValue={text}
      aria-label={label}
      onBlur={(e) => {
        const next = e.target.value.split("\n").map((x) => x.trim()).filter(Boolean);
        if (next.join("\n") !== text) void onSave(next);
      }}
    />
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
  return (
    <div id={id} className="list-setting">
      <div className="strong">{label}</div>
      <Hint text={hint} />
      <ListText label={label} value={value ?? []} rows={Math.min(8, Math.max(3, (value?.length ?? 0) + 1))} onSave={onSave} />
      {builtIn && builtIn.length > 0 && (
        <details className="small muted">
          <summary>{t("Built in ({n})", { n: builtIn.length })}</summary>
          <div className="break">{builtIn.join(", ")}</div>
        </details>
      )}
    </div>
  );
}
