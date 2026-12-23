// 0.74: checks src/settingsRegistry.ts (the settings pages of the Admin panel: the sections, the technical settings, the
// settings search and the old anchors). Run: node scripts/test-settings-registry.mjs (Node 24 runs the TypeScript modules directly.)
import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { pl } from "../src/locales/pl.ts";
import { currentSection } from "../src/adminMenu.ts";
import { presetKeysInUse } from "../src/settingsPresets.ts";
import {
  ALSO,
  anchorTarget,
  changedTechnical,
  entry,
  fold,
  hrefOf,
  isChanged,
  KEYWORDS,
  matches,
  OLD_ANCHORS,
  searchSettings,
  SECTIONS,
  SETTINGS,
  TECHNICAL,
  TECHNICAL_GROUPS,
  technicalOf,
} from "../src/settingsRegistry.ts";

const en = (text, params) => (params ? text.replace(/\{(\w+)\}/g, (m, k) => (params[k] != null ? String(params[k]) : m)) : text);
const tPl = (text, params) => en(pl[text] ?? text, params);

// --- the pages and their sections -------------------------------------------------------------------------------------
const ids = SECTIONS.map((s) => s.id);
assert.equal(new Set(ids).size, ids.length, "a section id twice");
for (const s of SECTIONS) assert.equal(currentSection(`/admin/${s.path}`), s.path, `${s.id}: no page ${s.path}`);
// the first pages stay short: what a user usually changes
const on = (path) => SETTINGS.filter((e) => SECTIONS.find((s) => s.id === e.section).path === path);
assert.ok(on("metadata").length <= 11 && on("files").length <= 21 && on("look").length <= 5 && on("system").length <= 7);
// every entry sits in a known section; every setting has one control, so every key and every anchor is there once
for (const e of SETTINGS) assert.ok(ids.includes(e.section), `${e.label}: unknown section ${e.section}`);
const anchors = SETTINGS.map((e) => e.anchor);
assert.equal(new Set(anchors).size, anchors.length, "two controls with one id");
const keys = SETTINGS.flatMap((e) => (e.key ? [e.key] : []));
assert.equal(new Set(keys).size, keys.length, "a setting with two controls");
assert.throws(() => entry("no_such_setting"));
assert.equal(entry("trash_retention_days").anchor, "set-trash_retention_days");
assert.deepEqual(entry("write_comicinfo").also, ["comicinfo_convert"]);
// every technical setting is in one group of the page
const grouped = TECHNICAL_GROUPS.flatMap((g) => g.items);
assert.deepEqual([...grouped].sort(), TECHNICAL.map((e) => e.key ?? e.anchor).sort());

// every setting the panel edits is somewhere (the settings API's keys, from the backend's _defaults, minus the
// read-only and internal ones)
const storePath = new URL("../../backend/app/settings_store.py", import.meta.url);
if (existsSync(storePath)) {
  // (only in a full checkout: the frontend-only build container has no backend folder)
  const store = readFileSync(storePath, "utf8");
  const defaultsBlock = store.slice(store.indexOf("def _defaults()"), store.indexOf("# \"_\"-prefixed keys"));
  const stored = [...defaultsBlock.matchAll(/^ {8}"([a-z][a-z0-9_]*)":/gm)].map((m) => m[1]);
  const notInPanel = new Set(["ai_prices", "book_types", "video_categories", "reader_cache_path", "thumbs_path", "publisher_aliases", "last_scan_at", "last_backup_at", "install_language"]);
  for (const key of stored) if (!notInPanel.has(key)) assert.ok(SETTINGS.some((e) => e.key === key || e.also?.includes(key)), `setting ${key} is in no section`);
  for (const e of SETTINGS) for (const k of e.key ? [e.key, ...(e.also ?? [])] : []) assert.ok(stored.includes(k), `${k} is no stored setting`);
}

// --- every label, hint and section is translated, and the controls carry the ids ------------------------------------
for (const text of [...SECTIONS.map((s) => s.label), ...TECHNICAL_GROUPS.map((g) => g.label), ...SETTINGS.flatMap((e) => [e.label, e.hint].filter(Boolean))])
  assert.ok(text in pl, `no Polish for "${text}"`);
