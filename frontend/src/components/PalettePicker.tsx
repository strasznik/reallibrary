// the colour palette tiles (theme.ts PALETTES): a radio group, each tile a small preview of the
// palette split light | dark. Picking a tile is applied to the whole page at once by the caller (live preview).
import { useRef, type KeyboardEvent } from "react";
import { t } from "../i18n";
import { PALETTES, setThemeChoice, useTheme, type Palette, type PaletteSwatch, type ThemeChoice } from "../theme";
import { cx } from "../util";

function Mini({ s }: { s: PaletteSwatch }) {
  return (
    <span className="palette-mini" style={{ background: s.bg }} aria-hidden>
      <span className="palette-mini-card" style={{ background: s.card }}>
        <span className="palette-mini-line" style={{ background: s.fg }} />
        <span className="palette-mini-line short" style={{ background: s.muted }} />
        <span className="palette-mini-btn" style={{ background: s.accent }} />
      </span>
    </span>
  );
}

export function PaletteTiles({ value, onChange, label }: { value: Palette; onChange: (p: Palette) => void; label: string }) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const onKey = (e: KeyboardEvent, i: number) => {
    const step = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0;
    if (!step) return;
    e.preventDefault();
    const next = (i + step + PALETTES.length) % PALETTES.length;
    onChange(PALETTES[next].id);
    refs.current[next]?.focus();
  };
  return (
    <div className="palette-tiles" role="radiogroup" aria-label={label}>
      {PALETTES.map((p, i) => (
        <button
          key={p.id}
          ref={(el) => {
            refs.current[i] = el;
          }}
          type="button"
          role="radio"
          aria-checked={value === p.id}
          tabIndex={value === p.id ? 0 : -1}
          className={cx("palette-tile", value === p.id && "active")}
          onClick={() => onChange(p.id)}
          onKeyDown={(e) => onKey(e, i)}
        >
          <span className="palette-preview">
            <Mini s={p.light} />
            <Mini s={p.dark} />
          </span>
          <span className="strong">{t(p.name)}</span>
          <span className="muted small">{t(p.hint)}</span>
        </button>
      ))}
    </div>
  );
}

/** The light / dark / system switch, applied at once (theme.ts). */
export function ThemeSwitch() {
  const [theme] = useTheme();
  const options: [ThemeChoice, string][] = [["system", "System"], ["light", "Light"], ["dark", "Dark"]];
  return (
    <div className="segmented small" role="radiogroup" aria-label={t("Light or dark")}>
      {options.map(([id, name]) => (
        <button key={id} type="button" role="radio" aria-checked={theme === id} className={cx(theme === id && "active")} onClick={() => setThemeChoice(id)}>
          {t(name)}
        </button>
      ))}
    </div>
  );
}
