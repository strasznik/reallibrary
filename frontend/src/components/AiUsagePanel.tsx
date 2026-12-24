import { useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw, Save, Search } from "lucide-react";
import { useState } from "react";
import { api } from "../api";
import { decimalNumber } from "../decimalField";
import { locale, t } from "../i18n";
import { dateTime } from "../util";
import { AI_KIND_LABELS } from "./AiProviderChooser";
import { useRun, useToast } from "./Toast";

type Period = "today" | "7d" | "30d" | "all";

interface UsageRow {
  provider_id: string;
  label: string;
  kind: string;
  model: string;
  currency: string;
  calls: number;
  failed: number;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  reasoning_tokens: number;
  cost: number | null;
  unpriced_calls: number;
  no_usage_calls: number;
  /** 0.43: web searches the provider ran for these calls */
  web_searches?: number;
}

interface UsageReport {
  period: Period;
  since: string | null;
  first_at: string | null;
  rows: UsageRow[];
  totals: { currency: string; calls: number; input_tokens: number; output_tokens: number; cost: number; web_searches?: number }[];
}

interface Price {
  currency?: string;
  input?: number | null;
  output?: number | null;
  cached_input?: number | null;
  /** 0.45: the price of one web search call */
  per_search?: number | null;
  source?: "manual" | "azure" | "free";
  meter_group?: string;
  region?: string;
  product?: string;
  search?: string;
  effective?: string;
  fetched_at?: string;
}

interface ProviderPrice {
  provider_id: string;
  label: string;
  kind: keyof typeof AI_KIND_LABELS;
  model: string;
  enabled: boolean;
  price: Price | null;
  in_force: Price | null;
  azure_search: string;
}

interface AzureOption {
  group: string;
  product: string;
  region: string;
  currency: string;
  input: number;
  output: number;
  cached_input?: number;
  effective: string;
}

const PERIODS: [Period, string][] = [
  ["today", "Today"],
  ["7d", "Last 7 days"],
  ["30d", "Last 30 days"],
  ["all", "All time"],
];

const num = (n: number) => n.toLocaleString(locale());
const money = (n: number | null | undefined, currency: string) =>
  n == null ? "—" : currency ? `${n.toLocaleString(locale(), { maximumFractionDigits: n < 1 ? 4 : 2 })} ${currency}` : n === 0 ? t("free") : String(n);

/** Admin → Metadata and AI: tokens and cost per provider and model, and the prices behind the cost. */
export default function AiUsagePanel() {
  const [period, setPeriod] = useState<Period>("30d");
  const { data } = useQuery({ queryKey: ["ai-usage", period], queryFn: () => api.get<UsageReport>(`/admin/ai/usage?period=${period}`) });
  return (
    <section className="panel" id="ai-usage">
      <div className="panel-title">{t("AI usage and cost")}</div>
      <p className="muted small">
        {t("Every AI call is counted with the tokens the provider reported. The cost uses the price set below at the time of the call; changing a price later does not change past costs. A call whose answer had no token counts is listed but not estimated.")}
      </p>
      <div className="row gap-s wrap center-v mb">
        {PERIODS.map(([p, label]) => (
          <button key={p} className={`btn btn-small${p === period ? " btn-primary" : ""}`} onClick={() => setPeriod(p)}>
            {t(label)}
          </button>
        ))}
      </div>
      {data && !data.rows.length && <p className="muted small">{t("No AI calls in this period.")}</p>}
      {data && data.rows.length > 0 && (
        <div className="table-wrap">
          <table className="table small">
            <thead>
              <tr>
                <th>{t("Provider")}</th>
                <th>{t("Model")}</th>
                <th className="num">{t("Calls")}</th>
                <th className="num">{t("Input tokens")}</th>
                <th className="num">{t("Output tokens")}</th>
                <th className="num">{t("Cost")}</th>
              </tr>
            </thead>
            <tbody>
              {data.rows.map((r) => (
                <tr key={`${r.provider_id}|${r.model}|${r.currency}`}>
                  <td>{r.label}</td>
                  <td className="break">{r.model || "—"}</td>
                  <td className="num">
                    {num(r.calls)}
                    {r.failed > 0 && <span className="muted"> ({t("{n} failed", { n: r.failed })})</span>}
                    {!!r.web_searches && <div className="muted small">{t("{n} web searches", { n: num(r.web_searches) })}</div>}
                  </td>
                  <td className="num" title={r.cached_tokens ? t("{n} of them cached", { n: num(r.cached_tokens) }) : undefined}>
                    {num(r.input_tokens)}
                  </td>
                  <td className="num" title={r.reasoning_tokens ? t("{n} of them reasoning", { n: num(r.reasoning_tokens) }) : undefined}>
                    {num(r.output_tokens)}
                  </td>
                  <td className="num">
                    {r.cost != null ? money(r.cost, r.currency) : r.unpriced_calls > 0 ? <span className="muted">{t("no price")}</span> : "—"}
                    {r.no_usage_calls > 0 && <div className="muted small">{t("{n} calls without token counts", { n: r.no_usage_calls })}</div>}
                  </td>
                </tr>
              ))}
            </tbody>
            <tfoot>
              {data.totals.map((tot) => (
                <tr key={tot.currency} className="strong">
                  <td colSpan={2}>{tot.currency ? t("Total ({c})", { c: tot.currency }) : t("Total (no cost)")}</td>
                  <td className="num">
                    {num(tot.calls)}
                    {!!tot.web_searches && <div className="muted small">{t("{n} web searches", { n: num(tot.web_searches) })}</div>}
                  </td>
                  <td className="num">{num(tot.input_tokens)}</td>
                  <td className="num">{num(tot.output_tokens)}</td>
                  <td className="num">{tot.currency ? money(tot.cost, tot.currency) : "—"}</td>
                </tr>
              ))}
            </tfoot>
          </table>
        </div>
      )}
      {data?.first_at && <p className="muted small">{t("Counted since {d}.", { d: dateTime(data.first_at) })}</p>}
      <AiPrices />
    </section>
  );
}