const files = [];
const walk = (dir) => {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p);
    else if (/\.tsx$/.test(name)) files.push(readFileSync(p, "utf8"));
  }
};
walk(new URL("../src", import.meta.url).pathname);
const tsx = files.join("\n");
const words = tsx.slice(tsx.indexOf("const WORD_LISTS = ["), tsx.indexOf("] as const", tsx.indexOf("const WORD_LISTS = [")));
for (const e of SETTINGS) {
  const viaReg = e.key && (tsx.includes(`reg("${e.key}")`) || tsx.includes(`setting="${e.key}"`));
  const viaEntry = e.key && new RegExp(`entry\\("${e.key}"\\)(\\.anchor|;)`).test(tsx);
  const literal = tsx.includes(`id="${e.anchor}"`);
  const preset = e.anchor === "set-preset" && tsx.includes('x.anchor === "set-preset"');
  const technical = e.key && e.section === "technical"; // the Technical page builds its rows from the registry
  const word = e.key && e.section === "words" && words.includes(`"${e.key}"`); // the one editor of the word lists
  assert.ok(viaReg || viaEntry || literal || preset || technical || word, `no control carries #${e.anchor} (${e.label})`);
}
// a section an address can name has its element
for (const s of SECTIONS) if (!["libraries", "users", "tools"].includes(s.id)) assert.ok(tsx.includes(`id="${s.id}"`), `no element #${s.id}`);

// --- "changed: n": a setting differs from its default ---------------------------------------------------------------
const defaults = { cover_scale: 125, allow_spoilers: false, web_search_job_shares: { ai_fill: 55, series_describe: 5 }, write_sidecars: true, write_comicinfo: false };
assert.equal(isChanged("cover_scale", { cover_scale: 125 }, defaults), false);
assert.equal(isChanged("cover_scale", { cover_scale: 150 }, defaults), true);
// the same object in another key order is the same value
assert.equal(isChanged("web_search_job_shares", { web_search_job_shares: { series_describe: 5, ai_fill: 55 } }, defaults), false);
assert.equal(isChanged("web_search_job_shares", { web_search_job_shares: { series_describe: 6, ai_fill: 54 } }, defaults), true);
// no default from the server (an older one): never "changed"
assert.equal(isChanged("cover_scale", { cover_scale: 150 }, undefined), false);
assert.equal(isChanged("ocr_langs", { ocr_langs: "pol" }, defaults), false);
const tech = { confirm_tag_delete: true, write_sidecars: true, auto_ai_language: "pl", cover_scale: 150 };
const techDefaults = { confirm_tag_delete: false, write_sidecars: true, auto_ai_language: "en", cover_scale: 125 };
// the language is a choice of the Metadata page, unless the publication's own language is chosen there
assert.deepEqual(changedTechnical({ ...tech, description_language_mode: "app", defaults: techDefaults }).map((e) => e.key), ["confirm_tag_delete"]);
assert.deepEqual(changedTechnical({ ...tech, description_language_mode: "publication", defaults: techDefaults }).map((e) => e.key), ["auto_ai_language", "confirm_tag_delete"]);
assert.deepEqual(changedTechnical(tech), []); // no defaults sent
// the switches of the chosen automatic filling are that choice, not changes; a mix of one's own is
const fill = { auto_ai_fill: false, auto_ai_publishers: false, auto_ai_run_check: false, comicvine_auto: false, isbn_lookup_auto: false };
const fillDefaults = { auto_ai_fill: true, auto_ai_publishers: true, auto_ai_run_check: true, comicvine_auto: true, isbn_lookup_auto: false };
const changedNow = (s) => changedTechnical({ ...s, defaults: fillDefaults }, presetKeysInUse(s));
assert.deepEqual(changedNow(fill), []);
assert.deepEqual(changedNow({ ...fill, auto_ai_publishers: true }).map((e) => e.key), ["auto_ai_fill", "auto_ai_run_check", "comicvine_auto"]);
assert.deepEqual(technicalOf(["auto_ai_language"], { description_language_mode: "app" }), []);

