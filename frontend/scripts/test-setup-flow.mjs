// checks src/setupFlow.ts (the setup wizard's questions). Run: node scripts/test-setup-flow.mjs
import assert from "node:assert/strict";
import {
  asksWebSearch, changeBack, DRAFT_VERSION, IN_PLACE_LOSSES, emptyDraft, extrasOf, externalSearch, finishBody, nextScreen, ocrDefault, ocrForLanguage, offersSamples, pastAccount, problems, progress, providerOf,
  restoreDraft, screens, step, storable, WATCH_STYLE_IDS, withAnswer, withPrefills,
} from "../src/setupFlow.ts";
import { pl } from "../src/locales/pl.ts";
import { WATCH_STYLES } from "../src/watchStyles.ts";

const prefills = {
  library_dir: "/library", dump_dir: "/library/Dump", trash_dir: "/library/_Trash", allow_registration: false,
  libraries: [{ kind: "comic", name: "Comics", path: "/library/Comics" }, { kind: "manga", name: "Manga", path: "/library/Manga" },
    { kind: "book", name: "Books", path: "/library/Books" }],
};
const d = emptyDraft(prefills);
const ids = (draft, net) => screens(draft, net).map((s) => s.id); // net undefined: the draft's own flags

// one question per screen; the cache questions only with "hard drive + SSD"
assert.deepEqual(ids(d).slice(0, 7), ["welcome", "palette", "account", "registration", "storage", "mode", "kinds"]);
assert.ok(ids({ ...d, storage: "hdd_with_ssd_cache" }).includes("reader_disk"));
assert.ok(!ids(d).includes("reader_disk") && !ids(d).includes("thumbs_disk"));
// one folder screen per chosen kind, in the fixed order, then Dump and trash
assert.deepEqual(ids({ ...d, kinds: ["book", "comic"] }).filter((x) => x.startsWith("lib:")), ["lib:comic", "lib:book"]);
assert.ok(ids(d).indexOf("trash") === ids(d).indexOf("dump") + 1);
// the watcher question only for a network share
assert.ok(!ids(d).includes("polling") && ids(d, true).includes("polling"));
// AI branches
assert.ok(!ids(d).includes("ai_provider") && !ids(d).includes("ai_connect"));
assert.deepEqual(ids({ ...d, aiType: "api" }).filter((x) => x.startsWith("ai_")), ["ai_type", "ai_provider", "ai_connect"]);
assert.deepEqual(ids({ ...d, aiType: "local", localMode: "have" }).filter((x) => x.startsWith("ai_") || x.startsWith("local_")),
  ["ai_type", "local_mode", "ai_connect"]);
assert.deepEqual(ids({ ...d, aiType: "local", localMode: "create" }).filter((x) => x.startsWith("local_")),
  ["local_mode", "local_machine", "local_compose", "local_pull"]);
// one screen per source, the summary last
assert.deepEqual(ids(d).slice(-8), ["src_comicvine", "src_books", "src_google", "src_covers", "extras", "tour", "samples", "summary"]);
// navigation and progress
const list = screens(d);
assert.equal(step(list, "welcome", -1), "welcome");
assert.equal(step(list, "welcome", 1), "palette");
assert.equal(step(list, "unknown-screen", 1), "welcome");
assert.deepEqual(progress(list, "welcome"), { section: "welcome", fraction: 0 });
assert.equal(progress(list, "summary").fraction, 1);
assert.equal(progress(list, "lib:comic").section, "libraries");

// the stored draft never holds a secret
const secret = { ...d, comicvineKey: "cv-secret", googleKey: "g-secret", ai: { kind: "openai", base_url: "", model: "m", api_key: "sk-secret" } };
const kept = JSON.stringify(storable(secret));
for (const s of ["cv-secret", "g-secret", "sk-secret"]) assert.ok(!kept.includes(s), s);
assert.equal(secret.ai.api_key, "sk-secret"); // the live draft keeps it for Finish

