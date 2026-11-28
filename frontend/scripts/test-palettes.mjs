// the colour palettes (src/styles.css [data-palette], src/theme.ts) checked for WCAG AA contrast.
// Run: node scripts/test-palettes.mjs
// For every palette x light/dark: body text, muted text, links / the accent and the danger colour on the page and on
// cards >= 4.5:1, button text on the accent >= 4.5:1, ok/warn (icons, badges) and the focus ring (accent) >= 3:1.
// Every palette x mode must pass (Paper's accent tokens were tweaked slightly for AA).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const css = readFileSync(new URL("../src/styles.css", import.meta.url), "utf8");
const theme = readFileSync(new URL("../src/theme.ts", import.meta.url), "utf8");

function block(selector) {
  const i = css.indexOf(selector + " {");
  assert.ok(i >= 0, `styles.css: no block ${selector}`);
  const body = css.slice(css.indexOf("{", i) + 1, css.indexOf("}", i));
  return Object.fromEntries([...body.matchAll(/--([\w-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]));
}

const paperLight = block(':root,\n:root[data-theme="light"]');
const paperDark = { ...paperLight, ...block(':root[data-theme="dark"]') };
const palettes = [...theme.matchAll(/id: "(\w+)"/g)].map((m) => m[1]);
assert.deepEqual(palettes, ["paper", "graphite", "sage", "dusk"]);

function tokens(name, mode) {
  if (name === "paper") return mode === "light" ? paperLight : paperDark;
  const sel = mode === "light" ? `:root[data-palette="${name}"]:not([data-theme="dark"])` : `:root[data-palette="${name}"][data-theme="dark"]`;
  return { ...(mode === "light" ? paperLight : paperDark), ...block(sel) };
}

function rgb(hex) {
  const m = /^#([0-9a-f]{6})$/i.exec(hex);
  assert.ok(m, `not a #rrggbb colour: ${hex}`);
  return [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16) / 255);
}
const lum = (hex) => {
  const [r, g, b] = rgb(hex).map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
export const ratio = (a, b) => {
  const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
};

const CHECKS = [
  ["fg", "bg", 4.5], ["fg", "bg-elev", 4.5], ["fg-muted", "bg", 4.5], ["fg-muted", "bg-elev", 4.5],
  ["accent", "bg", 4.5], ["accent", "bg-elev", 4.5], ["accent-fg", "accent", 4.5], ["danger", "bg", 4.5],
  ["ok", "bg", 3], ["warn", "bg", 3], ["fg", "bg-sunken", 4.5], ["fg", "accent-soft", 4.5],
];

const failures = [];
for (const name of palettes) {
  for (const mode of ["light", "dark"]) {
    const t = tokens(name, mode);
    for (const [fg, bg, min] of CHECKS) {
      const r = ratio(t[fg], t[bg]);
      const label = `${mode} ${fg}/${bg}`;
      if (r < min) failures.push(`${name} ${label}: ${r.toFixed(2)} < ${min}`);
    }
    // meta theme-color = the page background of that palette and mode
    assert.ok(theme.includes(`"${t.bg}"`), `theme.ts: no theme-color ${t.bg} for ${name} ${mode}`);
  }
}
assert.deepEqual(failures, [], failures.join("\n"));
console.log(`All ${palettes.length} palettes x light/dark pass the contrast checks.`);
