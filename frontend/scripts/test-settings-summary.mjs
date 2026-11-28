// 0.46: checks src/settingsSummary.ts (Admin -> Settings, "What these settings do now" and Automatic work).
// Run: node scripts/test-settings-summary.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { automaticWork, booksWhyNot, comicvineWhyNot, orderWhyNot, overwriteWhyNot, settingsSummary, statusChips, webSearchWhyNot } from "../src/settingsSummary.ts";

// the English text with its parameters filled in (what t() does without a translation)
const t = (text, params) => (params ? text.replace(/\{(\w+)\}/g, (m, k) => (params[k] != null ? String(params[k]) : m)) : text);
const provider = (over = {}) => ({ id: "azure", kind: "openai", label: "Azure", model: "m", base_url: "", has_key: true, key_hint: "", enabled: true, web_search: true, web_search_ok: true, ...over });
const base = {
  comicvine_api_key_set: true,
  comicvine_api_key_hint: "",
  ai_providers: [provider()],
  auto_ai_fill: true,
  auto_ai_publishers: true,
  auto_ai_language: "en",
  comicvine_auto: true,
  cv_series_descriptions: false,
  metadata_order: "ai_first",
  book_source: "filename_ai",
  cv_overwrite: false,
  comicvine_hourly_total: 150,
  comicvine_window_total: 25,
  web_search_daily: 1000,
  web_search_shares: { ai_fill: 0.7, fill_after_ban: 0.1, dump_publishers: 0.05, coverage_recalc_ai: 0.05 },
  comicvine_state: { paused_until: null, reason: "", key_rejected: false },
  track_new_volumes: true,
  default_language: "en",
  detect_language_ocr: true,
  watch_enabled: true,
  watch_force_polling: false,
  watch_poll_seconds: 600,
  auto_disk_cleanup: true,
  auto_tidy_folders: false,
  unpack_zips: true,
  allow_spoilers: false,
  ocr_enabled: true,
  auto_backup_days: 7,
  trash_retention_days: 0,
  forget_missing_after_days: 0,
  cache_expire_days: 30,
};
const lines = (over) => settingsSummary({ ...base, ...over }, t);
const text = (over) => lines(over).map((l) => l.text).join("\n");
const warns = (over) => lines(over).filter((l) => l.warn).map((l) => l.text);

// the defaults: AI first with web search, ComicVine as the fallback, nothing ineffective
assert.match(text({}), /the AI fills them first, with a web search/);
assert.match(text({}), /ComicVine is asked only when the year, publisher or writer stays empty/);
// 0.46: every automatic job that searches has a share; together 90%, so 100 stay for the user
assert.match(text({}), /up to 1000 a day \(filling in new comics, manga and books at most 700, the web check .* at most 100, Dump publishers at most 50, recalculating coverage at most 50\); at least 100 stay for your own requests and Dump frames/);
assert.match(text({}), /at most 150 requests an hour and 25 in any 10 minutes/);
assert.deepEqual(warns({}), []);

// after a ComicVine key block: ComicVine switched off -> "so never", manual only; the ComicVine-only switches warn
const cvOff = { comicvine_auto: false };
assert.match(text(cvOff), /but “Use ComicVine automatically” is off: so never/);
assert.match(text(cvOff), /ComicVine: only when you ask/);
assert.ok(warns(cvOff).some((w) => w.startsWith("“Track new manga volumes” is on but does not run")));
assert.ok(warns({ ...cvOff, cv_series_descriptions: true }).some((w) => w.startsWith("“Fetch series descriptions from ComicVine” is on but does not run: “Use ComicVine automatically” is off")));
assert.ok(warns({ ...cvOff, cv_overwrite: true }).some((w) => w.includes("may overwrite metadata from the files” has no effect")));
// 0.46: cv_overwrite applies only to "ComicVine first" with ComicVine used automatically
assert.ok(warns({ cv_overwrite: true }).some((w) => w.includes("has no effect: it applies only with “ComicVine first”")));
assert.deepEqual(warns({ cv_overwrite: true, metadata_order: "comicvine_first" }), []);
assert.ok(warns({ ...cvOff, cv_overwrite: true, metadata_order: "comicvine_first" }).some((w) => w.includes("has no effect: “Use ComicVine automatically” is off")));
// series descriptions with ComicVine on: no warning
assert.deepEqual(warns({ cv_series_descriptions: true }), []);
// no key at all
assert.match(text({ comicvine_api_key_set: false }), /no API key, so it is never asked/);
assert.ok(warns({ comicvine_api_key_set: false, cv_series_descriptions: true }).some((w) => w.includes("does not run: there is no ComicVine key")));

