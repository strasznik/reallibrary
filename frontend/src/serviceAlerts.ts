// problems of the external services (backend services/service_alerts.py) for the admins' banner
// (components/ServiceAlerts.tsx) and Diagnostics. Pure helpers, checked by scripts/test-service-alerts.mjs; the
// translator is passed in (``t`` of i18n.ts) so the strings stay visible to the i18n check.

export type ServiceAlertKind = "connect" | "tls" | "timeout" | "auth" | "rate_limit" | "server" | "other";

export interface ServiceAlert {
  id: string; // ai:<provider id> | comicvine | chatgpt | isbn:<source> | whisper
  group: string;
  label: string;
  kind: ServiceAlertKind;
  kinds: Partial<Record<ServiceAlertKind, number>>;
  count: number;
  message: string;
  first_at: number; // epoch seconds (UTC)
  last_at: number;
  recovered_at: number | null;
  fallback: string | null;
  state: "failing" | "recovered";
  banner?: boolean; // 0.90: worth the banner (3 failures in a row, or failing for 10 minutes); else Diagnostics only
  stale?: boolean; // 0.90: still failing, and the service was not called for an hour ("no call since")
}

type Tr = (text: string, params?: Record<string, string | number | null | undefined>) => string;

/** Polish has two plural forms past 1 ("few|many"), see plural.ts. */
function form(text: string, n: number): string {
  const forms = text.split("|");
  if (forms.length < 2) return forms[0];
  const few = n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 12 || n % 100 > 14);
  return few ? forms[0] : forms[1];
}

/** The service's name as the banner shows it ("AI provider Azure", "ISBN catalogue Google Books", ...). */
export function serviceName(a: Pick<ServiceAlert, "group" | "label">, t: Tr): string {
  switch (a.group) {
    case "ai":
      return t("AI provider {name}", { name: a.label });
    case "isbn":
      return t("ISBN catalogue {name}", { name: a.label });
    case "chatgpt":
      return t("ChatGPT sign-in");
    case "whisper":
      return t("Whisper (subtitles)");
    default:
      return a.label;
  }
}

/** "5 connection errors", or for mixed kinds "5 errors (TLS 3, timeout 2)". */
export function countText(a: Pick<ServiceAlert, "count" | "kind" | "kinds">, t: Tr): string {
  const n = a.count;
  const kinds = Object.entries(a.kinds ?? {}).filter(([, v]) => (v ?? 0) > 0) as [ServiceAlertKind, number][];
  const plural = (one: string, other: string) => (n === 1 ? t(one, { n }) : form(t(other, { n }), n));
  if (kinds.length > 1) {
    kinds.sort((x, y) => y[1] - x[1]);
    return `${plural("1 error", "{n} errors")} (${kinds.map(([k, v]) => `${kindName(k, t)} ${v}`).join(", ")})`;
  }
  switch (kinds[0]?.[0] ?? a.kind) {
    case "connect":
      return plural("1 connection error", "{n} connection errors");
    case "tls":
      return plural("1 TLS (secure connection) error", "{n} TLS (secure connection) errors");
    case "timeout":
      return plural("1 timeout", "{n} timeouts");
    case "auth":
      return plural("key or sign-in rejected once", "key or sign-in rejected {n} times");
    case "rate_limit":
      return plural("rate limited or paused once", "rate limited or paused {n} times");
    case "server":
      return plural("1 server error (5xx)", "{n} server errors (5xx)");
    default:
      return plural("1 error", "{n} errors");
  }
}

/** The short name of a kind, for a mixed list. */
export function kindName(kind: ServiceAlertKind, t: Tr): string {
  switch (kind) {
    case "connect":
      return t("connection");
    case "tls":
      return "TLS";
    case "timeout":
      return t("timeout");
    case "auth":
      return t("key rejected");
    case "rate_limit":
      return t("rate limit");
    case "server":
      return t("server error");
    default:
      return t("other");
  }
}

/** A time in the viewer's local time: "04:01" today, "18.11, 04:01" (the locale's form) on another day. */
export function clock(epoch: number, now: Date, loc: string): string {
  const d = new Date(epoch * 1000);
  const time = d.toLocaleTimeString(loc, { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === now.toDateString()) return time;
  return `${d.toLocaleDateString(loc, { day: "numeric", month: "numeric" })}, ${time}`;
}

/** The banner's line for one service: "AI provider Azure: 5 connection errors since 00:12, last 04:01 — switched to
 *  Local model · works again since 04:30"; ``named`` false leaves the name out (Diagnostics has it as the title). */
export function alertLine(a: ServiceAlert, t: Tr, now: Date, loc: string, named = true): string {
  let out = `${named ? serviceName(a, t) + ": " : ""}${countText(a, t)} `;
  out += a.count > 1
    ? t("since {first}, last {last}", { first: clock(a.first_at, now, loc), last: clock(a.last_at, now, loc) })
    : t("at {time}", { time: clock(a.last_at, now, loc) });
  if (a.fallback) out += " — " + t("switched to {name}", { name: a.fallback });
  if (a.state === "recovered" && a.recovered_at) out += " · " + t("works again since {time}", { time: clock(a.recovered_at, now, loc) });
  // 0.90: a failing service nobody called again stays listed: say how old the news is
  else if (a.state === "failing" && a.stale) out += " · " + t("no call since {time}", { time: clock(a.last_at, now, loc) });
  return out;
}

/** 0.90: the banner folded to one line on a phone when 2+ services are listed: "3 services have problems"
 *  (the ones still failing), or "2 services had problems and work again" when none fails any more. */
export function foldedTitle(alerts: Pick<ServiceAlert, "state">[], t: Tr): string {
  const failing = alerts.filter((a) => a.state === "failing").length;
  if (failing === 1) return t("1 service has problems");
  if (failing > 1) return form(t("{n} services have problems", { n: failing }), failing);
  return form(t("{n} services had problems and work again", { n: alerts.length }), alerts.length);
}

/** True when at least one service still fails (the banner is a warning, else a note). */
export function anyFailing(alerts: ServiceAlert[] | undefined): boolean {
  return (alerts ?? []).some((a) => a.state === "failing");
}
