// One list of the settings the Admin panel shows: the page and section of each, its label and hint (the same English
// strings the controls show), the "changed: n" count of the technical settings (value != default from GET /admin/settings
// "defaults") and the settings search (label + extra words + hint + section, English and Polish, without diacritics).
// Addresses and anchors of earlier layouts lead to where a setting is now (OLD_ANCHORS, anchorTarget). Pure (no React,
// no i18n import: `t` is passed in), so scripts/test-settings-registry.mjs runs it under Node.
import type { Settings } from "./api";

export type Translate = (text: string, params?: Record<string, string | number | null | undefined>) => string;

export interface Section {
  id: string;
  label: string;
  /** the Admin route of the page that holds it ("" = Overview) */
  path: string;
}

/** The sections of the settings pages, in page order. A page is one topic; there is no Basic and Advanced: a setting that
 *  almost nobody changes is on the Technical page instead (TECHNICAL). */
export const SECTIONS: Section[] = [
  // Libraries
  { id: "libraries", label: "Libraries", path: "libraries" },
  { id: "saving", label: "Articles and YouTube", path: "libraries" },
  // Files and disks
  { id: "new-files", label: "New files", path: "files" },
  { id: "in-files", label: "Reading and writing files", path: "files" },
  { id: "words", label: "Own words for file names and tags", path: "files" },
  { id: "disks", label: "Disks and cleaning up", path: "files" },
  // Metadata and AI
  { id: "auto-fill", label: "Automatic filling of new items", path: "metadata" },
  { id: "ai", label: "AI providers", path: "metadata" },
  { id: "catalogues", label: "Online catalogues", path: "metadata" },
  { id: "ai-more", label: "AI limits and access", path: "metadata" },
  // Look and reading
  { id: "display", label: "Display", path: "look" },
  { id: "search", label: "Search links", path: "look" },
  // System
  { id: "backups", label: "Backups", path: "system" },
  { id: "https", label: "HTTPS", path: "system" },
  { id: "email", label: "E-mail (Kindle)", path: "system" },
  { id: "versions", label: "New versions", path: "system" },
  // Users, and the tools with a setting of their own
  { id: "users", label: "Users", path: "users" },
  { id: "tools", label: "Tools", path: "tools" },
  // the settings almost nobody changes
  { id: "technical", label: "Technical settings", path: "technical" },
];

export interface SettingEntry {
  /** the stored setting (null: a control without a key of the settings API, e.g. a disk choice or the e-mail form) */
  key: string | null;
  label: string;
  hint?: string;
  section: string;
  /** the element id the control carries ("set-<key>") */
  anchor: string;
  /** other stored settings the same control sets (ALSO) */
  also?: string[];
  /** extra search words (synonyms in English and Polish, see KEYWORDS); never shown */
  keywords?: string;
}

type Row = [key: string | null, label: string, hint: string | undefined, section: string, anchor?: string];

