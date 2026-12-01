// 0.46: Admin -> Settings, "What these settings do now": a few short lines recomputed from the settings the
// page already has, and the list of automatic work with what starts each job. Pure functions (no React, no
// i18n import: `t` is passed in), so scripts/test-settings-summary.mjs runs them under Node.
import type { AiProviderEntry, Settings } from "./api";

export type Translate = (text: string, params?: Record<string, string | number | null | undefined>) => string;

/** kinds that can search the web (settings_store.WEB_SEARCH_KINDS); a local model never does */
export const WEB_SEARCH_KINDS = ["openai", "chatgpt", "anthropic", "openrouter"];

/** the provider's web search choice (as AiProviders.webSearchMode / web_search.provider_mode) */
function mode(p: AiProviderEntry): "native" | "external" | "off" {
  const native = WEB_SEARCH_KINDS.includes(p.kind);
  if (p.web_search_mode === "external" || p.web_search_mode === "off" || (p.web_search_mode === "native" && native)) return p.web_search_mode;
  return native && p.web_search ? "native" : "off";
}

export interface SummaryLine {
  text: string;
  /** a setting that has no effect, or a state the user should know about */
  warn?: boolean;
}

/** the facts the summary is computed from (one place, so every line reads them the same way) */
export function facts(s: Settings) {
  const enabled: AiProviderEntry[] = s.ai_providers.filter((p) => p.enabled);
  const aiOn = !!s.auto_ai_fill && enabled.length > 0;
  /** 0.46: "AI looks up Dump publishers" can run */
  const publishersOn = !!s.auto_ai_publishers && enabled.length > 0;
  const hasKey = !!s.comicvine_api_key_set;
  const cvAuto = !!s.comicvine_auto && hasKey;
  const order = s.metadata_order ?? "ai_first";
  // a provider can search natively, or through the instance's web search service when it chose it
  const x = s.web_search_external;
  const serviceReady = !!x && ((x.kind === "searxng" && !!x.url) || (x.kind === "brave" && x.api_key_set));
  const capable = enabled.filter((p) => WEB_SEARCH_KINDS.includes(p.kind) || (mode(p) === "external" && serviceReady));
  const searching = capable.filter((p) => (mode(p) === "native" && p.web_search && p.web_search_ok) || (mode(p) === "external" && serviceReady));
  /** providers set to "the web search service" while none is set up */
  const awaitingService = serviceReady ? [] : enabled.filter((p) => mode(p) === "external");
  const daily = s.web_search_daily ?? 1000;
  const hourly = s.comicvine_hourly_total ?? 150;
  const windowTotal = s.comicvine_window_total ?? 25;
  return {
    enabled,
    aiOn,
    publishersOn,
    hasKey,
    cvAuto,
    capable,
    searching,
    awaitingService,
    daily,
    webOn: searching.length > 0 && daily > 0,
    order,
    /** 0.46: new comics are matched on ComicVine first ("ComicVine first" + ComicVine used automatically) */
    cvFirst: cvAuto && order === "comicvine_first",
    book: s.book_source ?? "filename_ai",
    hourly,
    windowTotal: Math.min(windowTotal, hourly),
  };
}

/** why ComicVine is not asked automatically ("" = it is) */
function cvWhyNot(s: Settings, t: Translate): string {
  if (!s.comicvine_auto) return t("“Use ComicVine automatically” is off");
  if (!s.comicvine_api_key_set) return t("there is no ComicVine key");
  return "";
}

/** why the AI does not fill new comics ("" = it does) */
function aiWhyNot(s: Settings, t: Translate): string {
  if (!s.auto_ai_fill) return t("“AI fills new comics, manga and books” is off");
  return providersWhyNot(s, t);
}

/** why no AI provider can answer ("" = one can) */
function providersWhyNot(s: Settings, t: Translate): string {
  if (!s.ai_providers.length) return t("no AI provider is set up");
  if (!s.ai_providers.some((p) => p.enabled)) return t("every AI provider is switched off");
  return "";
}

/** 0.46: why a switched-on automatic AI switch does nothing ("" = it works, or it is off) */
export function aiProvidersWhyNot(s: Settings, t: Translate): string {
  return providersWhyNot(s, t);
}

export const KIND_VOTE_MODES = ["always", "unsure", "click", "off"] as const;