// Finish body
const body = finishBody({ ...secret, aiType: "api", kinds: ["comic", "book"], comicvine: true, google: false, scanNow: false, palette: "sage" });
assert.deepEqual(body.libraries.map((l) => [l.kind, l.path]), [["comic", "/library/Comics"], ["book", "/library/Books"]]);
assert.equal(body.sources.comicvine_key, "cv-secret");
assert.equal(body.sources.google_books_key, ""); // "no" sends no key
// 1.4: "AI checks what a Dump file is" goes with an AI only, "when unsure" unless chosen
assert.equal(finishBody({ ...d, aiType: "none" }).sources.ai_kind_vote, undefined);
assert.equal(finishBody({ ...d, aiType: "api" }).sources.ai_kind_vote, "unsure");
assert.equal(finishBody({ ...d, aiType: "local", aiKindVote: "click" }).sources.ai_kind_vote, "click");
// "Fill in what is missing in new items by itself": on unless unticked, and not a question without an AI
assert.equal(finishBody({ ...d, aiType: "none", aiFill: false }).sources.auto_ai_fill, undefined);
assert.equal(finishBody({ ...d, aiType: "api" }).sources.auto_ai_fill, true);
assert.equal(finishBody({ ...d, aiType: "local", aiFill: false }).sources.auto_ai_fill, false);
assert.equal(body.scan_now, false);
assert.equal(body.palette, "sage");
assert.deepEqual(body.ai_providers, [{ kind: "openai", label: "OpenAI", model: "m", enabled: true, api_key: "sk-secret" }]);
assert.equal(body.reader_cache, null);
assert.deepEqual(providerOf({ ...d, aiType: "none", ai: { kind: "openai", base_url: "", model: "m", api_key: "" } }), []);
assert.deepEqual(providerOf({ ...d, aiType: "local", ai: { kind: "local", base_url: "http://ollama:11434/v1", model: "gemma3:4b", api_key: "" } }),
  [{ kind: "local", label: "Local model", model: "gemma3:4b", enabled: true, base_url: "http://ollama:11434/v1" }]);

// the web search question only for a provider without its own search
assert.ok(!asksWebSearch(d) && !ids(d).includes("web_search"));
for (const apiKind of ["openai", "anthropic", "openrouter", "chatgpt"]) assert.ok(!ids({ ...d, aiType: "api", apiKind }).includes("web_search"), apiKind);
assert.deepEqual(ids({ ...d, aiType: "api", apiKind: "foundry" }).filter((x) => x.startsWith("web_")), ["web_search"]);
assert.deepEqual(ids({ ...d, aiType: "api", apiKind: "foundry", webSearch: "brave" }).filter((x) => x.startsWith("web_")), ["web_search", "web_connect"]);
const created = ids({ ...d, aiType: "local", localMode: "create", webSearch: "searxng" });
assert.ok(created.indexOf("web_search") === created.indexOf("local_pull") + 1 && created.includes("web_connect"));
assert.equal(progress(screens({ ...d, aiType: "local" }), "web_search").section, "ai");
// Extras: one question, then one screen each, before the summary
assert.ok(!ids(d).some((x) => x.startsWith("x_")));
assert.deepEqual(ids({ ...d, extras: true }).slice(-9), ["extras", "x_https", "x_kindle", "x_readers", "x_backups", "x_ocr", "tour", "samples", "summary"]);
assert.equal(progress(screens({ ...d, extras: true }), "x_ocr").section, "extras");
// defaults from the server
const pre = emptyDraft({ ...prefills, cookie_secure: true, ocr_langs: "eng+pol+deu", ocr_available: ["eng", "jpn", "pol"], auto_backup_days: 3, backup_keep: 4 });
assert.equal(pre.https, "proxy");
assert.deepEqual(pre.ocrLangs, ["eng", "pol"]); // not installed: left out
assert.equal(pre.backupDays, 3);
// no RC_OCR_LANGS: English plus the chosen language (the server's default for that install language)
const avail = ["eng", "jpn", "pol"];
assert.deepEqual(emptyDraft({ ...prefills, ocr_langs: "", ocr_available: avail }).ocrLangs, ["eng"]);
assert.deepEqual(ocrDefault("pl", "", avail), ["eng", "pol"]);
assert.deepEqual(ocrDefault("pl", "eng+jpn", avail), ["eng", "jpn"]); // RC_OCR_LANGS wins
assert.deepEqual(ocrForLanguage(["eng"], "en", "pl", "", avail), ["eng", "pol"]); // untouched: follows the language
assert.deepEqual(ocrForLanguage(["eng", "pol"], "pl", "en", "", avail), ["eng"]);
assert.deepEqual(ocrForLanguage(["eng", "jpn"], "en", "pl", "", avail), ["eng", "jpn"]); // the user's own choice stays
// Finish: the web search service and its provider choice; secrets never stored
const local = { ...d, aiType: "local", localMode: "have", ai: { kind: "local", base_url: "http://h:11434/v1", model: "m", api_key: "" },
  webSearch: "brave", web: { url: "http://searxng:8080", api_key: "brave-secret", max_results: 4 } };