const ROWS: Row[] = [
  // --- Look and reading
  ["cover_scale", "Cover size", "Covers in the library and series grids, in percent (100 = the original size, 60–250).", "display"],
  ["default_palette", "Default colours", "The colour palette everyone sees, also on the sign-in page; each person can pick their own in Account (it is kept on their device).", "display"],
  ["allow_spoilers", "Allow spoilers", "Shows three random inside pages of each comic (and of a series) as a small gallery, to see the art style. Previews are built once and kept with the covers.", "display"],
  // --- Metadata and AI
  [null, "Automatic filling of new items", "What fills a new comic, manga or book once it reaches a library.", "auto-fill", "set-preset"],
  ["ai_providers", "AI providers", "The AI services the app may use, in the order they are tried.", "ai"],
  ["ai_kind_vote", "AI checks what a Dump file is", "Asks the AI whether a file in the Dump is a book, a comic, a manga, an artbook or a magazine. Its answer is one vote next to ComicVine's and the ISBN catalogue's; when they disagree, you choose. When unsure: only files that leave a doubt (a PDF or an EPUB of pictures, a volume with a manga's grey pages, sources that disagree), one question per series; at most 200 questions a day in the background.", "auto-fill"],
  ["description_language_mode", "Language of the descriptions", "The language the AI writes descriptions in. The publication's own: each comic, manga or book in its language, a series in the language of most of its items. Descriptions already written stay.", "auto-fill"],
  ["audiobook_web_covers", "Find covers of audiobooks online", "An audiobook without a cover gets one from the internet. It is looked for when neither its folder nor its files hold a picture: at a book linked to it, else at iTunes, Open Library or Google Books (only with its key), and taken only when the title, the volume and the author match. The picture is saved next to the audiobook (cover.jpg, or the file's name with .jpg), never over a file that is there. When nothing matches, it is not looked up again by itself; neither is a cover you remove. Off: only “Find a cover online” on an audiobook's page asks.", "auto-fill"],
  ["web_search_external", "Web search for providers without their own", "A search service (SearXNG on your server, or Brave Search with a key) the AI providers can use to look things up on the web. Each search counts towards the daily limit.", "ai"],
  ["comicvine_api_key", "ComicVine API key", "The key of comicvine.gamespot.com, for matching comics by hand and automatically.", "catalogues"],
  ["google_books_api_key", "Google Books API key", "Without a key Google Books refuses the ISBN lookup (its shared free quota is used up). A key of your own Google Cloud project (Books API switched on) is added to each request; it is never shown again or written to the logs. Empty: Google Books is not asked.", "catalogues"],
  ["web_search_daily", "Web searches per day", "At most this many web searches a day, every provider together (0–1000, default 1000; 0 = never). When they are used up, answers go without a search until midnight.", "ai-more"],
  ["mcp_enabled", "AI clients (MCP)", "An AI app you run yourself (Claude Code, Codex CLI, LM Studio ...) can search the library and, if you allow it, edit it. It connects to the address /mcp with a key each user makes in Account; only a key that allows changes can edit. Off: the address does not exist and no key works.", "ai-more"],
  [null, "AI usage and cost", "Tokens and cost per provider and model, and the prices behind the cost.", "ai-more", "ai-usage"],
  // --- Files and disks
  ["watch_enabled", "Noticing new files", "How the app learns about files copied into the libraries. At once: the system reports them and the disks can sleep. By checking the folders: for libraries on another server, whose changes are not reported.", "new-files"],
  ["dump_accept_follow_up", "After a Dump accept: follow-up jobs at once (off = at night)", "Duplicates, tags, AI metadata and previews of the accepted files start 15 seconds after the last accept. The app also proposes the other Dump files of the series again; all this reads the new files on the disks. Off: an accept only moves the file into its library folder. The rest runs at night (3:00) or when you start it here; until then the other Dump files keep their old proposals and the new files wait for duplicates, tags and AI metadata.", "new-files"],
  ["max_upload_gb", "Largest upload", "Dump uploads and replacing a comic's file. Bigger files are refused before sending; 10 GB always stay free on the disk. A file of any size can also be copied straight into the Dump folder.", "new-files"],
  ["write_comicinfo", "Write metadata into the comic files", "Puts ComicInfo.xml into the archive after edits, ComicVine matches and Dump approvals, so other readers (Komga, Kavita, Panels…) see it too. The whole file is rewritten, which is heavy on hard drives. A converted CBR or CB7 goes to the trash; RAR and PDF are not changed.", "in-files"],
  ["ocr_enabled", "Read text from the pages (OCR)", "Finds the list of collected issues on the indicia page, and the language of a comic when its name and metadata do not tell.", "in-files"],
  ["fulltext_index", "Index the text of books for searching inside them", "EPUB and PDF books of the Books libraries are read once (again after a change) in the background; scanned PDFs without a text layer are left out. The index is a separate file in the data folder (about 2 MB per novel).", "in-files"],
  ["extra_shop_suffixes", "E-book shops at the end of file names", "Shops that name book files after the address of the book's page (“title-author-shop”): the shop's word is left out of the title. One word per line, added to the built-in list.", "words"],
  ["extra_source_tags", "Release groups and sites", "A part of a file name in parentheses that holds one of these names (also as “Name-Group”) is left out instead of becoming a tag. One name per line, added to the built-in list.", "words"],
  ["extra_scan_words", "Scan and release words", "Words only the file name of a scan or a release carries: a tag holding one is not a subject. One word per line, added to the built-in list.", "words"],
  ["extra_tag_markers", "Markers of other tools", "Technical markers other comic tools write into the tags or genres of ComicInfo.xml: never kept as a tag. One per line, added to the built-in list.", "words"],
  ["extra_tag_stop_words", "Words that are no tag", "Plain words that name nothing alone: such a word is never offered as a tag suggestion. One word per line, added to the built-in list.", "words"],
  ["extra_book_tags", "Starter tags for books", "Tags the AI prefers for books when none of the tags your library already uses fits. One tag per line, added to the built-in list.", "words"],
  ["extra_publisher_aliases", "Publisher spellings", "Other spellings of a publisher, one publisher per line: “Name to use: other spelling, other spelling”. New books, comics and Dump proposals get the name to use; a line wins over the built-in list for the spellings it names. A name you locked or merged yourself never changes.", "words"],
  ["extra_non_publishers", "Values that are no publisher", "Values a publisher field may hold that name no publisher (a placeholder, a self-publishing service, a shop): such an item gets no publisher. One per line, added to the built-in list.", "words"],
  ["extra_magazine_titles", "Magazine titles", "A Dump file whose name starts with one of these titles is always a magazine: with a number or a date an issue, with other words a special. One title per line, added to the built-in list; magazines already in your Magazines library are known without it.", "words"],
  ["auto_disk_cleanup", "Daily cleanup", "Removes junk, leftover working files and empty folders once a day, only when there is something to remove. Moving files too: a publisher guessed wrongly by the AI would then move files into a wrong folder by itself.", "disks"],
  ["trash_retention_days", "Delete files from the trash after", "0 = never on its own (only “Delete now” or “Empty trash”)", "disks"],
  ["trash_path", "Trash folder", "Removed files go here first and stay until you delete them or empty the trash. An optional retention period deletes them on its own.", "disks"],
  ["extract_cache_mb", "Reader cache: size limit", "When the limit is reached, the comics read longest ago are removed from the cache first.", "disks"],
  [null, "Reader cache", "A comic is extracted here once when you open it (with the reader's page thumbnails), so pages load fast and the library disks can sleep while you read. Put it on an SSD if you have one. Everything here is a working copy: it can be deleted at any time.", "disks", "set-reader_cache_path"],
  [null, "Thumbnails (covers and page previews)", "Covers and page previews, built once from your files. Default: the data folder. Pick an SSD if the data folder is not on one.", "disks", "set-thumbs_path"],
  // --- System
  ["search_links", "Search links", "Plain links that open a site's search results in a new tab — on the home page (search box) and in the comic view (search for the next part). One link per line: name | address with {query} | comic, manga or all. Lines starting with # are ignored.", "search"],
  ["main_search_link", "Main search engine", "A click on a missing volume (the grey placeholders on a series page) searches for it here.", "search"],
  ["auto_backup_days", "Back up every", "Automatic backups", "backups"],
  ["backup_keep", "Keep", "Automatic backups", "backups"],
  [null, "HTTPS", "Encrypts the connection between your devices and the app. Plain HTTP addresses are redirected to HTTPS while it is on.", "https", "https"],
  ["cookie_secure", "Behind an HTTPS reverse proxy", "The sign-in cookie is sent only over https. Switch it on when a reverse proxy serves this app over https; leave it off when you open the app over plain http (you could not sign in).", "https"],
  ["trusted_proxies", "Trusted proxies", "IP addresses, separated by commas, of the reverse proxy in front of this app. Without it, a page opened through the proxy's https name gets no Secure cookie and http:// links.", "https"],
  [null, "E-mail (Send to Kindle)", "Books go to a Kindle by e-mail through this mail server. Each user enters their own Kindle address in My account, and adds the sender address below to Amazon's “Approved Personal Document E-mail List” (Amazon → Manage Your Content and Devices → Preferences → Personal Document Settings).", "email", "email"],
  ["update_check", "Tell me when a new version is out", "Once a day the app asks GitHub for its latest release (nothing about this install is sent) and shows a newer version with a link to its release notes to the admins. Off: the app never asks.", "versions"],
  // --- Libraries
  ["in_place_check_hours", "Check in-place libraries every", "In-place libraries whose folder gives no change events (a network share, a FUSE mount) are checked with a light listing this often, and once at night.", "libraries"],
  [null, "Move a library to another folder or disk", "The arrow button next to each library (and the Dump) copies its files to a new folder or disk, checks every copied file and switches the stored paths, so progress, covers and metadata stay; or it re-points the library after you moved the files yourself.", "libraries", "library-move"],
  [null, "Book types", "One type per book, from this list only. The AI picks a type from it for new books and books without one; nothing fits = no type. A type you set on a book is never changed by the AI. Renaming a type renames it on its books.", "libraries", "book-types"],
  [null, "Video course categories", "One category per video course. You pick it in the course's Edit dialog or on its Dump card (“+ New category…” adds one there); “AI description” proposes one of this list, or a new one when none fits (added to the list only when you save), and never changes a category you chose. Renaming a category renames it on its courses.", "libraries", "video-categories"],
  [null, "Video course covers", "A course without a picture in its folder gets a frame of its first lesson (the first picture after a black start) or a cover drawn from its title. Frames are made in the background, never during the scan. A course can have its own choice (Edit on the course page); a picture in the course folder always wins.", "libraries", "video-covers"],
  [null, "Podcasts", "Podcasts are optional: add a library of the type Podcasts to use them. One folder = one podcast; its audio and video files are the episodes. The app downloads nothing: you put the files in (the folder, Dump/Podcasts, or “Add episodes” on a podcast's page).", "libraries", "podcasts"],
  [null, "Subtitles (Whisper)", "Video lessons get SRT subtitles from a Whisper server in your own network. Only a private, loopback or link-local address (or a .local or single-label name that resolves to one) is accepted: the audio never goes to a cloud service.", "libraries", "whisper"],
  ["rename_files", "Rename files using the template", "Off (recommended): files keep their original names — they often carry Vol., edition or scan details. Only the folder is chosen.", "libraries"],
  ["folder_template", "Folders", "Organizing templates (Dump → library)", "libraries"],
  ["folder_template_book", "Folders — books in a cycle", "Organizing templates (Dump → library)", "libraries"],
  ["folder_template_book_single", "Folders — books without a cycle", "Organizing templates (Dump → library)", "libraries"],
  ["file_template_comic", "File name — comics", "Organizing templates (Dump → library)", "libraries"],
  ["file_template_manga", "File name — manga", "Organizing templates (Dump → library)", "libraries"],
  ["issue_padding", "Issue number digits", "Organizing templates (Dump → library)", "libraries"],
  ["manga_publishers", "Manga publishers", "Files from these publishers are proposed for the manga library, like the ones from the Dump/Manga folder and from publishers the app knows for manga only. One publisher per line.", "libraries"],
  ["article_fetch", "Fetch saved pages and their pictures", "When someone saves an article (the address field or the bookmarklet's Save), the server fetches that one page and its pictures: public addresses only, never the links in it, never again later. Off: the server makes no request; the bookmarklet keeps only the page your browser sent, and its pictures stay links.", "saving"],
  ["watch_later_download", "Download videos from YouTube", "EXPERIMENTAL. On: an administrator's save (the address field of the YouTube library, the bookmarklet's Save on a YouTube video, Retry) downloads that one video with yt-dlp. This may be against YouTube's terms of service and, depending on the video and where you live, the law: you are responsible. Off: nothing is downloaded; saved videos stay.", "saving"],
  ["watch_later_quality", "Highest quality", "The highest resolution downloaded (the save form can pick another for one video). H.264 + AAC in MP4 up to 1080p plays in every browser; above it YouTube has only VP9 or AV1, which some browsers (older Safari) do not play.", "saving"],
  // --- Users and Tools
  ["allow_registration", "Allow new accounts", "On: anyone who opens the app can create an account (not an administrator). Off: nobody can; the very first account can always be created.", "users"],
  [null, "Change administrator password", undefined, "users", "password"],
  [null, "Corrections", "When the app learns to read something better, what it stored earlier keeps the old value. Here is what today's version would store instead. Nothing changes until you apply it, no file is touched, and every correction can be undone.", "tools", "corrections"],
  ["series_descriptions_daily", "AI descriptions a day", "Series descriptions", "tools"],
  ["author_bios_daily", "Author notes by the AI in the background, per day", "Authors to merge", "tools"],
  // --- Technical settings: the defaults fit almost everyone; a stored value keeps working
  ["metadata_order", "Comics and manga: who fills them first", "AI first: the AI fills a new comic (with a web search when it is on); ComicVine only when the year, publisher or writer stays empty or the AI is unsure. ComicVine first: ComicVine's match first, the AI fills what it cannot find.", "technical"],
  ["cv_overwrite", "ComicVine may overwrite metadata from the files", "With “ComicVine first”: ComicVine's series, number, title, dates, publisher and summary replace those read from the file of a new comic. Off: it only fills what is empty. Fields you edited are never changed; with “AI first” ComicVine only fills what the AI left empty; a match you pick by hand applies in full.", "technical"],
  ["auto_ai_fill", "AI fills new comics, manga and books", "The AI fills the empty fields of new comics, manga and books (description, writers, artists, title, year, publisher) without asking; every new file is a request, which a paid service charges for. Needs a switched-on provider (Metadata and AI).", "technical"],
  ["auto_ai_publishers", "AI looks up Dump publishers", "Dump frames without a publisher get one from the AI in the background (with a web search when it is on), shown as a proposal you accept or change. Needs a switched-on provider.", "technical"],
  ["auto_ai_run_check", "AI checks whether volumes are one series", "Dump frames of TPBs, omnibuses or manga volumes whose years spread, with unnumbered books or mixed titles, and library series accepted without that check, are checked by the AI with a web search: one series run or several. The answer is a proposal; accepting an unchecked frame asks first. Needs a provider with web search.", "technical"],
  ["comicvine_auto", "Use ComicVine automatically", "The one switch for every automatic ComicVine request: “ComicVine first”, ComicVine after the AI, series descriptions, new manga volumes, story arc lists and the ComicVine tasks in Admin → Gaps after updates. Off: only what you do by hand asks ComicVine; answers fetched earlier are still used.", "technical"],
  ["isbn_lookup_auto", "Look up books by ISBN online", "Books with an ISBN get empty fields (description, year, publisher, language, tags, cycle, printed pages, a cover where the file has none) from Open Library, Google Books and Biblioteka Narodowa, at most once an hour, politely. Comics with an ISBN get only what ComicVine left empty (year, publisher, printed pages; a description as a proposal), magazines with an ISSN the National Library's publisher, language and description. Your own edits and covers are never changed. Off: only “Fetch by ISBN” on an item's page asks.", "technical"],
  ["book_source", "Books", "Books never use ComicVine. File name + AI: the file name and the book's own data first, then the AI completes the rest. File name only: no AI for books.", "technical"],
  ["cv_series_descriptions", "Fetch series descriptions from ComicVine", "Series linked to a ComicVine volume get its “about the series” text when they have none (one request per series, once). Nothing else: new comics are matched on ComicVine only with “ComicVine first”. Runs only with “Use ComicVine automatically”.", "technical"],
  ["track_new_volumes", "Track new manga volumes", "Once a day, manga series not checked for a week are asked on ComicVine for volumes newer than yours (Home “New volumes”, the series page). Runs only with “Use ComicVine automatically”; one request per series, your files are not touched.", "technical"],
  ["comicvine_hourly_total", "ComicVine requests per hour", "At most this many ComicVine requests in one hour, all kinds together and yours by hand too (10–190, default 150). ComicVine blocks a key that asks too much; a lower number fills new comics more slowly.", "technical"],
  ["comicvine_window_total", "ComicVine requests per 10 minutes", "At most this many in any 10 minutes (3–60, default 25, never more than the hourly number), so the hour's requests are spread out instead of going out in a few minutes.", "technical"],
  ["auto_ai_language", "Language when the publication's is unknown", "Used with “The publication's own language”, and for the notes about authors.", "technical"],
  ["ai_ask_provider", "Ask which AI to use for each action", "Off: AI buttons use the providers in their order. On: they ask “Which AI should do this?” every time.", "technical"],
  ["ai_search_timeout", "AI search: wait at most", "“Ask AI” by the search field shows the plain search when the AI takes longer (a local model busy with a job is not asked at all).", "technical"],
  ["web_search_job_shares", "Division of searches between jobs", "Percent of the day's web searches each automatic job may use; the rest stays for your own requests and Dump frames.", "technical"],
  ["tag_cleanup_batch", "Finding duplicate tags: how many tags at once", "How many tag names “Find duplicate tags with AI” sends in one call (50–1000, default 250). Fewer fit a small local model better; more mean fewer calls.", "technical"],
  ["write_sidecars", "Save metadata in a file next to the comic (.comicvine.json)", "The library describes itself — after losing the database a scan restores metadata without ComicVine calls.", "technical"],
  ["unpack_zips", "Unpack ZIP files in the Dump", "A ZIP holding comics or books (CBZ, CBR, PDF, EPUB, ...) is unpacked into a folder of the same name in the Dump once it has been copied, and the ZIP goes to the trash. A ZIP of page images stays a comic; a ZIP next to a book of the same name stays its attachment. Password-protected, damaged or unsafe ZIPs are left as they are, with the reason.", "technical"],
  ["watch_poll_seconds", "Poll every", "How often polling walks the library folders (each walk lists the folders on the disks).", "technical"],
  ["watch_debounce_seconds", "Wait after the last change", "Files are processed once a folder has been quiet for this many seconds.", "technical"],
  ["cache_expire_days", "Remove unused comics from the cache after", "Extracted comics and page thumbnails not opened for this long are deleted (only from the data folder; your files are never touched). 0 = only the size limit.", "technical"],
  ["forget_missing_after_days", "Forget missing files automatically after", "0 = only by hand (recommended when libraries live on disks that can be unmounted)", "technical"],
  ["ocr_langs", "OCR languages", "Tesseract codes for reading the indicia page, e.g. eng+pol.", "technical"],
  ["default_language", "When OCR is not sure", "Language assumed when the pages do not tell clearly (only while OCR reads the language). Marked as assumed; you can change it per comic.", "technical"],
  ["confirm_tag_delete", "Ask before deleting a tag", "Off (default): a tag is deleted at once, on the Tags page and with the × on a comic or series. On: the app asks first.", "technical"],
  ["sort_ignore_articles", "Ignore “The”, “A” and “An” when sorting", "“The Boys” stands under B in lists by name. The names shown do not change.", "technical"],
  ["watch_later_max_mb", "Size cap of one video (MB)", "A bigger video is refused before the download (when YouTube says its size) or stopped while it downloads. 0 = no cap. The free space of the library's disk is checked anyway.", "technical"],
  ["watch_later_style", "List style", "How the YouTube list looks unless a user picks another on the page (remembered in their browser).", "technical"],
  ["watch_later_prompt", "Default prompt of the AI summary", "What “Summarise with AI” asks for, before anyone edits it in the dialog. Empty = the built-in prompt (the most important points of the whole video, conclusions, numbers and steps).", "technical"],
  [null, "Install language", "The language of the folders the app writes for your own notes and files, of the tags the AI gives books and of the starting list of book types. Chosen in the setup wizard; it does not change, so one library never mixes two languages.", "technical", "install-language"],
];