// --- the settings search ----------------------------------------------------------------------------------------------
assert.equal(fold("Wielkość okładek"), "wielkosc okladek");
assert.equal(fold("ŁÓDŹ żółć"), "lodz zolc");
const found = (q, t = tPl) => searchSettings(q, t).map((h) => h.entry.anchor);
// Polish without diacritics finds the Polish label (a real search)
assert.equal(found("okladk")[0], "set-cover_scale");
assert.ok(found("okładek").includes("set-cover_scale"));
assert.ok(found("OKŁADK").includes("set-cover_scale"));
// English too, whatever the language of the page
assert.ok(found("cover size").includes("set-cover_scale"));
assert.ok(found("cover size", en).includes("set-cover_scale"));
// several words: all of them, anywhere in label, hint or section
assert.ok(found("kosz kasuj").includes("set-trash_retention_days"));
// settings on the other tabs: their tab and anchor
const proxy = searchSettings("proxy", tPl).find((h) => h.entry.key === "trusted_proxies");
assert.equal(proxy.href, "/admin/system#set-trusted_proxies");
assert.equal(searchSettings("kopie", tPl).find((h) => h.entry.key === "auto_backup_days").href, "/admin/system#set-auto_backup_days");
assert.ok(found("szablon").includes("set-folder_template"));
assert.equal(searchSettings("zakladanie kont", tPl).find((h) => h.entry.key === "allow_registration").href, "/admin/users#set-allow_registration");
// the book-type list (Admin -> Libraries -> Book types) by its usual names, in both languages
for (const q of ["typy książek", "typy ksiazek", "kategorie", "book types", "categories"]) {
  const hit = searchSettings(q, tPl).find((h) => h.entry.anchor === "book-types");
  assert.ok(hit, `"${q}" does not find the book types`);
  assert.equal(hit.href, "/admin/libraries#book-types");
}
// by the hint text and by the section
assert.ok(found("komga").includes("set-write_comicinfo"));
assert.ok(found("czasopisma").includes("set-extra_magazine_titles"));
assert.ok(found("ustawienia techniczne").includes("set-cache_expire_days"));
// a label match comes before a hint match
const spoil = searchSettings("spoiler", tPl);
assert.equal(spoil[0].entry.anchor, "set-allow_spoilers");
assert.equal(hrefOf(entry("watch_enabled")), "/admin/files#set-watch_enabled");
assert.equal(hrefOf(entry("cv_overwrite")), "/admin/technical#set-cv_overwrite");
assert.equal(hrefOf(entry("series_descriptions_daily")), "/admin/tools#set-series_descriptions_daily");
// the description language is found
assert.ok(found("jezyk publikacji").includes("set-description_language_mode"));
assert.ok(found("opisy w jezyku").includes("set-description_language_mode"));
assert.deepEqual(found("x"), []);
assert.deepEqual(found("   "), []);
assert.deepEqual(found("zzzz nothing like it"), []);

