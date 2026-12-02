// 0.74: checks src/settingsRegistry.ts (Admin -> Settings: the sections, the "changed: n" badges, the settings search and
// the old anchors). Run: node scripts/test-settings-registry.mjs (Node 24 runs the TypeScript modules directly.)
import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { pl } from "../src/locales/pl.ts";
import {
  ADVANCED_GROUPS,
  anchorTarget,
  BASIC_SECTIONS,
  entry,
  fold,
  groupStats,
  hrefOf,
  isChanged,
  KEYWORDS,
  matches,
  OTHER_TABS,
  searchSettings,
  SECTIONS,
  SETTINGS,
  SETTINGS_ANCHORS,
} from "../src/settingsRegistry.ts";

const en = (text, params) => (params ? text.replace(/\{(\w+)\}/g, (m, k) => (params[k] != null ? String(params[k]) : m)) : text);
const tPl = (text, params) => en(pl[text] ?? text, params);

// --- the agreed sections ----------------------------------------------------------------------------------------------
assert.deepEqual(BASIC_SECTIONS.map((s) => s.id), ["auto-fill", "ai", "comicvine", "dump", "display", "trash", "reader-cache"]);
assert.deepEqual(ADVANCED_GROUPS.map((s) => tPl(s.label)), [
  "Źródła danych - szczegóły",
  "AI - szczegóły",
  "ComicVine - limity",
  "Pliki w bibliotece",
  "Obserwowanie i wysyłanie plików",
  "Dysk i cache",
  "Język i OCR",
  "Listy rozpoznawania nazw",
  "Wygląd - pozostałe",
  "E-mail (Kindle)",
  "Do obejrzenia (eksperymentalne)",
]);
const ids = SECTIONS.map((s) => s.id);
assert.equal(new Set(ids).size, ids.length, "a section id twice");
// Basic holds exactly the settings a user usually changes (picked for it), nothing of the description language or backups
// the web search service card sits with the AI providers
const basicKeys = SETTINGS.filter((e) => BASIC_SECTIONS.some((s) => s.id === e.section)).map((e) => e.key);
assert.deepEqual(basicKeys, [null, "ai_providers", "web_search_external", "comicvine_api_key", "dump_accept_follow_up", "cover_scale", "default_palette", "allow_spoilers", "trash_retention_days", "extract_cache_mb"]);
assert.ok(!basicKeys.includes("auto_ai_language") && !basicKeys.includes("auto_backup_days"));
// every entry sits in a known section, every anchor is unique
for (const e of SETTINGS) assert.ok(ids.includes(e.section), `${e.label}: unknown section ${e.section}`);
const anchors = SETTINGS.map((e) => e.anchor);
assert.equal(new Set(anchors).size, anchors.length, "two controls with one id");
assert.throws(() => entry("cover_scale", "files"));
assert.equal(entry("trash_retention_days", "trash").anchor, "set-trash_retention_days");
assert.equal(entry("trash_retention_days", "libraries").anchor, "set-trash_retention_days-libraries");

// every setting the panel edits is somewhere (the settings API's keys, from the backend's _defaults, minus the
// read-only and internal ones)
const storePath = new URL("../../backend/app/settings_store.py", import.meta.url);
if (existsSync(storePath)) {
  // (only in a full checkout: the frontend-only build container has no backend folder)
  const store = readFileSync(storePath, "utf8");
  const defaultsBlock = store.slice(store.indexOf("def _defaults()"), store.indexOf("# \"_\"-prefixed keys"));
  const stored = [...defaultsBlock.matchAll(/^ {8}"([a-z][a-z0-9_]*)":/gm)].map((m) => m[1]);
  const notInPanel = new Set(["ai_prices", "book_types", "video_categories", "reader_cache_path", "thumbs_path", "publisher_aliases", "last_scan_at", "last_backup_at", "install_language"]);
  for (const key of stored) if (!notInPanel.has(key)) assert.ok(SETTINGS.some((e) => e.key === key), `setting ${key} is in no section`);
  for (const e of SETTINGS) if (e.key) assert.ok(stored.includes(e.key), `${e.key} is no stored setting`);

}