/** One control over two stored settings: the setting that names the control -> the others it also sets. Computed from
 *  the stored values (settingsChoices.ts), so nothing is rewritten until the user picks something. */
export const ALSO: Record<string, string[]> = {
  description_language_mode: ["auto_ai_language"],
  watch_enabled: ["watch_force_polling"],
  write_comicinfo: ["comicinfo_convert"],
  auto_disk_cleanup: ["auto_tidy_folders"],
  ocr_enabled: ["detect_language_ocr"],
};

/** Extra search words of a setting, by its key (or its anchor when it has no key): the other words people use for it,
 *  in English and Polish (searched without diacritics, like the labels). They are matched like the label and the
 *  hint but rank between them. Keep them specific: a word that many unrelated settings share makes every common query
 *  list them all. */
export const KEYWORDS: Record<string, string> = {
  "set-preset": "automation automatic metadata preset profile new items automatyczne uzupełnianie metadane profil nowe pozycje",
  ai_providers: "llm language model artificial intelligence provider openai chatgpt claude gemini ollama lm studio openrouter local model sztuczna inteligencja dostawca dostawcy model językowy",
  web_search_external: "searxng brave internet web search wyszukiwarka internet wyszukiwanie w sieci",
  comicvine_api_key: "comic vine api key token metadata klucz api metadane",
  dump_accept_follow_up: "import inbox intake accept approve night hdd disks przyjmowanie akceptacja zatwierdzanie noc nocą dyski",
  cover_scale: "thumbnails grid tiles zoom miniatury okładki rozmiar wielkość siatka kafelki powiększenie",
  default_palette: "theme colour color scheme dark light appearance motyw kolory kolorystyka ciemny jasny paleta wygląd",
  sort_ignore_articles: "alphabetical order article name title kolejność alfabetyczna sortowanie rodzajnik przedimek",
  allow_spoilers: "previews inside pages gallery art style podglądy strony w środku galeria styl rysunku",
  trash_retention_days: "trash bin recycle deleted removed retention cleanup kosz usunięte usuwanie opróżnianie przechowywanie",
  extract_cache_mb: "cache buffer temporary ssd size limit space pamięć podręczna bufor tymczasowe rozmiar miejsce",

  metadata_order: "priority order comicvine first metadata kolejność priorytet metadane najpierw",
  cv_overwrite: "replace overwrite metadata nadpisywanie zastępowanie metadane",
  auto_ai_fill: "llm artificial intelligence automatic metadata description sztuczna inteligencja automatycznie opis metadane uzupełnianie",
  auto_ai_publishers: "publisher import llm artificial intelligence wydawca wydawnictwo przyjmowanie sztuczna inteligencja",
  ai_kind_vote: "dump kind book comic manga classify llm rodzaj książka komiks rozpoznawanie sztuczna inteligencja",
  auto_ai_run_check: "series run tpb omnibus volumes check llm seria wydanie tomy sprawdzanie sztuczna inteligencja",
  description_language_mode: "language translation descriptions publication tłumaczenie opisy w języku publikacji",
  auto_ai_language: "language translation descriptions język tłumaczenie opisy",
  comicvine_auto: "comic vine metadata automatic requests api metadane automatycznie zapytania",
  book_source: "ebook e-book epub novel metadata source książka powieść metadane źródło",
  audiobook_web_covers: "cover artwork picture itunes internet okładka obrazek audiobooki internet",
  isbn_lookup_auto: "isbn issn metadata open library google books bibliographic metadane biblioteka narodowa książki",
  google_books_api_key: "api key isbn token klucz api",
  cv_series_descriptions: "comic vine series description summary opis serii streszczenie metadane",
  track_new_volumes: "new releases volumes notifications nowe tomy nowości premiery powiadomienia",
  update_check: "update new version release github aktualizacja nowa wersja wydanie",
  article_fetch: "articles web page save read later download pictures artykuły strona zapisz przeczytaj później pobieranie obrazki",

  ai_ask_provider: "llm artificial intelligence choose pick provider sztuczna inteligencja dostawca wybór pytanie",
  ai_search_timeout: "timeout wait llm limit czas oczekiwania limit czasu",
  tag_cleanup_batch: "tags duplicates batch llm tagi duplikaty porządkowanie",
  web_search_daily: "limit quota budget internet llm limit dzienny budżet internet",
  web_search_job_shares: "quota budget percent jobs internet budżet procent zadania",
  series_descriptions_daily: "limit quota llm limit dzienny opisy serii",
  author_bios_daily: "biography authors writers llm biografie autorzy pisarze limit dzienny",
  mcp_enabled: "mcp model context protocol claude code codex lm studio assistant agent api klient asystent agent",
  "ai-usage": "cost price tokens billing money spending llm koszt cena ceny tokeny opłaty wydatki zużycie",

  comicvine_hourly_total: "comic vine rate limit throttle api quota requests limit zapytań przepustowość",
  comicvine_window_total: "comic vine rate limit throttle api quota requests limit zapytań przepustowość",

  write_sidecars: "sidecar json metadata file restore plik metadane odtwarzanie",
  write_comicinfo: "comicinfo xml embed cbz metadata komga kavita hdd zapis osadzanie metadane convert cbr cb7 rar 7z archive konwersja archiwum",
  fulltext_index: "full text search inside books epub pdf wyszukiwanie pełnotekstowe indeks w treści",

  watch_enabled: "watcher watch folders scan scanning monitoring new files import hdd sleep spin down obserwowanie folderów skanowanie nowe pliki wykrywanie usypianie dysków polling nfs smb cifs network share odpytywanie dysk sieciowy udział",
  watch_poll_seconds: "polling interval frequency scan watcher odpytywanie częstotliwość interwał skanowanie obserwowanie",
  watch_debounce_seconds: "debounce delay quiet watcher opóźnienie zwłoka obserwowanie",
  in_place_check_hours: "in place read only network share nfs smb fuse check schedule hours scan w miejscu tylko do odczytu udział sieciowy sprawdzanie harmonogram godziny skanowanie",
  unpack_zips: "zip archive extract unpack import rozpakowywanie archiwum przyjmowanie",
  max_upload_gb: "upload file size send limit wysyłanie przesyłanie rozmiar pliku",

  "set-reader_cache_path": "cache buffer temporary ssd hdd disk folder location sleep pamięć podręczna bufor tymczasowe dysk folder lokalizacja usypianie",
  cache_expire_days: "cache expire cleanup temporary pamięć podręczna bufor wygasanie czyszczenie tymczasowe",
  "set-thumbs_path": "thumbnails covers previews ssd disk folder location miniatury okładki podglądy dysk lokalizacja",
  auto_disk_cleanup: "cleanup junk empty folders maintenance sprzątanie porządki śmieci puste foldery konserwacja move organize tidy templates porządkowanie przenoszenie szablony",
  forget_missing_after_days: "missing files unmounted disk brakujące pliki odmontowany dysk zapominanie",

  ocr_enabled: "ocr text recognition scans indicia tesseract tekst ze skanów rozpoznawanie tekstu stopka redakcyjna language detection wykrywanie języka",
  ocr_langs: "ocr tesseract languages text recognition tekst ze skanów języki rozpoznawanie tekstu",
  default_language: "language fallback default ocr język domyślny",
  "install-language": "install language folders notes tags język instalacji język folderów foldery notatki tagi",

  extra_shop_suffixes: "shop suffixes e-book stores file names sklepy księgarnie końcówki nazw plików",
  extra_source_tags: "source tags release groups sites źródła grupy wydające strony",
  extra_scan_words: "scan words release skany słowa skanów wydania",
  extra_tag_markers: "markers comicinfo genres other tools znaczniki znaczniki narzędzi gatunki",
  extra_tag_stop_words: "stop words ignored tags noise słowa pomijane szum",
  extra_book_tags: "starter tags book genres subjects tagi startowe gatunki tematy książek",
  extra_publisher_aliases: "publisher aliases spellings names imprints aliasy wydawców pisownia nazwy wydawców imprinty",
  extra_non_publishers: "no publisher unknown placeholder self-published shop brak wydawcy nieznany samodzielnie sklep",
  extra_magazine_titles: "magazine titles periodicals journals newspapers specials bookazine magazyny gazety czasopisma tytuły prasa wydania specjalne",

  confirm_tag_delete: "tags confirm delete question tagi potwierdzenie usuwanie pytanie",
  email: "email e-mail smtp mail server send to kindle poczta serwer pocztowy wysyłanie",

  watch_later_download: "youtube yt-dlp video download watch later experimental wideo pobieranie do obejrzenia eksperymentalne",
  watch_later_quality: "youtube resolution 1080p full hd 4k quality rozdzielczość jakość",
  watch_later_max_mb: "youtube size limit cap megabytes rozmiar limit megabajty",
  watch_later_style: "youtube list grid style thumbnails lista siatka styl miniatury naukowy wideo",
  watch_later_prompt: "youtube ai summary prompt streszczenie podsumowanie polecenie",

  // other tabs
  trash_path: "trash bin deleted folder location kosz usunięte lokalizacja",
  corrections: "corrections review fix wrong values old rules undo korekty poprawki błędne wartości stare reguły cofnij",
  "library-move": "move migrate relocate another disk new folder copy library przenieś przenoszenie biblioteki migracja inny dysk nowy folder kopiowanie",
  "book-types": "book types categories genres rodzaje kategorie gatunki typy książek",
  "video-categories": "video courses categories training lessons kursy wideo kategorie szkolenia lekcje",
  "video-covers": "video thumbnails frame cover miniatury okładki klatka wideo kursy",
  podcasts: "podcast podcasts episodes shows extract audio podcasty odcinki audycje wyodrębnij dźwięk",
  whisper: "subtitles captions speech to text transcription srt video napisy transkrypcja mowa na tekst wideo",
  rename_files: "rename file names template zmiana nazw nazwy plików szablon",
  folder_template: "folder template path structure organize szablon folderów ścieżka struktura porządkowanie",
  folder_template_book: "folder template path structure organize series szablon folderów ścieżka cykl",
  folder_template_book_single: "folder template path structure organize szablon folderów ścieżka",
  file_template_comic: "file name template rename szablon nazwa pliku zmiana nazw",
  file_template_manga: "file name template rename szablon nazwa pliku zmiana nazw",
  issue_padding: "padding leading zeros digits issue number numeracja zera cyfry numer zeszytu",
  manga_publishers: "japanese publishers manga wydawcy japońskie",
  search_links: "links search engines websites shops linki wyszukiwarki strony sklepy",
  main_search_link: "search engine default missing volume wyszukiwarka domyślna brakujący tom",
  auto_backup_days: "backup database copy schedule kopia zapasowa baza danych harmonogram",
  backup_keep: "backup retention copies keep kopia zapasowa przechowywanie kopie",
  https: "https ssl tls certificate encryption port address certyfikat szyfrowanie adres port",
  cookie_secure: "https ssl reverse proxy cookie sign in login secure ciasteczko logowanie",
  trusted_proxies: "reverse proxy ip address caddy nginx traefik adres ip",
  allow_registration: "registration sign up accounts new users rejestracja zakładanie kont konta nowi użytkownicy",
  password: "password login sign in credentials account hasło logowanie zmiana hasła konto administratora",
};

