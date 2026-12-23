// OpenRouter's model list as a picker: search, context length, USD per 1M tokens in / out, image
// input, the free (":free") ones marked. Used by Admin -> Metadata and AI and the setup wizard.
import { useMemo, useState } from "react";
import type { OpenRouterModel } from "../api";
import { t } from "../i18n";
import { cx } from "../util";

const SHOWN = 80;

function price(v: number | null): string {
  if (v === null) return "?";
  if (v === 0) return "0";
  return v < 0.01 ? v.toFixed(4) : v.toFixed(2);
}

function context(n: number | null): string {
  if (!n) return "?";
  return n >= 1000 ? `${Math.round(n / 1000)}k` : String(n);
}

export function filterModels(models: OpenRouterModel[], query: string, freeOnly: boolean, imagesOnly: boolean): OpenRouterModel[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  return models.filter(
    (m) => (!freeOnly || m.free) && (!imagesOnly || m.image) && words.every((w) => `${m.id} ${m.name}`.toLowerCase().includes(w)),
  );
}

export default function OpenRouterModels({ models, value, onChange }: { models: OpenRouterModel[]; value: string; onChange: (id: string) => void }) {
  const [query, setQuery] = useState("");
  const [freeOnly, setFreeOnly] = useState(false);
  const [imagesOnly, setImagesOnly] = useState(false);
  const found = useMemo(() => filterModels(models, query, freeOnly, imagesOnly), [models, query, freeOnly, imagesOnly]);
  return (
    <div className="or-models">
      <div className="row gap-s wrap center-v">
        <input className="grow" type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t("Search models…")} aria-label={t("Search models…")} />
        <label className="row gap-s small">
          <input type="checkbox" checked={freeOnly} onChange={(e) => setFreeOnly(e.target.checked)} /> {t("Free only")}
        </label>
        <label className="row gap-s small">
          <input type="checkbox" checked={imagesOnly} onChange={(e) => setImagesOnly(e.target.checked)} /> {t("Reads covers")}
        </label>
      </div>
      <p className="muted small">
        {t("{n} models. Prices in USD per 1 million tokens (in / out). Free models have low rate limits (requests per minute and per day).", { n: found.length })}
      </p>
      <div className="or-model-list" role="listbox" aria-label={t("Model")}>
        {found.slice(0, SHOWN).map((m) => (
          <button key={m.id} type="button" role="option" aria-selected={m.id === value} className={cx("or-model", m.id === value && "active")} onClick={() => onChange(m.id)}>
            <span className="strong break">{m.id}</span>
            <span className="muted small">
              {t("context {n}", { n: context(m.context_length) })} · ${price(m.input_per_m)} / ${price(m.output_per_m)}
              {m.image && <> · {t("reads covers")}</>}
            </span>
            {m.free && <span className="fmt">{t("free")}</span>}
          </button>
        ))}
        {found.length > SHOWN && <p className="muted small">{t("Type to narrow the list: {n} more.", { n: found.length - SHOWN })}</p>}
      </div>
    </div>
  );
}