// --- extra search words (synonyms) and ranking ----------------------------------------------------------------------
// every entry has some, and every set of them belongs to an entry
for (const e of SETTINGS) assert.ok(e.keywords && e.keywords.trim(), `${e.anchor} has no extra search words`);
for (const k of Object.keys(KEYWORDS)) assert.ok(SETTINGS.some((e) => (e.key ?? e.anchor) === k), `KEYWORDS.${k} belongs to no entry`);
const top = (q, t = tPl) => found(q, t)[0];
// Polish with and without diacritics finds the reader cache first
assert.equal(top("pamiec podreczna"), "set-extract_cache_mb");
assert.equal(top("pamięć podręczna"), "set-extract_cache_mb");
assert.equal(top("PAMIĘĆ PODRĘCZNA"), "set-extract_cache_mb");
assert.ok(found("bufor").includes("set-reader_cache_path"));
assert.equal(top("cache"), "set-extract_cache_mb");
assert.equal(top("cache", en), "set-extract_cache_mb");
assert.equal(searchSettings("cache", tPl)[0].href, "/admin/files#set-extract_cache_mb");
assert.ok(found("tymczasowe").includes("set-reader_cache_path"));
// covers and thumbnails
for (const q of ["okladki", "okładki", "miniatury", "thumbnails"]) {
  assert.ok(found(q).slice(0, 3).includes("set-thumbs_path"), `${q}: the thumbnails folder is not near the top`);
  assert.ok(found(q).slice(0, 3).includes("set-cover_scale"), `${q}: the cover size is not near the top`);
}
assert.ok(found("podglady").includes("set-allow_spoilers"));
// trash: the trash settings before "Zużycie i koszt AI" ("koszt" only starts with "kosz")
const kosz = found("kosz");
assert.deepEqual(kosz.slice(0, 2).sort(), ["set-trash_path", "set-trash_retention_days"]);
assert.ok(!kosz.includes("ai-usage") || kosz.indexOf("ai-usage") > 1);
assert.equal(top("usuniete"), "set-trash_retention_days");
assert.equal(top("trash", en), "set-trash_retention_days");
// install language, the name recognition lists and the library move
assert.equal(top("jezyk instalacji"), "install-language");
assert.equal(top("język folderów"), "install-language");
assert.equal(top("install language", en), "install-language");
assert.equal(top("sklepy"), "set-extra_shop_suffixes");
assert.equal(top("zrodla"), "set-extra_source_tags");
assert.equal(top("znaczniki"), "set-extra_tag_markers");
assert.equal(top("stop words", en), "set-extra_tag_stop_words");
assert.equal(top("scan words", en), "set-extra_scan_words");
assert.equal(top("aliasy wydawcow"), "set-extra_publisher_aliases");
assert.equal(top("tagi startowe"), "set-extra_book_tags");
for (const q of ["przenies", "migracja", "inny dysk", "przenoszenie biblioteki"]) assert.equal(top(q), "library-move", q);
assert.equal(searchSettings("inny dysk", tPl)[0].href, "/admin/libraries#library-move");
// password and sign-in
for (const q of ["haslo", "hasło", "password"]) assert.equal(top(q), "password", q);
assert.equal(searchSettings("haslo", tPl)[0].href, "/admin/users#password");
assert.ok(found("logowanie").includes("password"));
// HTTPS, address, certificate
for (const q of ["https", "port", "certyfikat", "ssl", "certificate"]) assert.equal(top(q), "https", q);
assert.ok(found("adres ip").includes("set-trusted_proxies"));
// AI
for (const q of ["llm", "sztuczna inteligencja", "dostawca", "provider"]) assert.equal(top(q), "set-ai_providers", q);
assert.ok(found("koszt tokeny").includes("ai-usage"));
// the other synonyms of the list
assert.equal(top("kopia zapasowa"), "set-auto_backup_days");
assert.equal(top("backup", en), "set-auto_backup_days");
assert.ok(found("usypianie").includes("set-watch_enabled"));
assert.ok(found("hdd").includes("set-reader_cache_path"));
assert.ok(found("ssd").includes("set-thumbs_path"));
assert.equal(top("tekst ze skanow"), "set-ocr_enabled");
assert.equal(top("smtp"), "email");
assert.equal(top("kindle"), "email");
assert.equal(top("rejestracja"), "set-allow_registration");
assert.equal(top("obserwowanie folderow"), "set-watch_enabled");
assert.ok(found("skanowanie").includes("set-watch_enabled"));
assert.ok(found("watcher").includes("set-watch_poll_seconds"));
// the second half of a merged control is found by its words
assert.ok(found("polling").includes("set-watch_enabled"));
assert.ok(found("cbr").includes("set-write_comicinfo"));
assert.ok(found("przyjmowanie").includes("set-dump_accept_follow_up"));
assert.ok(found("import").includes("set-unpack_zips"));
assert.ok(found("metadane").includes("set-comicvine_api_key"));
assert.equal(top("jezyk opisow"), "set-description_language_mode");
assert.equal(top("motyw"), "set-default_palette");
assert.equal(top("napisy"), "whisper");
// a label word beats the same word among the extra search words of another setting
assert.equal(searchSettings("https", tPl)[0].score > searchSettings("https", tPl).at(-1).score, true);
assert.equal(top("proxy"), "set-cookie_secure"); // both labels hold it: page order
// short words must start a word: "ai" does not find "e-mail" or "details", "port" does not find "import"
assert.equal(matches("ai", "e-mail details"), false);
assert.equal(matches("ai", "ustawienia ai"), true);
assert.equal(matches("port", "import"), false);
assert.ok(!found("ai").includes("email"));
assert.ok(!found("port").includes("set-unpack_zips"));
// "cover" finds the settings about covers, not those whose long hint mentions covers in passing, and never a word
// that only holds it ("discover", "recover")
assert.equal(matches("cover", "discover recover"), false);
assert.equal(matches("cover", "covers"), true);
for (const t of [tPl, en]) {
  const cover = found("cover", t);
  assert.ok(cover.includes("set-cover_scale") && cover.includes("set-thumbs_path"), cover.join());
  for (const not of ["set-allow_spoilers", "set-isbn_lookup_auto", "library-move"]) assert.ok(!cover.includes(not), `cover: ${not}`);
}
// common queries stay short (the extra words must not make unrelated settings match)
for (const [q, most] of [["cache", 10], ["kosz", 6], ["haslo", 3], ["https", 4], ["okladki", 8], ["backup", 3], ["smtp", 1], ["port", 2], ["ocr", 5], ["dysk", 14]])
  assert.ok(found(q).length <= most, `${q}: ${found(q).length} hits`);