function build(): SettingEntry[] {
  return ROWS.map(([key, label, hint, section, anchor]) => {
    const id = anchor ?? `set-${key}`;
    const e: SettingEntry = { key, label, hint, section, anchor: id };
    if (key && ALSO[key]) e.also = ALSO[key];
    const keywords = KEYWORDS[key ?? id];
    if (keywords) e.keywords = keywords;
    return e;
  });
}

export const SETTINGS: SettingEntry[] = build();

export const sectionOf = (id: string): Section | undefined => SECTIONS.find((s) => s.id === id);

/** The entry of ``key`` (the control's id and texts); throws when the registry lacks it. */
export function entry(key: string): SettingEntry {
  const hit = SETTINGS.find((e) => e.key === key);
  if (!hit) throw new Error(`settings registry: no ${key}`);
  return hit;
}

/** canonical JSON (object keys sorted), so {a, b} and {b, a} are the same value */
function canon(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canon).join(",")}]`;
  if (v && typeof v === "object")
    return `{${Object.keys(v as object)
      .sort()
      .map((k) => `${JSON.stringify(k)}:${canon((v as Record<string, unknown>)[k])}`)
      .join(",")}}`;
  return JSON.stringify(v ?? null);
}

/** The setting differs from its default (false when the server sent no default for it). */
export function isChanged(key: string, s: Partial<Settings>, defaults: Record<string, unknown> | undefined): boolean {
  if (!defaults || !(key in defaults)) return false;
  return canon((s as Record<string, unknown>)[key]) !== canon(defaults[key]);
}

/** The technical settings, in page order. */
export const TECHNICAL: SettingEntry[] = SETTINGS.filter((e) => e.section === "technical");

/** The groups of the Technical page: every technical setting (its key, or its anchor when it has none) once. */
export const TECHNICAL_GROUPS: { id: string; label: string; items: string[] }[] = [
  {
    id: "tech-fill",
    label: "Filling new items",
    items: ["metadata_order", "auto_ai_fill", "auto_ai_publishers", "auto_ai_run_check", "comicvine_auto", "cv_overwrite", "isbn_lookup_auto", "book_source", "auto_ai_language"],
  },
  { id: "tech-comicvine", label: "ComicVine", items: ["cv_series_descriptions", "track_new_volumes", "comicvine_hourly_total", "comicvine_window_total"] },
  { id: "tech-ai", label: "AI", items: ["ai_ask_provider", "ai_search_timeout", "web_search_job_shares", "tag_cleanup_batch"] },
  {
    id: "tech-files",
    label: "Files",
    items: ["write_sidecars", "unpack_zips", "watch_poll_seconds", "watch_debounce_seconds", "cache_expire_days", "forget_missing_after_days"],
  },
  { id: "tech-language", label: "Language and OCR", items: ["ocr_langs", "default_language", "install-language"] },
  { id: "tech-youtube", label: "YouTube", items: ["watch_later_max_mb", "watch_later_style", "watch_later_prompt"] },
  { id: "tech-other", label: "Other", items: ["confirm_tag_delete", "sort_ignore_articles"] },
];

/** The technical settings of a group that say something now. The language for an unknown publication is the language of
 *  the descriptions itself while one language is chosen on the Metadata page: it is not listed twice. */
export function technicalOf(items: string[], s: Partial<Settings>): SettingEntry[] {
  return items
    .filter((i) => i !== "auto_ai_language" || s.description_language_mode === "publication")
    .map((i) => TECHNICAL.find((e) => (e.key ?? e.anchor) === i))
    .filter((e) => e !== undefined);
}

/** The technical settings changed one by one. ``chosen``: the switches a choice of "Automatic filling of new items" set
 *  (settingsPresets.presetKeysInUse): they are that choice, not changes. */
export function changedTechnical(s: Partial<Settings>, chosen: readonly string[] = []): SettingEntry[] {
  return technicalOf(TECHNICAL_GROUPS.flatMap((g) => g.items), s).filter((e) => e.key && !chosen.includes(e.key) && isChanged(e.key, s, s.defaults));
}

/** lower case, no diacritics ("Wielkość okładek" -> "wielkosc okladek"), so "okladk" finds it */
export function fold(text: string): string {
  return text
    .normalize("NFD")
    .replace(/\p{M}/gu, "")
    .replace(/ł/g, "l")
    .replace(/Ł/g, "l")
    .toLowerCase();
}

export interface SearchHit {
  entry: SettingEntry;
  section: Section;
  /** where it opens: an Admin path with the control's anchor */
  href: string;
  /** every word is in the label */
  inLabel: boolean;
  /** how well it matched (higher first, see searchSettings) */
  score: number;
  /** a word of the query was found only in the hint */
  byHint?: boolean;
}

export function hrefOf(e: SettingEntry): string {
  const section = sectionOf(e.section);
  const path = section?.path ? `/admin/${section.path}` : "/admin";
  return `${path}#${e.anchor}`;
}

