// the setup wizard's flow, one question per screen (pages/SetupWizard.tsx). Pure: which screens
// apply to the answers so far, their sections, the draft kept in localStorage (never a secret) and the Finish body.
// scripts/test-setup-flow.mjs checks it.

/** the Watch later list's styles (= the ids of watchStyles.WATCH_STYLES; scripts/test-setup-flow.mjs compares them) */
export const WATCH_STYLE_IDS: string[] = ["study", "video"];

export type Kind = "comic" | "manga" | "artbook" | "book" | "audiobook" | "video" | "magazine" | "podcast";
export type ApiKind = "openai" | "anthropic" | "openrouter" | "foundry" | "chatgpt";

export interface Draft {
  screen: string;
  /** the server's folders and defaults are in it: it tells them only to the administrator, after the account question */
  prefilled: boolean;
  lang: "en" | "pl";
  palette: string;
  allowRegistration: boolean;
  storage: "all_ssd" | "hdd_with_ssd_cache";
  readerMount: string;
  thumbsMount: string;
  /** how the libraries treat their files: "managed" (the app files, tidies and trashes) or "in_place" (files stay
   *  exactly as they are; no Dump, the trash only for the app's own files); per library in Admin later */
  mode: LibraryMode;
  kinds: Kind[];
  paths: Partial<Record<Kind, string>>;
  names: Partial<Record<Kind, string>>;
  dumpPath: string;
  trashPath: string;
  scanNow: boolean;
  polling: boolean;
  aiType: "none" | "api" | "local";
  // 1.4: when the AI is asked what a Dump file is (setting ai_kind_vote; only sent with an AI)
  aiKindVote: "always" | "unsure" | "click" | "off";
  /** the AI fills the empty fields of new items without asking (setting auto_ai_fill; only sent with an AI) */
  aiFill: boolean;
  apiKind: ApiKind;
  localMode: "have" | "create";
  localConfig: string;
  ollamaUrl: string;
  ai: { kind: string; base_url: string; model: string; api_key: string };
  comicvine: boolean;
  comicvineKey: string;
  books: boolean;
  google: boolean;
  googleKey: string;
  covers: boolean;
  // the web search for a provider without its own, and the Extras
  webSearch: "none" | "searxng" | "brave";
  web: { url: string; api_key: string; max_results: number };
  extras: boolean;
  https: "off" | "self_signed" | "proxy";
  kindle: boolean;
  smtp: { host: string; port: number; security: "starttls" | "ssl" | "none"; user: string; password: string; from_addr: string };
  readerKeyName: string;
  backupDays: number;
  backupKeep: number;
  ocrLangs: string[];
  /** the chosen library folders on a network share (the watcher question), per kind; kept in the draft
   *  so a reload does not lose the "polling" screen */
  network: Partial<Record<Kind, boolean>>;
  /** the secrets that were typed before the draft was stored (never their values): after a reload
   *  their answers are marked "key missing" until typed again */
  hadSecrets: SecretName[];
  /** "Change" on the summary in progress: kept with the draft, so "Back to the summary" survives a reload */
  change: ChangeFrom | null;
  /** the last questions: start the in-app tour after Finish; copy the sample items into the new libraries */
  tour: boolean;
  samples: boolean;
  /** Articles (saved web pages, an optional kind asked by a question of its own, never in ``kinds``): make the
   *  library with its inbox; ``articleFetch`` = the setting article_fetch (the server fetches a page when saved) */
  articles: boolean;
  articleFetch: boolean;
  /** EXPERIMENTAL Watch later (YouTube videos downloaded with yt-dlp, its own yes/no question with a warning, off by
   *  default, never in ``kinds``): make the library and switch the downloads on; ``watchStyle`` = the list's default
   *  style (watch_later_style, watchStyles.ts) */
  watchLater: boolean;
  watchStyle: string;
}

export type LibraryMode = "managed" | "in_place";
export const LIBRARY_MODES: LibraryMode[] = ["managed", "in_place"];