// --- the anchors of earlier layouts lead to the page that holds them now ---------------------------------------------
for (const old of Object.keys(OLD_ANCHORS)) {
  const to = anchorTarget(`#${old}`);
  assert.ok(to, `#${old} leads nowhere`);
  assert.deepEqual(anchorTarget(`#${to.id}`), to, `#${old}: its new place moves again`);
}
assert.deepEqual(anchorTarget("#ai"), { path: "metadata", id: "ai" });
assert.deepEqual(anchorTarget("#comicvine"), { path: "metadata", id: "catalogues" });
assert.deepEqual(anchorTarget("#sources"), { path: "metadata", id: "auto-fill" });
assert.deepEqual(anchorTarget("#maintenance"), { path: "files", id: "set-auto_disk_cleanup" });
assert.deepEqual(anchorTarget("#trash"), { path: "files", id: "set-trash_retention_days" });
assert.deepEqual(anchorTarget("#email"), { path: "system", id: "email" });
assert.deepEqual(anchorTarget("#ocr"), { path: "files", id: "set-ocr_enabled" });
assert.deepEqual(anchorTarget("#set-cover_scale"), { path: "look", id: "set-cover_scale" });
assert.deepEqual(anchorTarget("#set-trusted_proxies"), { path: "system", id: "set-trusted_proxies" });
// a setting that shares a control, and one that had a second control elsewhere
for (const [keep, others] of Object.entries(ALSO))
  for (const k of others) if (!SETTINGS.some((e) => e.key === k)) assert.equal(anchorTarget(`#set-${k}`).id, `set-${keep}`);
assert.deepEqual(anchorTarget("#set-trash_retention_days-libraries"), { path: "files", id: "set-trash_retention_days" });
assert.deepEqual(anchorTarget("#set-author_bios_daily-tools"), { path: "tools", id: "set-author_bios_daily" });
for (const none of ["", "#nothing", "#auto", "#naming", "#convert"]) assert.equal(anchorTarget(none), null, none);
// the optional podcasts kind is found by its Polish words and leads to Admin -> Libraries
for (const q of ["podcasty", "odcinki", "audycje", "podcast"]) {
  assert.equal(searchSettings(q, tPl).find((h) => h.entry.anchor === "podcasts")?.href, "/admin/libraries#podcasts", q);
}
console.log("settings registry: ok");