const wordsOf = (text: string) => text.split(/[^\p{L}\p{N}]+/u).filter(Boolean);

/** A query word is in a folded text when it starts a word of the text, never inside one ("ai" does not find
 *  "details", "port" not "import", "cover" not "discover" or "recover"); a word of 5+ letters also without its last
 *  letter (Polish endings change: "okladk" for "okładek"). */
export function matches(word: string, text: string): boolean {
  const stem = word.length > 4 ? word.slice(0, -1) : word;
  return wordsOf(text).some((w) => w.startsWith(stem));
}

/** Points of one query word in one entry: the best place it was found. A whole word of the label beats a whole
 *  extra search word, which beats a label word that only starts with it, then an extra word that does, the hint and
 *  last the section's name. 0 = not found. */
const WEIGHTS = { labelWord: 4, keywordWord: 3, label: 2, keyword: 1.5, hint: 1, section: 0.5 };

function wordScore(word: string, label: string, keywords: string, hint: string, section: string): number {
  const whole = (text: string) => wordsOf(text).includes(word);
  if (whole(label)) return WEIGHTS.labelWord;
  if (whole(keywords)) return WEIGHTS.keywordWord;
  if (matches(word, label)) return WEIGHTS.label;
  if (matches(word, keywords)) return WEIGHTS.keyword;
  if (matches(word, hint)) return WEIGHTS.hint;
  if (matches(word, section)) return WEIGHTS.section;
  return 0;
}