/** What an in-place library does not have (the mode screen lists it before the choice; English, translated where
 *  shown). The same list is in docs/setup.md. */
export const IN_PLACE_LOSSES = [
  "No Dump: new files are not filed into these libraries (add them to the folders yourself)",
  "No uploads into these libraries",
  "No Tidy up folders, no renames by the folder template, no Restore original name",
  "No ComicInfo.xml written into archives, no CBR to CBZ conversion, no Replace file",
  "Remove only hides an item in the app (restore it from the trash page); files are never moved to the trash",
  "No moving items to another library, no moving the library folder by the app",
  "No metadata files next to your files (.comicvine.json): the database is the only copy, so keep backups on",
  "Your notes, subtitles and found covers are kept in the app's data folder, not next to the files",
];

/** the libraries keep their files in place: no Dump, no trash folder question, no samples copied into them */
export const inPlace = (d: Draft) => d.mode === "in_place";

export const SECRET_FIELDS = ["comicvineKey", "googleKey"] as const;

/** the stored draft's format; a draft of another format (another build) is dropped */
export const DRAFT_VERSION = 2;

export type SecretName = "ai" | "web" | "smtp" | "comicvine" | "google";
const SECRET_NAMES: SecretName[] = ["ai", "web", "smtp", "comicvine", "google"];

function secretValue(d: Draft, name: SecretName): string {
  if (name === "ai") return d.ai.api_key;
  if (name === "web") return d.web.api_key;
  if (name === "smtp") return d.smtp.password;
  return name === "comicvine" ? d.comicvineKey : d.googleKey;
}

/** AI kinds that cannot work without an API key */
export const KEY_KINDS = ["openai", "anthropic", "openrouter", "foundry"];

/** AI kinds without a web search of their own (services/web_search.KINDS on the server lists those with one) */
export const NO_NATIVE_SEARCH = ["foundry", "local"];

/** the library kinds the shipped sample items go to (backend services/samples.py; a backend test compares them) */
export const SAMPLE_KINDS: Kind[] = ["comic", "book", "video"];

/** the samples question applies: a chosen kind takes one of the sample items */
export const offersSamples = (d: Draft) => !inPlace(d) && d.kinds.some((k) => SAMPLE_KINDS.includes(k));

// podcasts are an optional kind: offered like the others, never ticked by default (``emptyDraft``)
export const KINDS: Kind[] = ["comic", "manga", "artbook", "book", "audiobook", "video", "magazine", "podcast"];

export const SECTIONS = [
  { id: "welcome", label: "Welcome" },
  { id: "account", label: "Account" },
  { id: "disks", label: "Disks" },
  { id: "libraries", label: "Libraries" },
  { id: "ai", label: "AI" },
  { id: "sources", label: "Sources" },
  { id: "extras", label: "Extras" },
  { id: "start", label: "First steps" },
  { id: "summary", label: "Summary" },
] as const;

export type SectionId = (typeof SECTIONS)[number]["id"];

export interface Screen {
  id: string;
  section: SectionId;
}

export interface DraftPrefills {
  library_dir: string;
  dump_dir: string;
  trash_dir: string;
  libraries: { kind: string; name: string; path: string }[];
  /** where an Articles library goes when the Articles question is answered yes */
  articles_path?: string;
  /** where a Watch later library goes when its experimental question is answered yes */
  watch_later_path?: string;
  allow_registration?: boolean;
  cookie_secure?: boolean;
  ocr_langs?: string;
  ocr_available?: string[];
  auto_backup_days?: number;
  backup_keep?: number;
  /** a ComicVine key comes from the environment (RC_COMICVINE_API_KEY) */
  comicvine_key_set?: boolean;
}

/** tesseract's code of each language the wizard offers (the install language: the server's OCR default) */
const OCR_CODE: Record<string, string> = { en: "eng", pl: "pol" };

/** The OCR languages the wizard starts from: RC_OCR_LANGS when the server has it, else English plus the chosen
 *  language (the server's own default for that install language), only those the image has. */