function AiPrices() {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const { data } = useQuery({
    queryKey: ["ai-prices"],
    queryFn: () => api.get<{ providers: ProviderPrice[]; currencies: string[] }>("/admin/ai/prices"),
  });
  const [refreshing, setRefreshing] = useState(false);
  if (!data) return null;
  const refresh = async () => {
    setRefreshing(true);
    await run(async () => {
      const r = await api.post<{ refreshed: string[]; failed: Record<string, string>; providers: ProviderPrice[] }>("/admin/ai/prices/refresh");
      qc.setQueryData(["ai-prices"], { ...data, providers: r.providers });
      const failed = Object.values(r.failed);
      toast(failed.length ? failed.join("; ") : t("Prices refreshed ({n})", { n: r.refreshed.length }), failed.length ? "error" : "success");
    });
    setRefreshing(false);
  };
  const hasAzure = data.providers.some((p) => p.price?.source === "azure");
  return (
    <>
      <div className="row gap-s wrap center-v mt">
        <div className="strong grow">{t("Prices per 1M tokens")}</div>
        {hasAzure && (
          <button className="btn btn-small" onClick={refresh} disabled={refreshing}>
            <RefreshCw size={14} /> {t("Refresh prices")}
          </button>
        )}
      </div>
      <p className="muted small">
        {t("Type the prices from your provider's price list, or read them from the public Azure price list for an Azure OpenAI deployment. A local model and the ChatGPT subscription count as free until you set a price.")}
      </p>
      {data.providers.map((p) => (
        <PriceRow key={p.provider_id} p={p} currencies={data.currencies} onSaved={(providers) => qc.setQueryData(["ai-prices"], { ...data, providers })} />
      ))}
    </>
  );
}

function describe(price: Price | null): string {
  if (!price || price.input == null) return t("no price");
  if (price.source === "free") return t("free");
  const c = price.currency ?? "";
  const parts = [`${t("input")} ${money(price.input, c)}`, `${t("output")} ${money(price.output ?? 0, c)}`];
  if (price.cached_input != null) parts.push(`${t("cached input")} ${money(price.cached_input, c)}`);
  if (price.per_search != null) parts.push(`${t("web search")} ${money(price.per_search, c)}`);
  return parts.join(" · ");
}

const PRICE_FIELDS = ["input", "output", "cached_input", "per_search"] as const;