/** 1.4: the modes of "AI checks what a Dump file is" (Admin -> Settings and the setup wizard's AI step) */
export function kindVoteLabel(v: (typeof KIND_VOTE_MODES)[number], t: Translate): string {
  if (v === "always") return t("Always");
  if (v === "unsure") return t("When unsure");
  if (v === "click") return t("Only on a click");
  return t("Off");
}

/** 1.4: why "AI checks what a Dump file is" asks nobody, or only on a click ("" = it works as chosen) */
export function kindVoteWhyNot(s: Settings, t: Translate): string {
  const mode = s.ai_kind_vote ?? "unsure";
  if (mode === "off") return "";
  const none = providersWhyNot(s, t);
  if (none) return none;
  if ((mode === "always" || mode === "unsure") && !s.auto_ai_fill) {
    return t("“AI fills new comics, manga and books” is off: only the button on a Dump card asks");
  }
  return "";
}

/** 0.46: why "ComicVine may overwrite metadata from the files" does nothing ("" = it applies) */
export function overwriteWhyNot(s: Settings, t: Translate): string {
  if ((s.metadata_order ?? "ai_first") !== "comicvine_first") return t("it applies only with “ComicVine first”");
  return cvWhyNot(s, t);
}

/** 0.46: why a switch that needs automatic ComicVine does nothing ("" = it works) */
export function comicvineWhyNot(s: Settings, t: Translate): string {
  return cvWhyNot(s, t);
}

/** 0.46: why "ComicVine first" cannot ask ComicVine ("" = it can, or "AI first" is chosen) */
export function orderWhyNot(s: Settings, t: Translate): string {
  if ((s.metadata_order ?? "ai_first") !== "comicvine_first") return "";
  const why = cvWhyNot(s, t);
  return why ? t("{why}, so the AI fills new comics and manga alone", { why }) : "";
}

/** 0.46: why the web-search budget does not matter now ("" = some provider searches the web) */
export function webSearchWhyNot(s: Settings, t: Translate): string {
  const f = facts(s);
  if (!f.searching.length && f.awaitingService.length) return t("the web search service is not set up");
  if (!f.capable.length) return t("no switched-on AI provider can search the web");
  if (!f.searching.length) return t("no switched-on AI provider has web search on with a passed “Test web search”");
  return "";
}

/** 0.46: why books "File name + AI" waits ("" = an AI fills them, or "File name only" is chosen) */
export function booksWhyNot(s: Settings, t: Translate): string {
  if ((s.book_source ?? "filename_ai") !== "filename_ai" || facts(s).aiOn) return "";
  return t("{why}: books wait for the AI", { why: aiWhyNot(s, t) });
}

const SHARE_LABELS: Record<string, string> = {
  ai_fill: "filling in new comics, manga and books",
  fill_after_ban: "the web check of the comics filled while ComicVine was unavailable",
  dump_publishers: "Dump publishers",
  coverage_recalc_ai: "recalculating coverage",
  dump_run_check: "the run check of Dump frames",
  series_run_check: "the run check of library series",
  series_describe: "series descriptions",
};

/** ``kinds``: the kinds of the install's libraries (``GET /libraries``); when given, lines about a kind the install
 *  has no library of are left out (no "Track new manga volumes" warning without a manga library). */