assert.deepEqual(externalSearch(local), { kind: "brave", url: "", api_key: "brave-secret", max_results: 4 });
assert.equal(finishBody(local).ai_providers[0].web_search_mode, "external");
assert.equal(externalSearch({ ...local, webSearch: "none" }), null);
assert.equal(externalSearch({ ...local, aiType: "api", apiKind: "openai", ai: { ...local.ai, kind: "openai" } }), null);
assert.equal(finishBody({ ...local, webSearch: "none" }).ai_providers[0].web_search_mode, undefined);
const extras = { ...local, extras: true, https: "self_signed", kindle: true,
  smtp: { host: "smtp.example.org", port: 465, security: "ssl", user: "u", password: "smtp-secret", from_addr: "a@example.org" },
  backupDays: 2, backupKeep: 6, ocrLangs: ["eng", "jpn"] };
const stored = JSON.stringify(storable(extras));
for (const sec of ["brave-secret", "smtp-secret"]) assert.ok(!stored.includes(sec), sec);
const eb = finishBody(extras);
assert.equal(eb.https, "self_signed");
assert.equal(eb.smtp.password, "smtp-secret");
assert.deepEqual(eb.backups, { auto_backup_days: 2, backup_keep: 6 });
assert.equal(eb.ocr_langs, "eng+jpn");
assert.equal(finishBody({ ...extras, kindle: false }).smtp, null);
assert.deepEqual(extrasOf({ ...extras, extras: false }), { https: null, smtp: null, backups: null, ocr_langs: null });

// --- 0.102 fixes -----------------------------------------------------------------------------------------------
const walk = (draft, change, from) => {
  // Next pressed until the summary: the screens shown on the way
  const seen = [];
  let at = from;
  for (let i = 0; i < 40 && at !== "summary"; i++) {
    at = nextScreen(screens(draft), at, change);
    seen.push(at);
  }
  return seen;
};
const changeAt = (draft, from) => ({ from, known: ids(draft) });