function PriceRow({ p, currencies, onSaved }: { p: ProviderPrice; currencies: string[]; onSaved: (providers: ProviderPrice[]) => void }) {
  const run = useRun();
  const [mode, setMode] = useState<"" | "manual" | "azure">("");
  const cur = p.price ?? {};
  const [form, setForm] = useState({
    currency: cur.currency || "USD",
    input: cur.input?.toString() ?? "",
    output: cur.output?.toString() ?? "",
    cached_input: cur.cached_input?.toString() ?? "",
    per_search: cur.per_search?.toString() ?? "",
  });
  const [az, setAz] = useState({ search: cur.search || p.azure_search, region: cur.region || "westeurope", currency: cur.currency || "USD" });
  const [options, setOptions] = useState<AzureOption[] | null>(null);
  const [group, setGroup] = useState(cur.meter_group ?? "");
  const [busy, setBusy] = useState(false);
  const prices = Object.fromEntries(PRICE_FIELDS.map((k) => [k, decimalNumber(form[k])]));
  const wrong = PRICE_FIELDS.some((k) => prices[k] === undefined);
  const saveManual = () =>
    run(async () => {
      const r = await api.put<{ providers: ProviderPrice[] }>(`/admin/ai/prices/${encodeURIComponent(p.provider_id)}`, { currency: form.currency, ...prices });
      onSaved(r.providers);
      setMode("");
    }, t("Saved"));
  const find = async () => {
    setBusy(true);
    await run(async () => {
      const q = new URLSearchParams({ search: az.search, region: az.region, currency: az.currency });
      const r = await api.get<{ options: AzureOption[] }>(`/admin/ai/azure-prices?${q}`);
      setOptions(r.options);
      if (!r.options.some((o) => o.group === group)) setGroup(r.options[0]?.group ?? "");
    });
    setBusy(false);
  };
  const useAzure = () =>
    run(async () => {
      const r = await api.post<{ providers: ProviderPrice[] }>(`/admin/ai/prices/${encodeURIComponent(p.provider_id)}/azure`, { ...az, group });
      onSaved(r.providers);
      setMode("");
    }, t("Saved"));
  const source =
    cur.source === "azure"
      ? t("Azure price list: {g} ({r}), read {d}", { g: cur.meter_group ?? "", r: cur.region ?? "", d: dateTime(cur.fetched_at) })
      : cur.source === "manual"
        ? t("typed by hand, {d}", { d: dateTime(cur.fetched_at) })
        : "";
  return (
    <div className="ai-price">
      <div className="row gap-s wrap center-v">
        <span className="strong">{p.label}</span>
        <span className="muted small">
          {t(AI_KIND_LABELS[p.kind] ?? p.kind)}
          {p.model ? ` · ${p.model}` : ""}
        </span>
        <span className="grow small">{describe(p.in_force)}</span>
        <button className="btn btn-small" onClick={() => setMode(mode === "manual" ? "" : "manual")}>
          {t("Set price")}
        </button>
        {p.kind === "openai" && (
          <button className="btn btn-small" onClick={() => setMode(mode === "azure" ? "" : "azure")}>
            <Search size={14} /> {t("Azure price list")}
          </button>
        )}
      </div>
      {source && <div className="muted small">{source}</div>}
      {mode === "manual" && (
        <div className="row gap-s wrap center-v mt-s">
          <label className="field">
            <span>{t("Currency")}</span>
            <select value={form.currency} onChange={(e) => setForm({ ...form, currency: e.target.value })}>
              {[...new Set([form.currency, ...currencies])].map((c) => (
                <option key={c}>{c}</option>
              ))}
            </select>
          </label>
          {PRICE_FIELDS.map((k) => (
            <label className="field" key={k}>
              <span>
                {k === "input" ? t("Input / 1M") : k === "output" ? t("Output / 1M") : k === "cached_input" ? t("Cached input / 1M") : t("Per web search")}
              </span>
              <input className="num-input" inputMode="decimal" value={form[k]} aria-invalid={prices[k] === undefined} onChange={(e) => setForm({ ...form, [k]: e.target.value })} />
            </label>
          ))}
          <button className="btn btn-small btn-primary" disabled={wrong} onClick={saveManual}>
            <Save size={14} /> {t("Save")}
          </button>
          {wrong ? (
            <span className="warn-text small" role="status">{t("A price is a number, for example 2.50.")}</span>
          ) : (
            <span className="muted small">{t("Leave input and output empty to remove the price.")}</span>
          )}
        </div>
      )}
      {mode === "azure" && (
        <div className="mt-s">
          <div className="row gap-s wrap center-v">
            <label className="field">
              <span>{t("Model in the price list")}</span>
              <input value={az.search} onChange={(e) => setAz({ ...az, search: e.target.value })} placeholder="6-luna" />
            </label>
            <label className="field">
              <span>{t("Region")}</span>
              <input value={az.region} onChange={(e) => setAz({ ...az, region: e.target.value })} placeholder="westeurope" />
            </label>
            <label className="field">
              <span>{t("Currency")}</span>
              <select value={az.currency} onChange={(e) => setAz({ ...az, currency: e.target.value })}>
                {currencies.map((c) => (
                  <option key={c}>{c}</option>
                ))}
              </select>
            </label>
            <button className="btn btn-small" onClick={find} disabled={busy || !az.search.trim() || !az.region.trim()}>
              <Search size={14} /> {t("Find prices")}
            </button>
          </div>
          <p className="muted small">
            {t("The deployment name need not match the price list: look for the model (e.g. 6-luna for gpt-6-luna) and pick the entry of your deployment type: Gl = Global, DZ = Data Zone; Std = Standard, Flex = Flex; ShortCo / LongCo = short or long context.")}
          </p>
          {options && !options.length && <p className="small">{t("Nothing found: try another name or region.")}</p>}
          {options && options.length > 0 && (
            <div className="row gap-s wrap center-v">
              <select className="grow" value={group} onChange={(e) => setGroup(e.target.value)} aria-label={t("Price entry")}>
                {options.map((o) => (
                  <option key={o.group} value={o.group}>
                    {o.group} — {t("input")} {o.input} · {t("output")} {o.output}
                    {o.cached_input != null ? ` · ${t("cached input")} ${o.cached_input}` : ""} {o.currency} ({o.product})
                  </option>
                ))}
              </select>
              <button className="btn btn-small btn-primary" onClick={useAzure} disabled={!group}>
                <Save size={14} /> {t("Use this price")}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