// ComicVine first with ComicVine off: the AI alone (a warning)
assert.ok(warns({ ...cvOff, metadata_order: "comicvine_first" }).some((w) => w.includes("“ComicVine first” is chosen")));
assert.match(text({ metadata_order: "comicvine_first" }), /ComicVine first, then the AI/);

// no AI: ComicVine's match job or nothing
assert.match(text({ auto_ai_fill: false, metadata_order: "comicvine_first" }), /“AI fills new comics, manga and books” is off, so ComicVine matches them automatically/);
assert.match(text({ auto_ai_fill: false }), /they keep what the files and their names say until you match them or choose “ComicVine first”/);
assert.match(text({ ai_providers: [provider({ enabled: false })], ...cvOff }), /every AI provider is switched off and “Use ComicVine automatically” is off/);
assert.ok(warns({ auto_ai_fill: false }).some((w) => w.startsWith("Books: the file name and the book's own data; they wait for the AI")));
assert.match(text({ book_source: "filename" }), /Books: the file name and the book's own data only/);

// web search states
assert.match(text({ ai_providers: [provider({ kind: "local", web_search: false })] }), /no switched-on AI provider can search the web/);
assert.ok(warns({ ai_providers: [provider({ web_search_ok: null })] }).some((w) => w.startsWith("Web search is on for Azure, but its test has not passed")));
assert.match(text({ ai_providers: [provider({ web_search: false })] }), /Web search is off for every AI provider/);
assert.match(text({ ai_providers: [provider({ web_search: false })] }), /the AI fills them first, without a web search/);
assert.ok(warns({ web_search_daily: 0 }).some((w) => w.includes("the daily limit is 0")));
// a provider set to "the web search service" while none is set up: said so, not "off"
const viaService = { ai_providers: [provider({ web_search_mode: "external", web_search: false })] };
assert.ok(warns(viaService).some((w) => w.startsWith("Web search: Azure use the web search service, but it is not set up")));
assert.doesNotMatch(text(viaService), /Web search is off for every AI provider/);
assert.equal(webSearchWhyNot(viaService.ai_providers ? { ...base, ...viaService } : base, t), "the web search service is not set up");
const local = { ai_providers: [provider({ kind: "local", web_search_mode: "external", web_search: false })] };
assert.ok(warns(local).some((w) => w.includes("use the web search service, but it is not set up")));
// set up: it searches
assert.doesNotMatch(text({ ...viaService, web_search_external: { kind: "searxng", url: "http://s:8080", max_results: 5, api_key_set: false, api_key_hint: "" } }), /not set up/);

// ComicVine pause and a rejected key
const at = 1_900_000_000;
assert.ok(warns({ comicvine_state: { paused_until: at, reason: "blocked", key_rejected: false } }).some((w) => w.includes("blocked the key for heavy use")));
assert.match(text({ comicvine_state: { paused_until: at, reason: "", key_rejected: false } }), /paused until .* \(request limit\)/);
assert.ok(warns({ comicvine_state: { paused_until: null, reason: "", key_rejected: true } }).some((w) => w.startsWith("ComicVine rejected the API key")));

// other combinations without effect
assert.ok(warns({ comicvine_window_total: 60, comicvine_hourly_total: 40 }).some((w) => w.includes("above the hourly limit (40)")));
assert.match(text({ comicvine_window_total: 60, comicvine_hourly_total: 40 }), /at most 40 requests an hour and 40 in any 10 minutes/);
assert.ok(warns({ detect_language_ocr: false }).some((w) => w.startsWith("“When OCR is not sure” has no effect")));
assert.deepEqual(warns({ detect_language_ocr: false, default_language: "" }), []);
assert.ok(warns({ watch_enabled: false, watch_force_polling: true }).some((w) => w.startsWith("“Check the folders every so often” has no effect")));
assert.ok(warns({ auto_disk_cleanup: false, auto_tidy_folders: true }).some((w) => w.includes("move files into their template folders")));

// automatic work: every job named once, its state follows the settings
const jobs = automaticWork(base, t);
assert.equal(new Set(jobs.map((j) => j.name)).size, jobs.length);
const job = (over, name) => automaticWork({ ...base, ...over }, t).find((j) => j.name === name);
assert.equal(job({}, "Filling in new comics, manga and books with the AI").on, true);
// 0.46: the fill and the Dump publishers have their own switches
assert.equal(job({ auto_ai_fill: false }, "Publishers of Dump series from the AI").on, true);
assert.equal(job({ auto_ai_publishers: false }, "Publishers of Dump series from the AI").on, false);
assert.equal(job({ auto_ai_publishers: false }, "Filling in new comics, manga and books with the AI").on, true);
assert.equal(job({ ai_providers: [] }, "Publishers of Dump series from the AI").blocked, "no AI provider is set up");
assert.equal(job(cvOff, "New manga volumes on ComicVine").state, "off");
assert.equal(job(cvOff, "New manga volumes on ComicVine").blocked, "“Use ComicVine automatically” is off");
assert.equal(job({ ...cvOff, track_new_volumes: false }, "New manga volumes on ComicVine").blocked, "");
assert.equal(job({ ai_providers: [] }, "Filling in new comics, manga and books with the AI").blocked, "no AI provider is set up");
assert.equal(job({ auto_ai_fill: false }, "Filling in new comics, manga and books with the AI").blocked, "");
assert.equal(job({}, "ComicVine match of new comics").on, false); // "AI first": no ComicVine match first
assert.equal(job({ metadata_order: "comicvine_first" }, "ComicVine match of new comics").on, true);
assert.equal(job({ ...cvOff, metadata_order: "comicvine_first" }, "ComicVine match of new comics").blocked, "“Use ComicVine automatically” is off");
assert.equal(job({ cv_series_descriptions: true }, "Series descriptions from ComicVine").on, true);
assert.equal(job({ ...cvOff, cv_series_descriptions: true }, "Series descriptions from ComicVine").blocked, "“Use ComicVine automatically” is off");
assert.equal(job({}, "Backups").state, "every 7 days");
assert.equal(job({}, "Deleting files from the trash").state, "only by hand");
assert.equal(job({ watch_force_polling: true }, "Noticing new and changed files").trigger, "folder watching, polling every 600 s");
assert.equal(job({ auto_tidy_folders: true }, "Library folders cleanup").state, "on, also moving files");
// 0.46: the daily maintenance is set on Settings (0.74: Advanced -> Disk and cache, the old anchor leads there)
assert.equal(job({}, "Library folders cleanup").where, "/admin#maintenance");
assert.equal(job({}, "Forgetting files missing from disk").where, "/admin#maintenance");
assert.ok(jobs.every((j) => j.where !== "/admin/system"));

// 0.46: the reasons a switch is greyed ("" = it can work)
const why = (fn, over) => fn({ ...base, ...over }, t);
assert.equal(why(comicvineWhyNot, {}), "");
assert.equal(why(comicvineWhyNot, cvOff), "“Use ComicVine automatically” is off");
assert.equal(why(comicvineWhyNot, { comicvine_api_key_set: false }), "there is no ComicVine key");
assert.equal(why(overwriteWhyNot, {}), "it applies only with “ComicVine first”");
assert.equal(why(overwriteWhyNot, { metadata_order: "comicvine_first" }), "");
assert.equal(why(overwriteWhyNot, { ...cvOff, metadata_order: "comicvine_first" }), "“Use ComicVine automatically” is off");
assert.equal(why(orderWhyNot, cvOff), "");
assert.match(why(orderWhyNot, { ...cvOff, metadata_order: "comicvine_first" }), /so the AI fills new comics and manga alone/);
assert.equal(why(webSearchWhyNot, {}), "");
assert.match(why(webSearchWhyNot, { ai_providers: [provider({ web_search_ok: null })] }), /passed “Test web search”/);
assert.match(why(webSearchWhyNot, { ai_providers: [provider({ kind: "local" })] }), /can search the web/);
assert.equal(why(booksWhyNot, {}), "");
assert.equal(why(booksWhyNot, { auto_ai_fill: false, book_source: "filename" }), "");
assert.match(why(booksWhyNot, { ai_providers: [] }), /^no AI provider is set up: books wait for the AI$/);

// 0.74: the status chips on top of Admin -> Settings ("What works now")
const NOW = Date.parse("2026-11-16T12:00:00") / 1000;
const chips = (over) => Object.fromEntries(statusChips({ ...base, dump_accept_follow_up: true, last_backup_at: "2026-11-13T03:00:00", ...over }, t, NOW).map((c) => [c.id, c]));
const two = [provider({ label: "LM Studio", kind: "local", id: "studio" }), provider({ label: "Azure" })];
assert.deepEqual(Object.keys(chips({})), ["ai", "comicvine", "dump", "trash", "backup"]);
assert.equal(chips({ ai_providers: two }).ai.text, "AI: LM Studio → Azure");
assert.equal(chips({ ai_providers: [two[0], provider({ label: "Off one", enabled: false })] }).ai.text, "AI: LM Studio");
assert.equal(chips({ ai_providers: [] }).ai.text, "AI: none set up");
assert.equal(chips({ ai_providers: [provider({ enabled: false })] }).ai.warn, true);
assert.match(chips({ auto_ai_fill: false }).ai.text, /does not fill new items/);
assert.equal(chips({}).comicvine.text, "ComicVine: automatically");
assert.equal(chips(cvOff).comicvine.text, "ComicVine: only by hand");
assert.equal(chips({ comicvine_api_key_set: false }).comicvine.text, "ComicVine: no key");
assert.equal(chips({ comicvine_state: { paused_until: NOW + 600, reason: "blocked", key_rejected: false } }).comicvine.warn, true);
assert.equal(chips({ comicvine_state: { paused_until: null, reason: "", key_rejected: true } }).comicvine.text, "ComicVine: key rejected");
assert.equal(chips({}).dump.text, "Dump: follow-up jobs right after an accept");
assert.equal(chips({ dump_accept_follow_up: false }).dump.text, "Dump: follow-up jobs at night");
assert.equal(chips({ dump_accept_follow_up: false, held_follow_up: { comics: 4, hour: 3 } }).dump.text, "Dump: follow-up jobs at night (4 waiting)");
assert.equal(chips({}).trash.text, "Trash: emptied only by hand");
assert.equal(chips({ trash_retention_days: 30 }).trash.text, "Trash: 30 days");
assert.equal(chips({ trash_retention_days: 1 }).trash.text, "Trash: 1 day");
assert.equal(chips({}).backup.text, "Backup: 3 days ago");
assert.equal(chips({}).backup.warn, false);
assert.equal(chips({ last_backup_at: "2026-11-16T03:00:00" }).backup.text, "Backup: today");
assert.equal(chips({ last_backup_at: "2026-11-15T03:00:00" }).backup.text, "Backup: 1 day ago");
assert.equal(chips({ last_backup_at: "2026-11-01T03:00:00" }).backup.warn, true);
assert.equal(chips({ last_backup_at: null }).backup.text, "Backup: none yet");
assert.equal(chips({ auto_backup_days: 0 }).backup.warn, true);
// every chip leads to its setting: an anchor of Settings or the Backups tab
assert.deepEqual(Object.values(chips({})).map((c) => c.to), ["#ai", "#comicvine", "#dump", "#trash", "/admin/backups"]);

console.log("settingsSummary: all checks passed");

// a fresh install without AI and without ComicVine (the setup wizard switches the AI fill off then): calm, no
// warnings; no warning about a kind the install has no library of
const nothing = { ai_providers: [], auto_ai_fill: false, auto_ai_publishers: false, auto_ai_run_check: false,
  comicvine_auto: false, comicvine_api_key_set: false };
const kindsNoManga = ["comic", "book", "audiobook", "video", "magazine"];
assert.deepEqual(settingsSummary({ ...base, ...nothing }, t, undefined, kindsNoManga).filter((l) => l.warn).map((l) => l.text), []);
// with a manga library the switch that cannot run is still named
assert.ok(settingsSummary({ ...base, ...nothing }, t, undefined, [...kindsNoManga, "manga"]).some((l) => l.warn && l.text.startsWith("“Track new manga volumes”")));
// without the kinds (an older caller) as before
assert.ok(warns(nothing).some((w) => w.startsWith("“Track new manga volumes”")));
// no comic or manga library: no line about them; no Books library: no books line
const only = settingsSummary({ ...base, ...nothing }, t, undefined, ["audiobook"]).map((l) => l.text).join("\n");
assert.doesNotMatch(only, /New comics and manga|^Books:/m);
// a switch left on that cannot run is still a warning
assert.ok(settingsSummary({ ...base, ...nothing, auto_ai_fill: true }, t, undefined, kindsNoManga).some((l) => l.warn && l.text.startsWith("New comics and manga")));
console.log("settings summary (fresh install without AI and ComicVine): ok");