// 1. "Change" on the summary walks the follow-up screens of the new answer, then returns
const noAi = { ...d };
let changed = withAnswer(noAi, { aiType: "api" });
assert.deepEqual(walk(changed, changeAt(noAi, "ai_type"), "ai_type"), ["ai_provider", "ai_connect", "summary"]);
assert.equal(changed.ai.kind, "openai"); // the provider chosen on the next screen, not "" (summary would read "No AI")
const openai = { ...d, aiType: "api", apiKind: "openai", ai: { kind: "openai", base_url: "", model: "gpt-x", api_key: "sk" } };
changed = withAnswer(openai, { aiType: "local" });
assert.deepEqual(changed.ai, { kind: "local", base_url: "http://host.docker.internal:11434/v1", model: "", api_key: "" }); // never the old OpenAI
assert.deepEqual(walk(changed, changeAt(openai, "ai_type"), "ai_type"), ["local_mode", "ai_connect", "web_search", "summary"]);
assert.deepEqual(providerOf(changed), []); // no model yet: nothing saved as "local" or as OpenAI
assert.deepEqual(withAnswer(openai, { apiKind: "anthropic" }).ai, { kind: "anthropic", base_url: "", model: "", api_key: "" });
assert.deepEqual(withAnswer({ ...changed, ai: { ...changed.ai, model: "m" } }, { localMode: "create" }).ai, { kind: "", base_url: "", model: "", api_key: "" });
assert.equal(withAnswer(openai, { aiType: "api" }).ai.api_key, "sk"); // the same answer keeps what depends on it
// web search: SearXNG / Brave adds its connection screen
const foundry = { ...d, aiType: "api", apiKind: "foundry", ai: { kind: "foundry", base_url: "https://x", model: "dep", api_key: "secret-ai" } };
assert.deepEqual(walk({ ...foundry, webSearch: "brave" }, changeAt(foundry, "web_search"), "web_search"), ["web_connect", "summary"]);
// the disk screens of "hard drive + SSD", the extras' screens
assert.deepEqual(walk({ ...d, storage: "hdd_with_ssd_cache" }, changeAt(d, "storage"), "storage"), ["reader_disk", "thumbs_disk", "summary"]);
assert.deepEqual(walk({ ...d, extras: true }, changeAt(d, "extras"), "extras"), ["x_https", "x_kindle", "x_readers", "x_backups", "x_ocr", "summary"]);
// a newly ticked kind gets its folder screen; the kinds there already are not asked again
assert.deepEqual(walk({ ...d, kinds: ["comic", "manga", "book", "video"] }, changeAt(d, "kinds"), "kinds"), ["lib:video", "summary"]);
// a library folder now on a network share: on to the watcher question, past the folders answered already
assert.deepEqual(walk(withAnswer(d, { network: { comic: true } }), changeAt(d, "lib:comic"), "lib:comic"), ["polling", "summary"]);
// an answer without follow-ups goes straight back; without "Change" Next is the plain next screen
assert.deepEqual(walk(d, changeAt(d, "src_books"), "src_books"), ["summary"]);
assert.deepEqual(walk({ ...d, extras: true }, changeAt({ ...d, extras: true }, "x_https"), "x_https"), ["summary"]);
assert.equal(nextScreen(screens(d), "src_books", null), "src_google");
// "Change" on the connection screen, then Back to the AI question and another answer: its screens are walked again
const fromConnect = changeAt(openai, "ai_connect");
const backTo = changeBack(changeBack(fromConnect, "ai_provider"), "ai_type");
assert.equal(backTo.from, "ai_type");
assert.equal(changeBack(fromConnect, "web_search").from, "ai_connect"); // forward: unchanged
assert.equal(changeBack(null, "ai_type"), null);
assert.deepEqual(walk(withAnswer(openai, { aiType: "local" }), backTo, "ai_type"), ["local_mode", "ai_connect", "web_search", "summary"]);

// 2. the watcher question survives a reload (the network flags are in the draft); a screen that no longer applies
// goes to its neighbours, not to the welcome screen
const net = withAnswer(d, { network: { manga: true } });
assert.ok(ids(net).includes("polling"));
const reloaded = restoreDraft(JSON.parse(JSON.stringify(storable({ ...net, screen: "polling" }))), emptyDraft(prefills), true);
assert.equal(reloaded.screen, "polling");
assert.ok(ids(reloaded).includes("polling"));
assert.ok(!ids(withAnswer(net, { kinds: ["comic", "book"] })).includes("polling")); // unticked: its flag goes
assert.deepEqual(withAnswer(net, { kinds: ["comic", "book"] }).network, {});
assert.equal(step(screens(d), "polling", 1), "scan");
assert.equal(step(screens(d), "polling", -1), "trash");
assert.equal(step(screens(d), "x_kindle", 1), "tour"); // the extras are not asked: on to the last questions
assert.equal(step(screens(d), "web_connect", -1), "ai_type");
assert.equal(finishBody({ ...d, polling: true }).watch.force_polling, false); // no network folder: no polling
assert.equal(finishBody({ ...net, polling: true }).watch.force_polling, true);

