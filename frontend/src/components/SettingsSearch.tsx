// "Search in settings": one component for the field in the Admin panel's header (every Admin tab) and for the search
// dialog opened with Ctrl+K / Cmd+K / "/" from any page (SettingsPalette). The matching and ranking live in
// settingsRegistry.ts; a chosen hit opens its Admin page and scrolls to the setting (AdminPage).
import { Search } from "lucide-react";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { useNavigate } from "react-router";
import { ADMIN_GROUPS } from "../adminMenu";
import { t } from "../i18n";
import { searchSettings, type SearchHit } from "../settingsRegistry";
import { moveActive, shortcutLabel } from "../settingsPalette";
import { cx } from "../util";

/** "Files and disks › Disks and cleaning up": the page and the section, once when they have one name */
export function hitPlace(h: SearchHit): string {
  const page = ADMIN_GROUPS.flatMap((g) => g.items).find((i) => i.path === h.section.path);
  return [...new Set([page && t(page.label), t(h.section.label)])].filter(Boolean).join(" › ");
}

export default function SettingsSearch({ variant = "header", onDone }: { variant?: "header" | "palette"; onDone?: () => void }) {
  const [q, setQ] = useState("");
  const [active, setActive] = useState(0);
  const [focused, setFocused] = useState(false);
  const navigate = useNavigate();
  const listId = useId();
  const listRef = useRef<HTMLUListElement>(null);
  const hits = searchSettings(q, t);
  const typed = q.trim().length >= 2;
  const palette = variant === "palette";
  const showList = typed && (palette || focused);

  useEffect(() => setActive(0), [q]);
  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>(`[data-n="${active}"]`)?.scrollIntoView({ block: "nearest" });
  }, [active]);

  const pick = (h: SearchHit) => {
    setQ("");
    onDone?.();
    navigate(h.href, { state: { at: Date.now() } }); // a second pick of the same hit scrolls again
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!showList) return;
      e.preventDefault();
      setActive((a) => moveActive(a, e.key === "ArrowDown" ? 1 : -1, hits.length));
    } else if (e.key === "Enter") {
      const h = showList ? hits[active] : undefined;
      if (!h) return;
      e.preventDefault();
      pick(h);
    } else if (e.key === "Escape" && !palette) {
      // in the dialog Escape closes the dialog itself (Modal)
      if (q) setQ("");
      else e.currentTarget.blur();
    }
  };

  const keys = typeof navigator === "undefined" ? "Ctrl+K" : shortcutLabel(navigator.platform || navigator.userAgent);
  return (
    <div className={cx("settings-search", palette ? "in-palette" : "in-header")} role="search">
      <Search size={16} aria-hidden className="settings-search-icon" />
      <input
        type="search"
        className="settings-search-field"
        value={q}
        onChange={(e) => setQ(e.target.value)}
        placeholder={t("Search in settings")}
        aria-label={t("Search in settings")}
        role="combobox"
        aria-expanded={showList}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={showList && hits[active] ? `${listId}-${active}` : undefined}
        aria-keyshortcuts={palette ? undefined : "Control+K Meta+K /"}
        title={palette ? undefined : t("Shortcut: {keys} or /", { keys })}
        enterKeyHint="go"
        autoComplete="off"
        spellCheck={false}
        onFocus={() => setFocused(true)}
        onBlur={() => setFocused(false)}
        onKeyDown={onKeyDown}
      />
      {!palette && !q && <kbd className="settings-search-kbd" aria-hidden>{keys}</kbd>}
      {showList && (
        <ul className="settings-hits" id={listId} role="listbox" aria-label={t("Settings found")} ref={listRef}>
          {!hits.length && <li className="muted small settings-hit-none">{t("No setting matches.")}</li>}
          {hits.map((h, n) => (
            <li key={h.entry.anchor} id={`${listId}-${n}`} role="option" aria-selected={n === active}>
              <button
                type="button"
                tabIndex={-1}
                data-n={n}
                className={cx("settings-hit", n === active && "active")}
                onMouseDown={(e) => e.preventDefault()} // keep the focus in the field, so the list stays open
                onMouseMove={() => n !== active && setActive(n)}
                onClick={() => pick(h)}
              >
                <span className="strong">{t(h.entry.label)}</span>
                <span className="muted small">{hitPlace(h)}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {palette && !typed && <p className="muted small settings-search-help">{t("Type a setting's name or what it is about, e.g. cache or password.")}</p>}
    </div>
  );
}