export function ocrDefault(lang: string, fixed?: string | null, available?: string[]): string[] {
  const codes = fixed ? fixed.split("+") : ["eng", OCR_CODE[lang] ?? "eng"];
  return [...new Set(codes)].filter((c) => !!c && (!available || available.includes(c)));
}

/** The OCR languages after the welcome screen's language changes from ``from`` to ``to``: the default of the new
 *  language while the choice is still the old language's default, else the user's own choice as it is. */
export function ocrForLanguage(current: string[], from: string, to: string, fixed?: string | null, available?: string[]): string[] {
  const was = ocrDefault(from, fixed, available);
  const untouched = current.length === was.length && current.every((c) => was.includes(c));
  return untouched ? ocrDefault(to, fixed, available) : current;
}

export function emptyDraft(prefills?: DraftPrefills): Draft {
  const paths: Partial<Record<Kind, string>> = {};
  const names: Partial<Record<Kind, string>> = {};
  for (const lib of prefills?.libraries ?? []) {
    paths[lib.kind as Kind] = lib.path;
    names[lib.kind as Kind] = lib.name;
  }
  return {
    screen: "welcome",
    prefilled: !!prefills,
    lang: "en",
    palette: "paper",
    allowRegistration: !!prefills?.allow_registration,
    storage: "all_ssd",
    readerMount: "",
    thumbsMount: "",
    mode: "managed",
    kinds: ["comic", "manga", "book"],
    paths,
    names,
    dumpPath: prefills?.dump_dir ?? "",
    trashPath: prefills?.trash_dir ?? "",
    scanNow: true,
    polling: false,
    aiType: "none",
    aiKindVote: "unsure",
    aiFill: true,
    apiKind: "openai",
    localMode: "have",
    localConfig: "",
    ollamaUrl: "http://ollama:11434/v1",
    ai: { kind: "", base_url: "", model: "", api_key: "" },
    comicvine: !!prefills?.comicvine_key_set, // a key from the environment: on, as the settings default
    comicvineKey: "",
    books: true,
    google: false,
    googleKey: "",
    covers: true,
    webSearch: "none",
    web: { url: "http://searxng:8080", api_key: "", max_results: 5 },
    extras: false,
    https: prefills?.cookie_secure ? "proxy" : "off",
    kindle: false,
    smtp: { host: "", port: 587, security: "starttls", user: "", password: "", from_addr: "" },
    readerKeyName: "",
    backupDays: prefills?.auto_backup_days ?? 7,
    backupKeep: prefills?.backup_keep ?? 10,
    ocrLangs: ocrDefault("en", prefills?.ocr_langs, prefills?.ocr_available),
    network: {},
    hadSecrets: [],
    change: null,
    tour: true,
    samples: false,
    articles: false,
    articleFetch: true,
    watchLater: false,
    watchStyle: WATCH_STYLE_IDS[0],
  };
}

/** The server's folders and defaults have come: every question after the account starts from them. The answers given
 *  before it stay. */
export function withPrefills(d: Draft, prefills: DraftPrefills): Draft {
  if (d.prefilled) return d;
  const fresh = emptyDraft(prefills);
  return { ...fresh, screen: d.screen, lang: d.lang, palette: d.palette,
           ocrLangs: ocrDefault(d.lang, prefills.ocr_langs, prefills.ocr_available) };
}

const EMPTY_AI = { kind: "", base_url: "", model: "", api_key: "" };
export const LOCAL_DEFAULT_URL = "http://host.docker.internal:11434/v1";

/** an answer with what depends on it reset, so the Finish body can never keep a stale choice (an OpenAI
 *  provider after the user switched to "My own AI", a model of another service). */