// 3. a secret lost with a reload is noticed: the summary marks it and Finish waits
const full = {
  ...foundry, webSearch: "brave", web: { url: "", api_key: "secret-brave", max_results: 5 }, comicvine: true, comicvineKey: "secret-cv", google: true, googleKey: "secret-g",
  extras: true, kindle: true, smtp: { host: "smtp.example.org", port: 587, security: "starttls", user: "u", password: "secret-pw", from_addr: "a@example.org" },
};
assert.deepEqual(problems(full), {});
const back = restoreDraft(JSON.parse(JSON.stringify(storable(full))), emptyDraft(prefills), true);
assert.ok(!JSON.stringify(back).includes("secret-")); // nothing secret came back
assert.deepEqual(Object.fromEntries(Object.entries(problems(back)).map(([k, v]) => [k, v.screen])),
  { ai: "ai_connect", web: "web_connect", smtp: "x_kindle", comicvine: "src_comicvine", google: "src_google" });
for (const p of Object.values(problems(back))) assert.ok(p.text in pl, p.text);
assert.deepEqual(problems({ ...back, ai: { ...back.ai, api_key: "k" }, web: { ...back.web, api_key: "b" }, smtp: { ...back.smtp, password: "p" }, comicvineKey: "c", googleKey: "g" }), {});
assert.deepEqual(problems({ ...back, kindle: false, comicvine: false, google: false, webSearch: "none", aiType: "none" }), {}); // not needed any more
assert.equal(problems({ ...d, aiType: "local", localMode: "create" }).ai.screen, "ai_type"); // never finished
assert.equal(problems({ ...d, aiType: "local", localMode: "have", ai: { kind: "local", base_url: "http://h/v1", model: "", api_key: "" } }).ai.screen, "ai_connect");
assert.equal(problems({ ...d, aiType: "local", localMode: "have", ai: { kind: "local", base_url: "http://h/v1", model: "m", api_key: "" } }).ai, undefined); // no key needed
assert.deepEqual(storable(full).hadSecrets, ["ai", "web", "smtp", "comicvine", "google"]);

// 10. ComicVine with a key from the environment: on by default, no key demanded, the server's key stays
const envKey = emptyDraft({ ...prefills, comicvine_key_set: true });
assert.equal(envKey.comicvine, true);
assert.equal(emptyDraft(prefills).comicvine, false);
assert.deepEqual(problems(envKey, { comicvineKeySet: true }), {});
assert.equal(problems(envKey).comicvine.screen, "src_comicvine");
assert.deepEqual([finishBody(envKey).sources.comicvine_auto, finishBody(envKey).sources.comicvine_key], [true, ""]);

// 11. the stored draft has a version and is merged key by key; one of another build or an abandoned install is dropped
assert.equal(storable(d).v, DRAFT_VERSION);
const fresh = emptyDraft(prefills);
assert.deepEqual(restoreDraft({ ...storable(d), v: undefined, screen: "kinds" }, fresh, true), fresh); // no version
assert.deepEqual(restoreDraft(null, fresh, true), fresh);
assert.deepEqual(restoreDraft("junk", fresh, true), fresh);
const partial = restoreDraft({ v: DRAFT_VERSION, screen: "web_connect", web: { url: "http://s:8080" }, smtp: "broken", ai: { kind: "local", model: 5 }, kinds: ["comic", "nonsense"], paths: { comic: "/c", bogus: "/x", manga: 3 } }, fresh, true);
assert.deepEqual(partial.web, { url: "http://s:8080", api_key: "", max_results: 5 }); // the missing keys from the fresh draft
assert.deepEqual(partial.smtp, fresh.smtp);
assert.deepEqual(partial.ai, { kind: "local", base_url: "", model: "", api_key: "" }); // a value of the wrong type is left out
assert.deepEqual(partial.kinds, ["comic"]);
assert.deepEqual(partial.paths, { ...fresh.paths, comic: "/c" });
assert.equal(restoreDraft({ ...storable(d), screen: "kinds" }, fresh, false).screen, "welcome"); // no users: an old install's draft
assert.equal(restoreDraft({ ...storable(d), screen: "account" }, fresh, false).screen, "account");
assert.equal(restoreDraft({ ...storable(d), screen: "no-such-screen" }, fresh, true).screen, "welcome");