// --- every label, hint and section is translated, and the controls carry the ids ------------------------------------
for (const text of [...SECTIONS.map((s) => s.label), ...SETTINGS.flatMap((e) => [e.label, e.hint].filter(Boolean))])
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
for (const e of SETTINGS) {
  const viaReg = e.key && tsx.includes(`reg("${e.key}", "${e.section}")`);
  const viaEntry = e.key && tsx.includes(`entry("${e.key}", "${e.section}").anchor`);
  const literal = tsx.includes(`id="${e.anchor}"`);
  const preset = e.anchor === "set-preset" && tsx.includes('x.anchor === "set-preset"');
  const providers = e.key === "ai_providers" && tsx.includes('entry("ai_providers", "ai")');
  const cv = e.key === "comicvine_api_key" && tsx.includes('entry("comicvine_api_key", "comicvine")');
  const shares = e.key === "web_search_job_shares" && tsx.includes('reg("web_search_job_shares", "ai-details")');
  const group = ADVANCED_GROUPS.some((g) => g.id === e.anchor) && tsx.includes("id={group.id}"); // the group itself
  assert.ok(viaReg || viaEntry || literal || preset || providers || cv || shares || group, `no control carries #${e.anchor} (${e.label})`);
}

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
const files0 = groupStats("files", { write_sidecars: true, write_comicinfo: false, defaults });
assert.deepEqual([files0.total, files0.changed], [4, 0]);
// after changing two settings of the group the badge says 2
assert.equal(groupStats("files", { write_sidecars: false, write_comicinfo: true, defaults }).changed, 2);
assert.equal(groupStats("files", { write_sidecars: false, write_comicinfo: true }).changed, 0); // no defaults sent
for (const g of ADVANCED_GROUPS) assert.ok(groupStats(g.id, {}).total > 0, `${g.id} is empty`);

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
assert.equal(proxy.href, "/admin/https#set-trusted_proxies");
assert.equal(searchSettings("kopie", tPl).find((h) => h.entry.key === "auto_backup_days").href, "/admin/backups#set-auto_backup_days");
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
assert.ok(found("dysk i cache").includes("set-cache_expire_days"));
// a label match comes before a hint match
const spoil = searchSettings("spoiler", tPl);
assert.equal(spoil[0].entry.anchor, "set-allow_spoilers");
// the Settings page's own settings open there (an Advanced one by its anchor, which opens its group)
assert.equal(hrefOf(entry("watch_enabled", "watch")), "/admin#set-watch_enabled");
assert.equal(hrefOf(entry("series_descriptions_daily", "tools")), "/admin/tools#set-series_descriptions_daily-tools");
// 0.74: the description language choice is found, and it sits next to "Language of the descriptions"
assert.ok(found("jezyk publikacji").includes("set-description_language_mode"));
assert.ok(found("opisy w jezyku").includes("set-description_language_mode"));
assert.equal(entry("description_language_mode", "sources").section, "sources");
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
assert.equal(searchSettings("cache", tPl)[0].href, "/admin#set-extract_cache_mb");
assert.ok(found("tymczasowe").includes("set-reader_cache_path"));
// covers and thumbnails
for (const q of ["okladki", "okładki", "miniatury", "thumbnails"]) {
  assert.ok(found(q).slice(0, 3).includes("set-thumbs_path"), `${q}: the thumbnails folder is not near the top`);
  assert.ok(found(q).slice(0, 3).includes("set-cover_scale"), `${q}: the cover size is not near the top`);
}
assert.ok(found("podglady").includes("set-allow_spoilers"));
// trash: the trash settings before "Zużycie i koszt AI" ("koszt" only starts with "kosz")
const kosz = found("kosz");
assert.deepEqual(kosz.slice(0, 3).sort(), ["set-trash_path", "set-trash_retention_days", "set-trash_retention_days-libraries"]);
assert.ok(!kosz.includes("ai-usage") || kosz.indexOf("ai-usage") > 2);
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
assert.ok(found("watcher").includes("set-watch_force_polling"));
assert.ok(found("przyjmowanie").includes("set-dump_accept_follow_up"));
assert.ok(found("import").includes("set-unpack_zips"));
assert.ok(found("metadane").includes("set-comicvine_api_key"));
assert.equal(top("jezyk opisow"), "set-auto_ai_language");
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

// --- the old anchors of Admin -> Settings land on the section that holds them now -----------------------------------
for (const old of ["sources", "ai", "comicvine", "auto", "files", "watch", "cache", "ocr", "display", "maintenance", "email", "ai-usage"])
  assert.ok(anchorTarget(`#${old}`), `#${old} leads nowhere`);
assert.deepEqual(anchorTarget("#maintenance"), { view: "advanced", group: "cache", id: "maintenance" });
assert.deepEqual(anchorTarget("#ai"), { view: "basic", id: "ai" });
assert.deepEqual(anchorTarget("#auto"), { view: "basic", id: "auto", auto: true });
assert.deepEqual(anchorTarget("#email"), { view: "advanced", group: "email", id: "email" });
assert.deepEqual(anchorTarget("#set-watch_enabled"), { view: "advanced", group: "watch", id: "set-watch_enabled" });
assert.deepEqual(anchorTarget("#set-cover_scale"), { view: "basic", id: "set-cover_scale" });
assert.deepEqual(anchorTarget("#ocr"), { view: "advanced", group: "ocr", id: "ocr" });
assert.deepEqual(anchorTarget("#trash"), { view: "basic", id: "trash" });
assert.equal(anchorTarget("#set-trusted_proxies"), null); // another tab's setting: that tab scrolls to it
assert.equal(anchorTarget(""), null);
assert.equal(anchorTarget("#nothing"), null);
for (const target of Object.values(SETTINGS_ANCHORS)) if (target.group) assert.ok(ADVANCED_GROUPS.some((g) => g.id === target.group));
assert.ok(OTHER_TABS.every((s) => !s.view && s.path));
// the optional podcasts kind is found by its Polish words and leads to Admin -> Libraries
for (const q of ["podcasty", "odcinki", "audycje", "podcast"]) {
  assert.equal(searchSettings(q, tPl).find((h) => h.entry.anchor === "podcasts")?.href, "/admin/libraries#podcasts", q);
}
console.log("settings registry: ok");