export function withAnswer(d: Draft, patch: Partial<Draft>): Draft {
  const out = { ...d, ...patch };
  if (patch.aiType !== undefined && patch.aiType !== d.aiType && !("ai" in patch)) {
    out.ai = out.aiType === "local" && out.localMode === "have" ? { ...EMPTY_AI, kind: "local", base_url: LOCAL_DEFAULT_URL } : { ...EMPTY_AI };
    if (out.aiType === "api") out.ai = { ...EMPTY_AI, kind: out.apiKind };
  }
  if (patch.apiKind !== undefined && patch.apiKind !== d.apiKind && !("ai" in patch)) out.ai = { ...EMPTY_AI, kind: patch.apiKind };
  if (patch.localMode !== undefined && patch.localMode !== d.localMode && !("ai" in patch))
    out.ai = patch.localMode === "have" ? { ...EMPTY_AI, kind: "local", base_url: d.ai.kind === "local" && d.ai.base_url ? d.ai.base_url : LOCAL_DEFAULT_URL } : { ...EMPTY_AI };
  if (patch.kinds !== undefined) {
    // the network flags of unticked kinds go
    const network: Partial<Record<Kind, boolean>> = {};
    for (const k of out.kinds) if (out.network[k] !== undefined) network[k] = out.network[k];
    out.network = network;
  }
  return out;
}

/** a chosen library folder is on a network share (then the watcher question is asked) */
export const networkLibrary = (d: Draft) => d.kinds.some((k) => !!d.network?.[k]);

/** the AI kind the wizard sets up ("" = none yet). "Create one for me" is a local model before it is
 *  downloaded too. */
export function aiKind(d: Draft): string {
  if (d.aiType === "none") return "";
  if (d.aiType === "local") return "local";
  return d.apiKind;
}

/** the "Should the AI search the web?" question applies (a provider without a search of its own). */
export const asksWebSearch = (d: Draft) => NO_NATIVE_SEARCH.includes(aiKind(d));

/** The screens that apply to the answers so far, in order. ``network``: a chosen library folder is on a network share
 *  (then the watcher question is asked; default: the draft's own flags). */
export function screens(d: Draft, network = networkLibrary(d)): Screen[] {
  const out: Screen[] = [
    { id: "welcome", section: "welcome" },
    { id: "palette", section: "welcome" },
    { id: "account", section: "account" },
    { id: "registration", section: "account" },
    { id: "storage", section: "disks" },
  ];
  if (d.storage === "hdd_with_ssd_cache") out.push({ id: "reader_disk", section: "disks" }, { id: "thumbs_disk", section: "disks" });
  out.push({ id: "mode", section: "libraries" }, { id: "kinds", section: "libraries" });
  for (const kind of KINDS) if (d.kinds.includes(kind)) out.push({ id: `lib:${kind}`, section: "libraries" });
  // Articles: asked on its own (yes / no), never one of the kinds above
  out.push({ id: "articles", section: "libraries" });
  // EXPERIMENTAL Watch later: a question of its own too (off by default, with a warning)
  out.push({ id: "watch_later", section: "libraries" });
  // in place: no Dump (nothing is filed into such a library), the trash only for the app's own files (data folder),
  // and network shares are checked on a schedule by themselves (no watcher question). An Articles library is always
  // managed: with it, the trash question is asked in place too (a deleted article goes there)
  if (!inPlace(d)) out.push({ id: "dump", section: "libraries" }, { id: "trash", section: "libraries" });
  else if (d.articles || d.watchLater) out.push({ id: "trash", section: "libraries" });
  if (network && !inPlace(d)) out.push({ id: "polling", section: "libraries" });
  out.push({ id: "scan", section: "libraries" }, { id: "ai_type", section: "ai" });
  if (d.aiType === "api") out.push({ id: "ai_provider", section: "ai" }, { id: "ai_connect", section: "ai" });
  if (d.aiType === "local") {
    out.push({ id: "local_mode", section: "ai" });
    if (d.localMode === "have") out.push({ id: "ai_connect", section: "ai" });
    else out.push({ id: "local_machine", section: "ai" }, { id: "local_compose", section: "ai" }, { id: "local_pull", section: "ai" });
  }
  if (asksWebSearch(d)) {
    out.push({ id: "web_search", section: "ai" });
    if (d.webSearch !== "none") out.push({ id: "web_connect", section: "ai" });
  }
  out.push(
    { id: "src_comicvine", section: "sources" },
    { id: "src_books", section: "sources" },
    { id: "src_google", section: "sources" },
    { id: "src_covers", section: "sources" },
    { id: "extras", section: "extras" },
  );
  if (d.extras)
    out.push(
      { id: "x_https", section: "extras" },
      { id: "x_kindle", section: "extras" },
      { id: "x_readers", section: "extras" },
      { id: "x_backups", section: "extras" },
      { id: "x_ocr", section: "extras" },
    );
  out.push({ id: "tour", section: "start" });
  if (offersSamples(d)) out.push({ id: "samples", section: "start" });
  out.push({ id: "summary", section: "summary" });
  return out;
}