export function settingsSummary(
  s: Settings,
  t: Translate,
  time: (epoch: number) => string = (e) => new Date(e * 1000).toISOString(),
  kinds?: string[],
): SummaryLine[] {
  const f = facts(s);
  const out: SummaryLine[] = [];
  const cvWhy = cvWhyNot(s, t);
  const aiWhy = aiWhyNot(s, t);
  const has = (...k: string[]) => !kinds || k.some((x) => kinds.includes(x));
  // nothing automatic was chosen (both switches off): saying so is information, not a warning
  const chosenOff = !s.auto_ai_fill && !s.comicvine_auto;

  // 1. new comics and manga
  if (!has("comic", "manga")) {
    // no comic or manga library: nothing to say about them
  } else if (f.aiOn && f.order === "ai_first") {
    const first = f.webOn
      ? t("New comics and manga: the AI fills them first, with a web search for what it does not know.")
      : t("New comics and manga: the AI fills them first, without a web search.");
    const then = f.cvAuto
      ? t("ComicVine is asked only when the year, publisher or writer stays empty or the AI is unsure.")
      : t("ComicVine would be asked only when the year, publisher or writer stays empty, but {why}: so never.", { why: cvWhy });
    out.push({ text: `${first} ${then}` });
  } else if (f.aiOn) {
    out.push(
      f.cvAuto
        ? { text: t("New comics and manga: ComicVine first, then the AI fills what ComicVine cannot find.") }
        : { text: t("New comics and manga: “ComicVine first” is chosen, but {why}: the AI fills them alone.", { why: cvWhy }), warn: true },
    );
  } else if (f.cvFirst) {
    out.push({ text: t("New comics and manga: {why}, so ComicVine matches them automatically (“ComicVine first”).", { why: aiWhy }) });
  } else if (f.cvAuto) {
    out.push({
      text: t("New comics and manga: {why} and “AI first” is chosen: they keep what the files and their names say until you match them or choose “ComicVine first”.", { why: aiWhy }),
      warn: true,
    });
  } else {
    out.push({
      text: t("New comics and manga: {ai} and {cv}: they keep what the files and their names say; matching only by hand.", { ai: aiWhy, cv: cvWhy }),
      warn: !chosenOff,
    });
  }

  // 2. books (never ComicVine)
  if (!has("book")) {
    // no Books library
  } else if (f.book === "filename") out.push({ text: t("Books: the file name and the book's own data only (never ComicVine).") });
  else if (f.aiOn) out.push({ text: t("Books: the file name and the book's own data, then the AI completes the rest (never ComicVine).") });
  else out.push({ text: t("Books: the file name and the book's own data; they wait for the AI ({why}) and are completed once it runs.", { why: aiWhy }), warn: !chosenOff });

  // 3. web search
  if (!f.searching.length && f.awaitingService.length) {
    // not "off": they wait for the service
    out.push({ text: t("Web search: {names} use the web search service, but it is not set up (Settings → AI → Web search for providers without their own).", { names: f.awaitingService.map((p) => p.label).join(", ") }), warn: true });
  } else if (!f.capable.length) {
    out.push({ text: t("Web search: no switched-on AI provider can search the web (a local model only through a web search service: SearXNG or Brave Search).") });
  } else if (!f.searching.length) {
    const untested = f.capable.filter((p) => p.web_search && !p.web_search_ok);
    out.push(
      untested.length
        ? { text: t("Web search is on for {names}, but its test has not passed: it is not used until “Test web search” passes.", { names: untested.map((p) => p.label).join(", ") }), warn: true }
        : { text: t("Web search is off for every AI provider.") },
    );
  } else if (f.daily <= 0) {
    out.push({ text: t("Web search is on, but the daily limit is 0: no search is made."), warn: true });
  } else {
    const shares = Object.entries(s.web_search_shares ?? {});
    const parts = shares.map(([job, share]) => t("{job} at most {n}", { job: t(SHARE_LABELS[job] ?? job), n: Math.floor(f.daily * share) }));
    const rest = f.daily - shares.reduce((n, [, share]) => n + Math.floor(f.daily * share), 0);
    out.push({
      text: parts.length
        ? t("Web searches: up to {n} a day ({parts}); at least {rest} stay for your own requests and Dump frames.", { n: f.daily, parts: parts.join(", "), rest })
        : t("Web searches: up to {n} a day.", { n: f.daily }),
    });
  }

  // 4. ComicVine
  const state = s.comicvine_state;
  if (!f.hasKey) out.push({ text: t("ComicVine: no API key, so it is never asked (also not by hand).") });
  else if (state?.key_rejected) out.push({ text: t("ComicVine rejected the API key: nothing is sent until the key is saved again."), warn: true });
  else if (state?.paused_until && state.reason === "blocked")
    out.push({ text: t("ComicVine is paused until {time}: it blocked the key for heavy use. Stopped jobs continue by themselves afterwards.", { time: time(state.paused_until) }), warn: true });
  else if (state?.paused_until) out.push({ text: t("ComicVine is paused until {time} (request limit). Stopped jobs continue by themselves afterwards.", { time: time(state.paused_until) }) });
  if (f.hasKey && !s.comicvine_auto) out.push({ text: t("ComicVine: only when you ask (Match on ComicVine, the ComicVine buttons in the editor and on the series page); nothing automatic asks it.") });
  else if (f.hasKey) out.push({ text: t("ComicVine automatically: at most {h} requests an hour and {w} in any 10 minutes.", { h: f.hourly, w: f.windowTotal }) });

  // 5. settings that have no effect with the others as they are
  if (s.cv_series_descriptions && !f.cvAuto && has("comic", "manga"))
    out.push({ text: t("“Fetch series descriptions from ComicVine” is on but does not run: {why}.", { why: cvWhy }), warn: true });
  if (s.track_new_volumes && !f.cvAuto && has("manga"))
    out.push({ text: t("“Track new manga volumes” is on but does not run: {why}.", { why: cvWhy }), warn: true });
  if (s.cv_overwrite && !f.cvFirst)
    out.push({ text: t("“ComicVine may overwrite metadata from the files” has no effect: {why} (a match you pick by hand always applies in full).", { why: overwriteWhyNot(s, t) }), warn: true });
  if ((s.comicvine_window_total ?? 25) > f.hourly)
    out.push({ text: t("ComicVine requests per 10 minutes ({w}) is above the hourly limit ({h}): the hourly limit applies.", { w: s.comicvine_window_total ?? 25, h: f.hourly }), warn: true });
  if (s.default_language && !s.detect_language_ocr)
    out.push({ text: t("“When OCR is not sure” has no effect while the language detection by OCR is off (except “Detect again” in Diagnostics)."), warn: true });
  if (s.watch_force_polling && !s.watch_enabled)
    out.push({ text: t("“Check the folders every so often” has no effect while “Detect new files automatically” is off."), warn: true });
  if (s.auto_tidy_folders && !s.auto_disk_cleanup)
    out.push({ text: t("“…and move files into their template folders” has no effect while the daily cleanup is off (Disk and cache)."), warn: true });
  return out;
}