// 12. the server tells its folders only once the administrator is signed in: the questions after the account start from
// them, the answers before it stay, and what was answered later is never filled again
{
  const early = { ...withAnswer(emptyDraft(), { palette: "dusk", lang: "pl" }), screen: "account" };
  assert.deepEqual([early.prefilled, early.paths, early.dumpPath], [false, {}, ""]);
  const seen = { ...prefills, allow_registration: true, ocr_available: ["eng", "pol"], backup_keep: 4 };
  const filled = withPrefills(early, seen);
  assert.deepEqual(filled, { ...emptyDraft(seen), palette: "dusk", lang: "pl", screen: "account", ocrLangs: ["eng", "pol"] });
  const answered = withAnswer(filled, { dumpPath: "/elsewhere", screen: "kinds" });
  assert.equal(withPrefills(answered, seen), answered);
  // reloaded with the session gone: the stored answers, and nothing filled over them after the sign-in
  const signedOut = restoreDraft(JSON.parse(JSON.stringify(storable(answered))), emptyDraft(), true);
  assert.deepEqual(signedOut, answered);
  assert.equal(withPrefills(signedOut, seen).dumpPath, "/elsewhere");
  // the account made in a wizard that had nothing yet, then a reload
  assert.equal(withPrefills(restoreDraft(JSON.parse(JSON.stringify(storable(early))), emptyDraft(seen), true), seen).dumpPath, "/library/Dump");
  // a draft of a build from before this
  const { prefilled: _gone, ...before } = storable(answered);
  assert.equal(withPrefills(restoreDraft(before, emptyDraft(), true), seen).dumpPath, "/elsewhere");
}

// 8. past the account question the administrator must be signed in
assert.ok(!pastAccount("welcome") && !pastAccount("account") && pastAccount("registration") && pastAccount("summary") && pastAccount("lib:comic"));

// 12. the backups line counts in Polish ("co 1 dzień" was "co 1 dni")
assert.equal(pl["every day"], "codziennie");
assert.equal(pl["every {n} days"], "co {n} dni|co {n} dni");
// 13. podcasts: an optional kind, offered but never ticked by default; ticked, it gets its folder screen and library
assert.ok(!d.kinds.includes("podcast"));
const pods = { ...d, kinds: [...d.kinds, "podcast"], paths: { ...d.paths, podcast: "/library/Podcasts" }, names: { ...d.names, podcast: "Podcasts" } };
assert.ok(ids(pods).includes("lib:podcast") && !ids(d).includes("lib:podcast"));
assert.deepEqual(finishBody(pods).libraries.find((l) => l.kind === "podcast"),
  { kind: "podcast", name: "Podcasts", path: "/library/Podcasts", enabled: true });
assert.ok(!finishBody(d).libraries.some((l) => l.kind === "podcast"));
// "Change" on the summary survives a reload: kept in the stored draft, so "Back to the summary" stays
const inChange = { ...d, screen: "ai_type", change: changeAt(d, "ai_type") };
const afterReload = restoreDraft(JSON.parse(JSON.stringify(storable(inChange))), emptyDraft(prefills), true);
assert.deepEqual(afterReload.change, changeAt(d, "ai_type"));
assert.equal(afterReload.screen, "ai_type");
assert.equal(emptyDraft(prefills).change, null);
// on the summary, or of another shape: no change in progress
assert.equal(restoreDraft(JSON.parse(JSON.stringify(storable({ ...inChange, screen: "summary" }))), emptyDraft(prefills), true).change, null);
for (const junk of ["x", 3, { from: 1, known: [] }, { from: "no-such-screen", known: [] }, { from: "ai_type", known: "kinds" }, { from: "ai_type", known: [1] }]) {
  assert.equal(restoreDraft({ ...storable(d), screen: "ai_type", change: junk }, emptyDraft(prefills), true).change, null);
}
assert.ok(!("change" in finishBody(inChange))); // never sent with Finish