/** every screen there is, in the order they come in (the branches of one question side by side), so a
 *  screen that no longer applies still has a place */
export const SCREEN_ORDER: string[] = [
  "welcome", "palette", "account", "registration", "storage", "reader_disk", "thumbs_disk", "mode", "kinds",
  ...KINDS.map((k) => `lib:${k}`), "articles", "watch_later", "dump", "trash", "polling", "scan", "ai_type", "ai_provider", "local_mode", "ai_connect",
  "local_machine", "local_compose", "local_pull", "web_search", "web_connect", "src_comicvine", "src_books", "src_google",
  "src_covers", "extras", "x_https", "x_kindle", "x_readers", "x_backups", "x_ocr", "tour", "samples", "summary",
];

export const screenRank = (id: string) => SCREEN_ORDER.indexOf(id);

/** The screen after / before ``id`` in the current list. A screen that no longer applies (the watcher question after
 *  its network folder was changed) goes to the nearest screen that does in that direction, never back to the start. */
export function step(list: Screen[], id: string, by: 1 | -1): string {
  const i = list.findIndex((s) => s.id === id);
  if (i >= 0) return list[Math.max(0, Math.min(list.length - 1, i + by))].id;
  const rank = screenRank(id);
  if (rank < 0) return list[0].id;
  if (by === 1) return (list.find((s) => screenRank(s.id) > rank) ?? list[list.length - 1]).id;
  return ([...list].reverse().find((s) => screenRank(s.id) < rank) ?? list[0]).id;
}

/** the screens that depend on an answer (shown again after "Change" on the summary when they apply) */
const DEPENDENTS: Record<string, string[]> = {
  storage: ["reader_disk", "thumbs_disk"],
  mode: ["dump", "trash", "polling", "samples"],
  articles: ["trash"],
  watch_later: ["trash"],
  ai_type: ["ai_provider", "local_mode", "ai_connect", "local_machine", "local_compose", "local_pull", "web_search", "web_connect"],
  ai_provider: ["ai_connect", "web_search", "web_connect"],
  local_mode: ["ai_connect", "local_machine", "local_compose", "local_pull", "web_search", "web_connect"],
  local_machine: ["local_compose", "local_pull"],
  local_compose: ["local_pull"],
  web_search: ["web_connect"],
  extras: ["x_https", "x_kindle", "x_readers", "x_backups", "x_ocr"],
};

/** "Change" on the summary: the screen changed and the screens there were then */
export interface ChangeFrom {
  from: string;
  known: string[];
}

/** The screen Next goes to. After "Change" on the summary: on to the next screen that depends on the changed answer or
 *  that a new answer added (a provider's connection, the disk screens, the extras, a newly ticked kind's folder, the
 *  watcher question of a network folder), skipping the questions answered already; none left: the summary. */
export function nextScreen(list: Screen[], id: string, change: ChangeFrom | null): string {
  const n = step(list, id, 1);
  if (!change) return n;
  const deps = DEPENDENTS[change.from] ?? [];
  let i = list.findIndex((s) => s.id === n);
  if (n === id) i = list.length;
  for (; i >= 0 && i < list.length; i++) {
    const s = list[i].id;
    if (s === "summary") break;
    if (!change.known.includes(s) || deps.includes(s)) return s;
  }
  return "summary";
}