/** 0.74: one chip of "What works now" (Admin -> Settings, on top): a short state, and where it is set */
export interface StatusChip {
  id: "ai" | "comicvine" | "dump" | "trash" | "backup";
  text: string;
  warn?: boolean;
  /** the address of its setting (an anchor of Admin -> Settings, or another Admin tab) */
  to: string;
}

/** 0.74: the settings summary as five chips: the AI and its fallback, ComicVine, the Dump's follow-up, the
 *  trash and the last backup. ``now`` in epoch seconds. */
export function statusChips(s: Settings, t: Translate, now: number, time: (epoch: number) => string = (e) => new Date(e * 1000).toISOString()): StatusChip[] {
  const f = facts(s);
  const chips: StatusChip[] = [];
  // the AI: the switched-on providers in their order (the first is used, the next ones are the fallback)
  if (!s.ai_providers.length) chips.push({ id: "ai", text: t("AI: none set up"), to: "#ai" });
  else if (!f.enabled.length) chips.push({ id: "ai", text: t("AI: every provider switched off"), warn: true, to: "#ai" });
  else {
    const names = f.enabled.map((p) => p.label).join(" → ");
    chips.push(s.auto_ai_fill ? { id: "ai", text: t("AI: {names}", { names }), to: "#ai" } : { id: "ai", text: t("AI: {names} (does not fill new items)", { names }), to: "#ai" });
  }
  // ComicVine
  const state = s.comicvine_state;
  if (!f.hasKey) chips.push({ id: "comicvine", text: t("ComicVine: no key"), to: "#comicvine" });
  else if (state?.key_rejected) chips.push({ id: "comicvine", text: t("ComicVine: key rejected"), warn: true, to: "#comicvine" });
  else if (state?.paused_until) chips.push({ id: "comicvine", text: t("ComicVine: paused until {time}", { time: time(state.paused_until) }), warn: true, to: "#comicvine" });
  else if (s.comicvine_auto) chips.push({ id: "comicvine", text: t("ComicVine: automatically"), to: "#comicvine" });
  else chips.push({ id: "comicvine", text: t("ComicVine: only by hand"), to: "#comicvine" });
  // the follow-up of a Dump accept
  if (s.dump_accept_follow_up === false) {
    const held = s.held_follow_up;
    chips.push({
      id: "dump",
      text: held ? t("Dump: follow-up jobs at night ({n} waiting)", { n: held.comics ?? "…" }) : t("Dump: follow-up jobs at night"),
      to: "#dump",
    });
  } else chips.push({ id: "dump", text: t("Dump: follow-up jobs right after an accept"), to: "#dump" });
  // the trash
  const keep = s.trash_retention_days;
  chips.push({ id: "trash", text: keep > 0 ? (keep === 1 ? t("Trash: 1 day") : t("Trash: {n} days", { n: keep })) : t("Trash: emptied only by hand"), to: "#trash" });
  // the last backup
  // the server stores its local time without a zone (backup.py: datetime.now()); read as the browser's local time, the
  // same zone at home
  const last = s.last_backup_at ? Date.parse(s.last_backup_at) / 1000 : NaN;
  if (s.auto_backup_days <= 0) chips.push({ id: "backup", text: t("Backup: automatic backups off"), warn: true, to: "/admin/backups" });
  else if (!Number.isFinite(last)) chips.push({ id: "backup", text: t("Backup: none yet"), warn: true, to: "/admin/backups" });
  else {
    const days = Math.max(0, Math.floor((now - last) / 86400));
    chips.push({
      id: "backup",
      text: days === 0 ? t("Backup: today") : days === 1 ? t("Backup: 1 day ago") : t("Backup: {n} days ago", { n: days }),
      warn: days > s.auto_backup_days + 1,
      to: "/admin/backups",
    });
  }
  return chips;
}