/** Settings whose label, extra search words (KEYWORDS), hint or section contain every word of ``query`` (English or
 *  Polish, any case, without diacritics). Ranked by the points of their words (label before extra words before hint
 *  before section, a whole word before a word that only starts with it); equal points: the technical settings last,
 *  else in the order of ROWS (what people look for most comes first). */
export function searchSettings(query: string, t: Translate, limit = 40): SearchHit[] {
  const words = fold(query).split(/\s+/).filter(Boolean);
  if (!words.length || words.join("").length < 2) return [];
  const hits: SearchHit[] = [];
  for (const e of SETTINGS) {
    const section = sectionOf(e.section)!;
    const label = fold(`${e.label} ${t(e.label)}`);
    const keywords = fold(e.keywords ?? "");
    const hint = fold(`${e.hint ?? ""} ${e.hint ? t(e.hint) : ""}`);
    const where = fold(`${section.label} ${t(section.label)}`);
    const points = words.map((w) => wordScore(w, label, keywords, hint, where));
    if (points.some((p) => p === 0)) continue;
    const score = points.reduce((a, b) => a + b, 0);
    // found only through a word its long hint mentions in passing ("cover" in "kept with the covers")
    const byHint = words.some((w) => !matches(w, label) && !matches(w, keywords) && !matches(w, where));
    hits.push({ entry: e, section, href: hrefOf(e), inLabel: words.every((w) => matches(w, label)), score, byHint });
  }
  // the hint is the last resort: when settings are found by their names, search words or sections, settings found
  // only through their hints are left out
  const named = hits.filter((h) => !h.byHint);
  const shown = named.length ? named : hits;
  // a technical setting comes after its equals; the sort is stable, so the order of ROWS stays
  const rank = (h: SearchHit) => (h.section.id === "technical" ? 1 : 0);
  return shown.sort((a, b) => b.score - a.score || rank(a) - rank(b)).slice(0, limit);
}