/** Back during a "Change": an earlier question reached that way is the one being changed (its follow-ups
 *  are shown again on the way forward). */
export function changeBack(change: ChangeFrom | null, to: string): ChangeFrom | null {
  if (!change || screenRank(to) < 0 || screenRank(to) >= screenRank(change.from)) return change;
  return { ...change, from: to };
}

/** the screen is past the account question (the steps there need the administrator signed in) */
export const pastAccount = (id: string) => screenRank(id) > screenRank("account");

/** The draft as stored in the browser: no secret (API keys) ever; which secrets had been typed is kept (names only). */
export function storable(d: Draft): Draft & { v: number } {
  const had = new Set(d.hadSecrets ?? []);
  for (const name of SECRET_NAMES) if (secretValue(d, name)) had.add(name);
  const out = {
    ...d, v: DRAFT_VERSION, hadSecrets: SECRET_NAMES.filter((n) => had.has(n)),
    ai: { ...d.ai, api_key: "" }, web: { ...d.web, api_key: "" }, smtp: { ...d.smtp, password: "" },
  };
  for (const f of SECRET_FIELDS) out[f] = "";
  return out;
}

const isObject = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);

/** a stored draft on top of the fresh one. Only a draft of this format is used, each value only with
 *  the type the fresh draft has (nested objects merged key by key), so a draft of another build cannot crash the
 *  wizard. Without users (``hasUsers`` false) a draft past the account question belongs to an earlier, abandoned
 *  install: it is dropped. Returns the fresh draft when nothing fits. */
export function restoreDraft(saved: unknown, base: Draft, hasUsers: boolean): Draft {
  if (!isObject(saved) || saved.v !== DRAFT_VERSION) return base;
  if (!hasUsers && typeof saved.screen === "string" && pastAccount(saved.screen)) return base;
  const out: Record<string, unknown> = { ...base };
  for (const [key, fresh] of Object.entries(base)) {
    if (key === "change") continue; // read below, by its own shape
    const value = saved[key];
    if (value === undefined || value === null) continue;
    if (isObject(fresh)) {
      if (!isObject(value)) continue;
      const merged: Record<string, unknown> = { ...fresh };
      for (const [k, v] of Object.entries(value)) {
        // a fixed shape (ai, web, smtp) keeps its keys and types; a map (paths, names, network) takes its entries
        const mapType = key === "network" ? "boolean" : key === "paths" || key === "names" ? "string" : null;
        if (mapType ? (KINDS as string[]).includes(k) && typeof v === mapType : k in fresh && typeof v === typeof fresh[k]) merged[k] = v;
      }
      out[key] = merged;
    } else if (Array.isArray(fresh)) {
      if (Array.isArray(value) && value.every((v) => typeof v === "string")) out[key] = value;
    } else if (typeof value === typeof fresh) out[key] = value;
  }
  const d = out as unknown as Draft;
  if (saved.prefilled === undefined) d.prefilled = true; // an older build: it started with them
  d.kinds = d.kinds.filter((k) => KINDS.includes(k));
  if (!LIBRARY_MODES.includes(d.mode)) d.mode = base.mode;
  if (!WATCH_STYLE_IDS.includes(d.watchStyle)) d.watchStyle = base.watchStyle;
  d.hadSecrets = d.hadSecrets.filter((n) => SECRET_NAMES.includes(n));
  if (screenRank(d.screen) < 0) d.screen = base.screen;
  d.change = restoreChange(saved.change, d.screen);
  return d;
}

/** A stored "Change" in progress: a known screen it started from and the screens there were; none on the summary
 *  itself (it ends there) or for anything of another shape. */
function restoreChange(saved: unknown, screen: string): ChangeFrom | null {
  if (!isObject(saved) || typeof saved.from !== "string" || screenRank(saved.from) < 0 || screen === "summary") return null;
  if (!Array.isArray(saved.known) || !saved.known.every((s) => typeof s === "string")) return null;
  return { from: saved.from, known: saved.known as string[] };
}