export interface AutoJob {
  name: string;
  trigger: string;
  on: boolean;
  /** the state in a word or two ("on", "every 7 days", ...) */
  state: string;
  /** switched on, but it cannot run: why ("" = nothing in the way) */
  blocked?: string;
  /** the Admin tab where it is set ("" = this page) */
  where?: string;
  whereLabel?: string;
}

/** Every automatic job, what starts it and whether it runs with these settings. */
export function automaticWork(s: Settings, t: Translate): AutoJob[] {
  const f = facts(s);
  const on = t("on");
  const off = t("off");
  const days = (n: number) => t("after {n} days", { n });
  return [
    {
      name: t("Noticing new and changed files"),
      trigger: s.watch_enabled
        ? s.watch_force_polling
          ? t("folder watching, polling every {n} s", { n: s.watch_poll_seconds })
          : t("folder watching (file system events)")
        : t("only “Scan for changes”"),
      on: !!s.watch_enabled,
      state: s.watch_enabled ? on : off,
    },
    {
      name: t("Dump proposals, duplicates, tag suggestions"),
      trigger: t("after new or changed files; every Dump proposal again once a day"),
      on: true,
      state: t("always"),
    },
    {
      // 0.70: off = an accept only files the comic; the follow-up waits for the night or "Run them now"
      name: t("Follow-up jobs after a Dump accept"),
      trigger:
        s.dump_accept_follow_up === false
          ? t("held: at night (3:00) or by hand")
          : t("15 seconds after the last accept: proposals of the other Dump files, duplicates, tags, AI fill, previews"),
      on: s.dump_accept_follow_up !== false,
      state: s.dump_accept_follow_up === false ? t("at night") : on,
    },
    {
      name: t("Filling in new comics, manga and books with the AI"),
      trigger: t("after a comic, manga or book reaches a library"),
      on: f.aiOn,
      state: f.aiOn ? on : off,
      blocked: s.auto_ai_fill && !f.aiOn ? aiWhyNot(s, t) : "",
    },
    {
      name: t("Publishers of Dump series from the AI"),
      trigger: t("after the Dump proposals, for frames without a publisher"),
      on: f.publishersOn,
      state: f.publishersOn ? on : off,
      blocked: s.auto_ai_publishers && !f.publishersOn ? providersWhyNot(s, t) : "",
    },
    {
      name: t("AI check whether volumes are one series"),
      trigger: t("after the Dump proposals, for frames of collected editions; every 6 hours for library series"),
      on: !!(s.auto_ai_run_check ?? true) && f.webOn,
      state: (s.auto_ai_run_check ?? true) && f.webOn ? on : off,
      blocked: (s.auto_ai_run_check ?? true) && !f.webOn ? webSearchWhyNot(s, t) || t("today's web searches are set to 0") : "",
    },
    {
      name: t("Books by ISBN from online catalogues"),
      trigger: t("at most once an hour, for books with an ISBN not looked up yet"),
      on: s.isbn_lookup_auto ?? true,
      state: (s.isbn_lookup_auto ?? true) ? on : off,
    },
    {
      name: t("Covers of audiobooks from the internet"),
      trigger: t("after an audiobook scan, for audiobooks without a cover"),
      on: s.audiobook_web_covers ?? true,
      state: (s.audiobook_web_covers ?? true) ? on : off,
    },
    {
      name: t("ComicVine match of new comics"),
      trigger: f.aiOn
        ? t("with “ComicVine first”, after new comics reach a library: the AI picks among ComicVine's candidates")
        : t("with “ComicVine first”, after new comics reach a library"),
      on: f.cvFirst,
      state: f.cvFirst ? on : off,
      blocked: f.order === "comicvine_first" && !f.cvAuto ? cvWhyNot(s, t) : "",
    },
    {
      name: t("Series descriptions from ComicVine"),
      trigger: t("after new comics, for series linked to ComicVine without a description"),
      on: f.cvAuto && !!s.cv_series_descriptions,
      state: f.cvAuto && s.cv_series_descriptions ? on : off,
      blocked: s.cv_series_descriptions && !f.cvAuto ? cvWhyNot(s, t) : "",
    },
    {
      name: t("Collected issues of TPBs and omnibuses"),
      trigger: s.ocr_enabled ? t("after new files: the indicia page, with OCR") : t("after new files: the indicia page, without OCR"),
      on: true,
      state: t("always"),
    },
    {
      name: t("Language detection by OCR"),
      trigger: t("after new files whose language is unknown"),
      on: !!s.detect_language_ocr,
      state: s.detect_language_ocr ? on : off,
    },
    {
      name: t("Text of books for searching inside them"),
      trigger: t("after new or replaced EPUB/PDF books in the Books libraries"),
      on: !!s.fulltext_index,
      state: s.fulltext_index ? on : off,
    },
    {
      name: t("Unpacking ZIP files in the Dump"),
      trigger: t("every minute, once a ZIP has been copied"),
      on: !!s.unpack_zips,
      state: s.unpack_zips ? on : off,
    },
    {
      name: t("Page previews"),
      trigger: t("after new files, while “Allow spoilers” is on"),
      on: !!s.allow_spoilers,
      state: s.allow_spoilers ? on : off,
    },
    {
      name: t("New manga volumes on ComicVine"),
      trigger: t("once a day, series not checked for a week"),
      on: !!s.track_new_volumes && f.cvAuto,
      state: s.track_new_volumes && f.cvAuto ? on : off,
      blocked: s.track_new_volumes && !f.cvAuto ? cvWhyNot(s, t) : "",
    },
    {
      name: t("Backups"),
      trigger: t("by the schedule"),
      on: s.auto_backup_days > 0,
      state: s.auto_backup_days > 0 ? t("every {n} days", { n: s.auto_backup_days }) : off,
      where: "/admin/backups",
      whereLabel: t("Backups"),
    },
    {
      name: t("Library folders cleanup"),
      trigger: t("once a day, when there is something to remove"),
      on: !!s.auto_disk_cleanup,
      state: !s.auto_disk_cleanup ? off : s.auto_tidy_folders ? t("on, also moving files") : on,
      where: "/admin#maintenance",
      whereLabel: t("Daily maintenance"),
    },
    {
      name: t("Deleting files from the trash"),
      trigger: t("files older than the retention period"),
      on: s.trash_retention_days > 0,
      state: s.trash_retention_days > 0 ? days(s.trash_retention_days) : t("only by hand"),
      where: "/admin/libraries",
      whereLabel: t("Libraries"),
    },
    {
      name: t("Forgetting files missing from disk"),
      trigger: t("comics whose files are gone"),
      on: s.forget_missing_after_days > 0,
      state: s.forget_missing_after_days > 0 ? days(s.forget_missing_after_days) : t("only by hand"),
      where: "/admin#maintenance",
      whereLabel: t("Daily maintenance"),
    },
    {
      name: t("Removing unused comics from the reader cache"),
      trigger: t("once a day; the size limit at any time"),
      on: s.cache_expire_days > 0,
      state: s.cache_expire_days > 0 ? days(s.cache_expire_days) : t("only the size limit"),
    },
  ];
}