// --- the last questions: the tour and the sample items ------------------------------------------------------------
// both before the summary, in a section of their own; the tour is asked always, the samples only when a chosen
// kind takes one (comics, books, videos)
assert.equal(progress(screens(d), "tour").section, "start");
assert.equal(progress(screens(d), "samples").section, "start");
const mangaOnly = { ...d, kinds: ["manga", "audiobook"] };
assert.ok(!offersSamples(mangaOnly) && !ids(mangaOnly).includes("samples") && ids(mangaOnly).includes("tour"));
assert.ok(offersSamples({ ...d, kinds: ["video"] }));
// defaults: the tour yes, the samples no (no answer writes nothing)
assert.equal(d.tour, true);
assert.equal(d.samples, false);
assert.equal(finishBody(d).samples, false);
assert.equal(finishBody(d).tour, true);
assert.equal(finishBody({ ...d, samples: true }).samples, true);
assert.equal(finishBody({ ...mangaOnly, samples: true }).samples, false); // not asked: never sent as yes
assert.equal(finishBody({ ...d, tour: false }).tour, false);
// a reload keeps the answers (they are in the stored draft)
const answered = { ...d, screen: "samples", tour: false, samples: true };
const lastReload = restoreDraft(JSON.parse(JSON.stringify(storable(answered))), emptyDraft(prefills), true);
assert.equal(lastReload.screen, "samples");
assert.equal(lastReload.tour, false);
assert.equal(lastReload.samples, true);
// a draft stored before these questions existed gets the defaults
const older = JSON.parse(JSON.stringify(storable(d)));
delete older.tour;
delete older.samples;
const fromOlder = restoreDraft(older, emptyDraft(prefills), true);
assert.equal(fromOlder.tour, true);
assert.equal(fromOlder.samples, false);
// "Change" on the kinds: a newly ticked video library walks its folder and the samples question is still known
assert.deepEqual(walk({ ...mangaOnly, kinds: ["manga", "audiobook", "comic"], paths: { ...mangaOnly.paths, comic: "/library/Comics" } },
  changeAt(mangaOnly, "kinds"), "kinds"), ["lib:comic", "samples", "summary"]);
assert.ok(pl["First steps"] && pl["Add a few sample items?"] && pl["Show you around after the setup?"]);
console.log("setup flow: ok");

// in-place libraries (the mode screen): asked once before the folder screens, with what is lost listed; no Dump, no
// trash question, no watcher question and no samples in place; the Finish body carries the mode and no Dump or trash
assert.ok(ids(d).indexOf("mode") < ids(d).indexOf("kinds") && ids(d).indexOf("mode") > ids(d).indexOf("storage"));
assert.equal(d.mode, "managed"); // an install starts managed (today's behaviour) unless the user chooses otherwise
const inPlaceDraft = { ...d, mode: "in_place" };
for (const gone of ["dump", "trash", "samples"]) assert.ok(!ids(inPlaceDraft).includes(gone), gone);
assert.ok(!ids(inPlaceDraft, true).includes("polling")); // a network share is checked on a schedule by itself
assert.ok(ids(inPlaceDraft).includes("lib:comic") && ids(inPlaceDraft).includes("scan"));
assert.ok(!offersSamples(inPlaceDraft));
const ipBody = finishBody({ ...inPlaceDraft, polling: true, network: { comic: true } });
assert.equal(ipBody.mode, "in_place");
assert.equal(ipBody.dump_path, "");
assert.equal(ipBody.trash_path, "");
assert.equal(ipBody.watch.force_polling, false);
assert.equal(finishBody(d).mode, "managed");
assert.equal(finishBody(d).dump_path, "/library/Dump");
// the losses are listed, each translated
assert.ok(IN_PLACE_LOSSES.length >= 6);
for (const line of IN_PLACE_LOSSES) assert.ok(pl[line], `Polish entry missing: ${line}`);
// a stored draft keeps a valid mode and drops anything else
assert.equal(restoreDraft({ ...storable(inPlaceDraft) }, d, true).mode, "in_place");
assert.equal(restoreDraft({ ...storable(d), mode: "sideways" }, d, true).mode, "managed");
// "Change" on the mode: the Dump and trash questions come back when switching to managed
const fromInPlace = screens(inPlaceDraft).map((s) => s.id);
assert.equal(nextScreen(screens(d), "mode", { from: "mode", known: fromInPlace }), "dump");
assert.ok(nextScreen(screens(d), "lib:book", { from: "mode", known: fromInPlace }) === "dump");
console.log("in-place wizard checks ok");