/** an answer that cannot be saved as it is (a key lost with a reload, a provider never finished). */
export interface Problem {
  /** the screen that fixes it */
  screen: string;
  /** English, translated where shown */
  text: string;
}

/** The answers that need the user again before Finish, by summary row ("ai", "web", "smtp", "comicvine", "google"). */
export function problems(d: Draft, opts: { comicvineKeySet?: boolean } = {}): Partial<Record<SecretName, Problem>> {
  const out: Partial<Record<SecretName, Problem>> = {};
  if (d.aiType !== "none") {
    const kind = d.ai.kind;
    const wrong = !kind || (d.aiType === "local" ? kind !== "local" : kind === "local");
    if (wrong) out.ai = { screen: "ai_type", text: "Not finished" };
    else if (KEY_KINDS.includes(kind) && !d.ai.api_key.trim()) out.ai = { screen: "ai_connect", text: "Key missing" };
    else if (!d.ai.model.trim() && kind !== "anthropic")
      out.ai = { screen: d.aiType === "local" && d.localMode === "create" ? "local_machine" : "ai_connect", text: "Not finished" };
  }
  if (asksWebSearch(d) && d.webSearch !== "none") {
    if (d.webSearch === "brave" && !d.web.api_key.trim()) out.web = { screen: "web_connect", text: "Key missing" };
    if (d.webSearch === "searxng" && !d.web.url.trim()) out.web = { screen: "web_connect", text: "Not finished" };
  }
  if (d.extras && d.kindle && (d.hadSecrets ?? []).includes("smtp") && !d.smtp.password)
    out.smtp = { screen: "x_kindle", text: "Password missing" };
  if (d.comicvine && !opts.comicvineKeySet && !d.comicvineKey.trim()) out.comicvine = { screen: "src_comicvine", text: "Key missing" };
  if (d.google && !d.googleKey.trim()) out.google = { screen: "src_google", text: "Key missing" };
  return out;
}

/** The provider the AI screens set up, as the settings store takes it (one entry; none = []). */
export function providerOf(d: Draft): Record<string, unknown>[] {
  // a provider never finished (no model) or of the other branch is never saved
  if (d.aiType === "none" || !d.ai.kind || (d.aiType === "local") !== (d.ai.kind === "local") || (!d.ai.model && d.ai.kind !== "anthropic")) return [];
  const labels: Record<string, string> = {
    openai: "OpenAI", anthropic: "Anthropic (Claude)", openrouter: "OpenRouter", foundry: "Azure AI Foundry",
    chatgpt: "ChatGPT", local: "Local model",
  };
  const entry: Record<string, unknown> = { kind: d.ai.kind, label: labels[d.ai.kind] ?? d.ai.kind, model: d.ai.model, enabled: true };
  if (d.ai.base_url && (d.ai.kind === "local" || d.ai.kind === "foundry")) entry.base_url = d.ai.base_url;
  if (d.ai.api_key) entry.api_key = d.ai.api_key;
  if (externalSearch(d)) entry.web_search_mode = "external"; // through SearXNG / Brave
  return [entry];
}

/** the web search service the wizard sets up, as the server takes it (null = none). */
export function externalSearch(d: Draft): { kind: "searxng" | "brave"; url: string; api_key: string; max_results: number } | null {
  if (!asksWebSearch(d) || d.webSearch === "none" || !d.ai.kind) return null;
  return { kind: d.webSearch, url: d.webSearch === "searxng" ? d.web.url : "", api_key: d.webSearch === "brave" ? d.web.api_key : "", max_results: d.web.max_results };
}

/** the Extras as the server takes them; "Later" sends none of them (null: nothing changes). */
export function extrasOf(d: Draft) {
  if (!d.extras) return { https: null, smtp: null, backups: null, ocr_langs: null };
  return {
    https: d.https,
    smtp: d.kindle ? { ...d.smtp } : null,
    backups: { auto_backup_days: d.backupDays, backup_keep: d.backupKeep },
    ocr_langs: d.ocrLangs.length ? d.ocrLangs.join("+") : null,
  };
}

