// checks src/serviceAlerts.ts (the admins' banner of external services with problems).
// Run: node scripts/test-service-alerts.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { alertLine, anyFailing, clock, countText, serviceName } from "../src/serviceAlerts.ts";

// an English translator that fills the parameters like i18n.t
const t = (text, params) => text.replace(/\{(\w+)\}/g, (m, k) => (params?.[k] != null ? String(params[k]) : m));
// a Polish-like one: entries with two plural forms "few|many"
const PL = { "{n} connection errors": "{n} błędy połączenia|{n} błędów połączenia" };
const tpl = (text, params) => t(PL[text] ?? text, params);

process.env.TZ = "Etc/GMT-1"; // a fixed UTC+1 zone (POSIX sign): local times differ from UTC
const at = (iso) => Date.parse(iso) / 1000;
const now = new Date("2030-03-14T08:00:00+01:00");

const failing = {
  id: "ai:example", group: "ai", label: "Example AI provider", kind: "tls", kinds: { tls: 5 }, count: 5,
  message: "Cannot reach https://ai.example/v1: [SSL: UNEXPECTED_EOF_WHILE_READING]",
  first_at: at("2030-03-14T00:01:00+01:00"), last_at: at("2030-03-14T04:01:00+01:00"), recovered_at: null,
  fallback: "Local model", state: "failing",
};

// names
assert.equal(serviceName(failing, t), "AI provider Example AI provider");
assert.equal(serviceName({ group: "isbn", label: "Google Books" }, t), "ISBN catalogue Google Books");
assert.equal(serviceName({ group: "comicvine", label: "ComicVine" }, t), "ComicVine");
assert.equal(serviceName({ group: "whisper", label: "Whisper" }, t), "Whisper (subtitles)");
assert.equal(serviceName({ group: "chatgpt", label: "ChatGPT" }, t), "ChatGPT sign-in");

// counts: one kind, mixed kinds, Polish plural forms
assert.equal(countText(failing, t), "5 TLS (secure connection) errors");
assert.equal(countText({ count: 1, kind: "connect", kinds: { connect: 1 } }, t), "1 connection error");
assert.equal(countText({ count: 5, kind: "timeout", kinds: { tls: 3, timeout: 2 } }, t), "5 errors (TLS 3, timeout 2)");
assert.equal(countText({ count: 2, kind: "connect", kinds: { connect: 2 } }, tpl), "2 błędy połączenia");
assert.equal(countText({ count: 5, kind: "connect", kinds: { connect: 5 } }, tpl), "5 błędów połączenia");
assert.equal(countText({ count: 3, kind: "auth", kinds: { auth: 3 } }, t), "key or sign-in rejected 3 times");

// local times: today without a date, another day with it
assert.equal(clock(failing.last_at, now, "en-GB"), "04:01");
assert.match(clock(at("2030-03-12T23:30:00+01:00"), now, "en-GB"), /^12\/03, 23:30$/);

// the whole line
assert.equal(alertLine(failing, t, now, "en-GB"),
  "AI provider Example AI provider: 5 TLS (secure connection) errors since 00:01, last 04:01 — switched to Local model");
const back = { ...failing, state: "recovered", recovered_at: at("2030-03-14T05:00:00+01:00"), fallback: null };
assert.equal(alertLine(back, t, now, "en-GB"),
  "AI provider Example AI provider: 5 TLS (secure connection) errors since 00:01, last 04:01 · works again since 05:00");
const once = { ...failing, count: 1, kinds: { tls: 1 }, fallback: null };
assert.equal(alertLine(once, t, now, "en-GB"), "AI provider Example AI provider: 1 TLS (secure connection) error at 04:01");

// 0.90: still failing and not called for an hour
const quiet = { ...failing, fallback: null, stale: true, last_at: at("2030-03-13T04:01:00+01:00") };
assert.match(alertLine(quiet, t, now, "en-GB"), / · no call since 13\/03, 04:01$/);
assert.equal(alertLine({ ...back, stale: true }, t, now, "en-GB"), alertLine(back, t, now, "en-GB"));

assert.equal(anyFailing([back]), false);
assert.equal(anyFailing([back, failing]), true);
assert.equal(anyFailing(undefined), false);

// Diagnostics: the name is the row's title, the detail leaves it out
assert.equal(alertLine(once, t, now, "en-GB", false), "1 TLS (secure connection) error at 04:01");
console.log("service alerts: ok");

// 0.90: the banner folded to one line on a phone (2+ services)
{
  const { foldedTitle } = await import("../src/serviceAlerts.ts");
  const PLF = {
    "{n} services have problems": "{n} usługi mają problemy|{n} usług ma problemy",
    "{n} services had problems and work again": "{n} usługi miały problemy, już działają|{n} usług miało problemy, już działają",
  };
  const tf = (text, params) => t(PLF[text] ?? text, params);
  const F = { state: "failing" }, R = { state: "recovered" };
  assert.equal(foldedTitle([F, F, R], t), "2 services have problems");
  assert.equal(foldedTitle([F, R], t), "1 service has problems");
  assert.equal(foldedTitle([R, R], t), "2 services had problems and work again");
  assert.equal(foldedTitle([F, F, F], tf), "3 usługi mają problemy");
  assert.equal(foldedTitle(Array(5).fill(F), tf), "5 usług ma problemy");
  assert.equal(foldedTitle([R, R], tf), "2 usługi miały problemy, już działają");
  console.log("service alerts: folded line ok");
}