/** Anchors of earlier layouts of Admin -> Settings (links, bookmarks) -> the section or control that holds it now. A
 *  setting that got one control with another one leads to that control. */
export const OLD_ANCHORS: Record<string, string> = {
  sources: "auto-fill",
  "ai-details": "ai-more",
  comicvine: "catalogues",
  "comicvine-limits": "set-comicvine_hourly_total",
  dump: "set-dump_accept_follow_up",
  trash: "set-trash_retention_days",
  "reader-cache": "set-reader_cache_path",
  files: "in-files",
  watch: "new-files",
  cache: "disks",
  maintenance: "set-auto_disk_cleanup",
  ocr: "set-ocr_enabled",
  names: "words",
  "display-more": "set-confirm_tag_delete",
  "watch-later": "saving",
  "search-links": "search",
  ...Object.fromEntries(Object.entries(ALSO).flatMap(([keep, others]) => others.filter((k) => !ROWS.some((r) => r[0] === k)).map((k) => [`set-${k}`, `set-${keep}`]))),
};

/** Where an anchor leads: the Admin route of its page and the element's id (null: not a settings anchor). */
export function anchorTarget(hash: string): { path: string; id: string } | null {
  // a setting that had a second control ("set-<key>-tools", "set-<key>-libraries") has one now
  const raw = decodeURIComponent(hash.replace(/^#/, "")).replace(/^(set-\w+)-(tools|libraries)$/, "$1");
  if (!raw) return null;
  const id = OLD_ANCHORS[raw] ?? raw;
  const section = sectionOf(id) ?? sectionOf(SETTINGS.find((e) => e.anchor === id)?.section ?? "");
  return section ? { path: section.path, id } : null;
}