export function finishBody(d: Draft) {
  return {
    web_search: externalSearch(d),
    ...extrasOf(d),
    libraries: KINDS.filter((k) => d.kinds.includes(k)).map((k) => ({ kind: k, name: d.names[k] || k, path: d.paths[k] || "", enabled: true })),
    mode: d.mode,
    // in place: no Dump, and the trash in the app's data folder (the server's default for it); with Articles (always
    // managed) the trash asked for
    dump_path: inPlace(d) ? "" : d.dumpPath,
    trash_path: inPlace(d) && !d.articles && !d.watchLater ? "" : d.trashPath,
    articles: { enabled: d.articles, fetch: d.articleFetch },
    watch_later: { enabled: d.watchLater, style: WATCH_STYLE_IDS.includes(d.watchStyle) ? d.watchStyle : WATCH_STYLE_IDS[0] },
    storage_mode: d.storage,
    reader_cache: d.storage === "hdd_with_ssd_cache" ? d.readerMount || null : null,
    thumbs: d.storage === "hdd_with_ssd_cache" ? d.thumbsMount || null : null,
    ai_providers: providerOf(d),
    sources: {
      comicvine_auto: d.comicvine,
      comicvine_key: d.comicvine ? d.comicvineKey : "",
      isbn_lookup_auto: d.books,
      google_books_key: d.google ? d.googleKey : "",
      audiobook_web_covers: d.covers,
      // 1.4: with an AI only ("No AI for now" stores "off" on the server)
      ...(d.aiType !== "none" ? { ai_kind_vote: d.aiKindVote, auto_ai_fill: d.aiFill } : {}),
    },
    watch: { force_polling: !inPlace(d) && networkLibrary(d) && d.polling },
    allow_registration: d.allowRegistration,
    scan_now: d.scanNow,
    language: d.lang,
    palette: d.palette,
    tour: d.tour,
    // only when a chosen library takes a sample (the question is not asked otherwise)
    samples: d.samples && offersSamples(d),
  };
}

/** The progress bar: the section reached and how far along the screens we are (0..1). */
export function progress(list: Screen[], id: string): { section: SectionId; fraction: number } {
  const i = Math.max(0, list.findIndex((s) => s.id === id));
  return { section: list[i]?.section ?? "welcome", fraction: list.length > 1 ? i / (list.length - 1) : 0 };
}

/** The docker-compose service for "create a local AI for me" (the app never gets the Docker socket). */
export const OLLAMA_COMPOSE = `services:
  ollama:
    image: ollama/ollama
    container_name: ollama
    volumes:
      - ollama:/root/.ollama
    restart: unless-stopped
    # no "ports:" needed: RealLibrary reaches it as http://ollama:11434 on the compose network

  reallibrary:
    # ... your RealLibrary service as it is, plus:
    depends_on:
      - ollama

volumes:
  ollama:
`;

export function volumeSnippet(containerPath: string): string {
  return `services:
  reallibrary:
    volumes:
      - /path/on/your/disk:${containerPath}
`;
}

// SearXNG next to RealLibrary. As documented on docs.searxng.org: the image
// docker.io/searxng/searxng listens on 8080 and reads /etc/searxng/settings.yml (admin/installation-docker.html);
// use_default_settings + server.secret_key (admin/settings/settings.html); search.formats defaults to [html] only and a
// format not listed answers 403 (admin/settings/settings_search.html, dev/search_api.html).
export const SEARXNG_COMPOSE = `services:
  searxng:
    image: docker.io/searxng/searxng:latest
    container_name: searxng
    volumes:
      - ./searxng:/etc/searxng
    restart: unless-stopped
    # no "ports:" needed: RealLibrary reaches it as http://searxng:8080 on the compose network
`;

export const SEARXNG_SETTINGS = `# ./searxng/settings.yml
use_default_settings: true
server:
  secret_key: "change-this-to-a-long-random-text"
  limiter: false
search:
  formats:
    - html
    - json
`;

export const SEARXNG_URL = "http://searxng:8080";