// Articles: a question of its own (never one of the kinds), right after the library folders
assert.equal(d.articles, false);
assert.equal(d.articleFetch, true);
const withLibs = ids(d);
assert.equal(withLibs.indexOf("articles"), withLibs.indexOf("lib:book") + 1);
assert.ok(withLibs.indexOf("articles") < withLibs.indexOf("dump"));
assert.equal(progress(screens(d), "articles").section, "libraries");
assert.deepEqual(finishBody(d).articles, { enabled: false, fetch: true });
const yesArticles = { ...d, articles: true, articleFetch: false };
assert.deepEqual(finishBody(yesArticles).articles, { enabled: true, fetch: false });
assert.ok(!finishBody(yesArticles).libraries.some((l) => l.kind === "article"), "never in the list of kinds");
// in place: no Dump, but with Articles (always managed) the trash is asked and sent
const inPlaceArticles = { ...d, mode: "in_place", articles: true, trashPath: "/library/_Trash" };
assert.ok(ids(inPlaceArticles).includes("trash") && !ids(inPlaceArticles).includes("dump"));
assert.equal(finishBody(inPlaceArticles).trash_path, "/library/_Trash");
assert.equal(finishBody(inPlaceArticles).dump_path, "");
assert.ok(!ids({ ...inPlaceArticles, articles: false }).includes("trash"));
assert.equal(finishBody({ ...inPlaceArticles, articles: false }).trash_path, "");
// a stored draft keeps the answers; one of another shape falls back to the defaults
const restoredArticles = restoreDraft({ ...storable(yesArticles), screen: "articles" }, d, true);
assert.equal(restoredArticles.articles, true);
assert.equal(restoredArticles.articleFetch, false);
assert.equal(restoreDraft({ ...storable(d), articles: "yes" }, d, true).articles, false);
// EXPERIMENTAL Watch later: its own question right after Articles, off by default, never in the list of kinds
assert.equal(d.watchLater, false);
assert.equal(withLibs.indexOf("watch_later"), withLibs.indexOf("articles") + 1);
assert.deepEqual(finishBody(d).watch_later, { enabled: false, style: "study" });
const yesWatch = { ...d, watchLater: true, watchStyle: "video" };
assert.deepEqual(finishBody(yesWatch).watch_later, { enabled: true, style: "video" });
assert.ok(!finishBody(yesWatch).libraries.some((l) => l.kind === "watch_later"), "never in the list of kinds");
assert.deepEqual(finishBody({ ...yesWatch, watchStyle: "cinema" }).watch_later, { enabled: true, style: "study" });
// in place: with Watch later (always managed) the trash is asked and sent
const inPlaceWatch = { ...d, mode: "in_place", watchLater: true, trashPath: "/library/_Trash" };
assert.ok(ids(inPlaceWatch).includes("trash"));
assert.equal(finishBody(inPlaceWatch).trash_path, "/library/_Trash");
const restoredWatch = restoreDraft({ ...storable(yesWatch), screen: "watch_later" }, d, true);
assert.equal(restoredWatch.watchLater, true);
assert.equal(restoredWatch.watchStyle, "video");
assert.equal(restoreDraft({ ...storable(yesWatch), watchStyle: "cinema" }, d, true).watchStyle, "study");
// the wizard's styles are the list's registry
assert.deepEqual(WATCH_STYLE_IDS, WATCH_STYLES.map((s) => s.id));
// "Change" on Articles in place: the trash question follows it
assert.equal(nextScreen(screens(inPlaceArticles), "articles", { from: "articles", known: ids({ ...inPlaceArticles, articles: false }) }), "trash");
for (const text of ["Turn on Articles?", "Fetch saved pages and their pictures"]) assert.ok(pl[text], text);
console.log("articles wizard checks ok");
