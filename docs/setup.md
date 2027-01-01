# First-run setup

A fresh install (an empty data folder) opens a setup wizard instead of the app: open `http://<host>:8080` after
`docker compose up -d`. Until it is finished the app creates no libraries and no folders, and runs nothing in the
background: no scan, no ComicVine, no ISBN lookups, no audiobook covers, no AI. An install made before the wizard
existed (it has users or libraries) is marked as set up at its first start and works as before.

**Keep a fresh instance away from strangers until the wizard is finished.** The first visitor creates the administrator
account, and while the setup is pending its status (`GET /api/setup/status`) answers anyone. Start it on your home
network only (no port forwarding, no public reverse proxy), finish the wizard, then publish it if you want to.

The wizard asks **one question per screen**. Longer explanations are behind **More**. The progress bar shows the
section (Welcome, Account, Disks, Libraries, AI, Sources, Extras, First steps, Summary). Enter goes to the next screen; Back keeps every
answer. The answers are kept in the browser (`localStorage` key `rl-setup-draft`) while the wizard runs, never the
keys or passwords, so a reload or another tab continues where you were. Nothing is saved on the server before
**Finish**, except the administrator account (step 3), if used the ChatGPT sign-in, and a device key made on the
e-readers screen (it is shown once, so it is made at once).

Code: `backend/app/api/setup.py` (routes), `backend/app/services/setup.py` (checks, memory, Ollama, Finish),
`backend/app/setup_state.py` (pending or done), `frontend/src/pages/SetupWizard.tsx`, `frontend/src/setupFlow.ts`
(which screens apply), `frontend/src/components/WebSearchService.tsx` (the SearXNG / Brave block, also in Admin),
`backend/app/services/web_search_external.py` (the search services), `backend/app/services/samples.py` + `backend/app/samples/`
(the sample items), `frontend/src/components/Tour.tsx` + `frontend/src/tour.ts` (the in-app tour). Tests:
`backend/tests/test_setup_wizard.py`, `backend/tests/test_onboarding.py`, `frontend/scripts/test-tour.mjs`,
`backend/tests/test_web_search_external.py`, `frontend/scripts/test-setup-flow.mjs`.

## The questions, in order

Branches: a screen is shown only when an earlier answer needs it (marked "only if").

### Welcome

1. **Welcome + language** (English / Polski). The answer is also the install language (`install_language`, stored
   once at Finish, never changed): it names the folders the app writes for the user's own notes and files (`My
   notes/` or `Moje/`), picks the language of the AI's book tags, the starting list of book types (`book_types`, Admin → Libraries →
   Book types) and the default OCR languages. More: that the app
   organises and plays the user's own files and downloads no library content unless the experimental YouTube
   section is turned on further on (optional lookups fetch only metadata, covers and, on request, subtitles of video
   lessons); what the app does; that by itself it never edits, renames in
   place, converts or overwrites a file (it moves and catalogues; anything more only when the user asks); what the Dump is; that removing means the trash; and how to
   move from another RealLibrary (finish the setup, then Admin → System → Backups → upload the backup and restore it: it
   replaces the settings and libraries made here).
2. **Choose colours you like**: four palettes (Paper, Graphite, Sage, Dusk), each shown light | dark, applied to the
   page at once, plus the light / dark / system switch. Becomes the instance default `default_palette`; everyone can
   pick their own in Account (kept on their device).

### Account

3. **Create the administrator account** (username, password of at least 8 characters, repeated). If the account
   exists already (the wizard was left and reopened elsewhere) the screen asks to sign in instead. The account is made
   atomically: two browsers at once never make two administrators.
4. **May other people create accounts?** → `allow_registration` (default: `RC_ALLOW_REGISTRATION`, else no). Later:
   Admin → Users.

### Disks

5. **Where do you keep your files?** "Everything is on an SSD (or I am not sure)" or "The collection is on a hard
   drive, and I have an SSD for the cache". A warning appears when the data folder is on a network share (SQLite can
   break there). More: the disks the container sees (file system, SSD/HDD where Linux can tell, free space, network
   share, writable).
6. **Which disk holds the reader cache?** (only if hard drive + SSD) → `reader_cache_path`. Default: `RC_READER_CACHE_DIR`,
   else the data folder. Later: Admin → Files and disks.
7. **Which disk holds covers and page previews?** (only if hard drive + SSD) → `thumbs_path`. Default: `RC_THUMBS_DIR`,
   else the data folder. Later: Admin → Files and disks.
   A disk that is not listed is not mounted into the container: the screen shows a `volumes:` snippet and says to
   restart the container.

### Libraries

7a. **Should the app organise your files, or leave them exactly as they are?** → `Library.mode` of every library made
   now ("Organise them", `managed`, the default; or "Leave them in place", `in_place`). The screen lists first what an
   in-place library does without (`setupFlow.IN_PLACE_LOSSES`): no Dump into it, no uploads into it, no Tidy up
   folders, no renames by the template or Restore original name, no ComicInfo.xml writes, CBR to CBZ conversions or
   Replace file, Remove only hides an item (restorable from the trash page), no moving items to another library or
   moving the library folder by the app, no `.comicvine.json` sidecars (the database is the only copy: keep backups
   on), and notes, subtitles, found audiobook covers, variant covers and extracted podcast audio live in the data
   folder. Each library can be switched later in Admin → Libraries. With every library in place the Dump, trash and
   network-folder screens and the samples question are skipped: Finish makes no Dump and stores `<data>/trash` as
   the trash folder (only the app's own files, such as your notes' attachments, ever go there).
8. **Which kinds of files do you have?** Chips: Comics, Manga, Artbooks, Books, Audiobooks, Videos, Magazines,
   Podcasts (Comics, Manga and Books start ticked; Podcasts is an optional kind: never ticked by default, and an
   install without it shows nothing about podcasts; it can be added later in Admin → Libraries). If the
   collection folder (`RC_LIBRARY_DIR`) is inside the container instead of a mounted disk, a warning with a
   docker-compose `volumes:` snippet is shown.
9. **Where are your …?** one screen per chosen kind: the folder, prefilled as `RC_LIBRARY_DIR/<Kind>`; folders found
   under the collection whose names say a kind ("Komiksy", "ebooks", "Audiobooki", ...) are offered. Each folder is
   checked as you type: exists or will be created, writable (else a PUID/PGID hint naming the app's user), free space,
   SSD/HDD, network share, inside the container. Later: Admin → Libraries. In place (`check-path` with `mode`
   `in_place`): the folder must exist and be readable; it never has to be writable (a read-only folder or mount is
   fine), nothing is created in it and nothing is written to probe it.
9a. **Turn on Articles?** A yes/no question of its own (Articles is never one of the kinds above): a read-later
    section for web pages, saved from their address, with the bookmarklet or by dropping a Markdown or MHTML file into
    its inbox, and read in the app, as an EPUB, on an e-reader (OPDS, KOSync) or sent to a Kindle. No (the default):
    nothing is made; Admin → Libraries can add it later. Yes: an Articles library at `RC_LIBRARY_DIR/Articles`
    (always managed, also when the other libraries stay in place) with its inbox folder (`Inbox`, `Do zapisania` on a
    Polish install), and on the same screen the switch **Fetch saved pages and their pictures** → `article_fetch`
    (on by default: the server fetches a page and its pictures only when someone saves one). With every other library
    in place and Articles on, the trash question is asked (a deleted article goes to the trash).
9b. **Turn on the YouTube section? (experimental)** A yes/no question of its own, after Articles, with a warning: an
    administrator saves a YouTube video and the server downloads it with yt-dlp, which may be against YouTube's terms
    and, depending on the video and where you live, the law; the user is responsible. No (the default): nothing is
    made and nothing is ever downloaded; Admin → Libraries can add it later. Yes: a library named YouTube (kind
    `watch_later`) at `RC_LIBRARY_DIR/YouTube` (always managed), `watch_later_download` on, and on the same screen the list's
    default style (**Study** rows or the **Video** grid) → `watch_later_style`. With every other library in place and
    the YouTube section on, the trash question is asked.
10. **Where should the Dump be?** Default `RC_DUMP_DIR`, else `RC_LIBRARY_DIR/Dump`. A note when it is on another disk
    than the libraries (accepts would copy instead of move). The Dump's kind folders (Manga, Books, ...) are made;
    `Dump/Podcasts` only when Podcasts is ticked (or later, with the first podcast library).
11. **Where should the trash be?** → `trash_path`. Default `RC_TRASH_DIR`, else `RC_LIBRARY_DIR/_Trash`. It must be on
    the disk of a library (checked again by Finish). Later: Admin → Files and disks.
12. **Check network folders for changes regularly?** (only if a library folder is on a network share: NFS, SMB/CIFS,
    SSHFS, ...) → `watch_force_polling` (every `watch_poll_seconds`, 600). Later: Admin → Files and disks →
    New files.
13. **Read the files that are already there?** "Yes, start now" (a scan is queued when Finish ends the setup) or
    "Tonight (at 3:00)" (one scan at the first scheduler tick from the next 3:00 on; setting `_setup_scan_tonight`).
    Restarts, including a TLS restart, keep this choice. Startup catch-up and scheduled in-place checks wait for the
    scheduler to queue that scan. New uploads can still be processed separately.

### AI

14. **Should an AI help fill in the details?** No AI for now / an online service / my own AI at home. More: what is
    sent (file name, folder, page count, known metadata, optionally the cover). "No AI for now" also switches the
    automatic AI work off (filling new items, Dump publishers, the run check), so Admin → Metadata and AI shows a named choice
    ("Off" or "ISBN lookup only"); after adding a provider later, pick "AI only" or "AI + ComicVine" there.
    1.4: with an AI, the same screen asks when the AI checks what a Dump file is (`ai_kind_vote`: always, only for files
    that leave a doubt (default), only on a click, never); "No AI for now" stores "never".
    And, with an AI, the tick **Fill in what is missing in new items by itself** (ticked) → `auto_ai_fill`: the AI writes
    into the empty fields of new comics, manga and books without asking, one or more requests per new file. Unticked,
    the Dump publishers and the run check (proposals) stay on; Admin → Metadata and AI then shows "Custom".
15. **Which service?** (only if online) OpenAI, Anthropic (Claude), OpenRouter, Azure AI Foundry, ChatGPT subscription
    (experimental).
16. **Do you already have a local AI?** (only if at home) "I already have one" or "Create one for me".
17. **Connect …** (online, or "I already have one"): one block with the key (and the endpoint for Foundry, the address
    for a local server), where to get a key, **Test and list models**, the model picker (OpenRouter: searchable, with
    context length, USD per 1M tokens in/out, image input and the free models marked), what is sent and what it costs,
    and whether the provider can search the web:
    - OpenAI, Anthropic, ChatGPT: own web search (switched on and tested later in Admin → Metadata and AI).
    - OpenRouter: web search for any model through its "web" plugin, paid per search (also with free models).
    - Azure AI Foundry, local models: no web search of their own; the next screen offers SearXNG or Brave Search.
    Keys: OpenAI `platform.openai.com/api-keys`, Anthropic `console.anthropic.com` (API Keys), OpenRouter
    `openrouter.ai/keys` (add credits or use a free model), Azure portal → the Foundry / Azure OpenAI resource → Keys
    and Endpoint, the deployment name in the Foundry portal (`ai.azure.com`) → Deployments. ChatGPT: the existing
    "Sign in with ChatGPT" (paste the callback address). Local: Ollama (install from ollama.com, `ollama pull <model>`,
    port 11434, `OLLAMA_HOST=0.0.0.0` for access from the container, address `http://host.docker.internal:11434/v1`) or
    LM Studio (load a model, Developer tab → start the server, "Serve on Local Network", port 1234, address
    `http://host.docker.internal:1234/v1`).
18. **Which model should run here?** (only if "Create one for me", see below).
19. **Add Ollama next to RealLibrary** (only if "Create one for me"): a docker-compose service to copy, then
    `docker compose up -d`; the wizard checks the address every few seconds until Ollama answers. More: the same
    without Docker.
20. **Download the model** (only if "Create one for me"): the wizard asks Ollama to download the chosen model and
    shows its progress; then it is saved as a local provider.

21. **Should the AI search the web?** (only for a provider without its own search: Azure AI Foundry or a local model,
    also "Create one for me") No / SearXNG / Brave Search. More: what is sent (a short query the model writes, never the
    cover) and that searches count towards `web_search_daily`.
22. **Connect SearXNG / Brave Search** (only if one was chosen): one block with the address or the key, how many results
    go to the AI, and **Test** (`POST /api/setup/web-search/test`: an unsaved config, answers the sample result titles or
    the reason).
    - SearXNG: the docker-compose service (`docker.io/searxng/searxng:latest`, `./searxng:/etc/searxng`, no published
      port: the address is `http://searxng:8080` on the compose network) and `searxng/settings.yml`
      (`use_default_settings: true`, `server.secret_key`, `server.limiter: false`, `search.formats: [html, json]`).
      SearXNG answers 403 when `json` is not listed; the test says so and how to fix it.
    - Brave Search: sign up at api-dashboard.search.brave.com, the Search plan, a key under API Keys. The text names no
      price (prices change): Brave bills per search after its monthly free credits, asks for a card to prevent abuse,
      and its dashboard shows the current prices.

The provider is saved by Finish → `ai_providers` (one entry; native web search off until tested; with SearXNG or Brave
`web_search_mode: "external"` and the service in `web_search_external`). Later: Admin → Metadata and AI.

### Sources

23. **Use ComicVine for comics?** → `comicvine_auto`; with "yes" a key field and **Test** (`comicvine_api_key`; empty
    keeps `RC_COMICVINE_API_KEY`). Key: sign up at comicvine.gamespot.com, then comicvine.gamespot.com/api. Later:
    Admin → Metadata and AI.
24. **Look up books by ISBN?** → `isbn_lookup_auto` (the Polish National Library, Biblioteka Narodowa `data.bn.org.pl`,
    and Open Library, no key; also ISSN for magazines). Off unless you say yes here. Later: Admin → Metadata and AI.
25. **Use Google Books too?** with "yes" a key field and **Test** → `google_books_api_key` (Google Cloud console: a
    project, the Books API enabled, an API key). Later: the same place.
26. **Find covers for audiobooks online?** → `audiobook_web_covers` (a linked book, the iTunes Search catalogue, Open
    Library, Google Books with a key). Off unless you say yes here. More:
    video subtitles (Whisper) are set up later in Admin → Libraries.

### Extras

27. **Set up extras now?** Yes / Later. Later skips the screens below and changes none of their settings (the
    defaults, and the `RC_*` variables, stay).
28. **How do you open the app?** Plain http at home / the app's own certificate (HTTPS) / behind my reverse proxy.
    The own certificate: Finish makes a self-signed certificate for the address the wizard was opened with and
    `localhost` (`tls.self_signed`), switches HTTPS on and, under `python -m app.serve` (the image), restarts the app on
    the HTTPS port (8443); the wizard then sends the browser to the https address. The container must publish that port:
    choosing it shows the line for `docker-compose.yml` (the app cannot tell from the inside whether it is published). Reverse proxy → `cookie_secure`
    (the Secure cookie; its default is `RC_COOKIE_SECURE`). Plain http → `cookie_secure` off. Later: Admin → System → HTTPS.
    "Behind my reverse proxy" is accepted only when the wizard itself is open through the proxy's https address (the
    request is https, or carries `X-Forwarded-Proto: https` / `Forwarded: proto=https`): switched on over plain http,
    the browser would drop the Secure cookie and nobody could sign in. Admin → System refuses it the same way.
29. **Send books to a Kindle by e-mail?** with "yes" the SMTP server (host, security, port, user, password, sender) and a
    test e-mail (`POST /api/setup/smtp/test`, the unsaved server) → `send_smtp` (the password never comes back). Later:
    Admin → System → E-mail.
30. **Read on an e-reader or a reading app?** a device name and **Create key** (the existing `POST /api/keys`): the key
    is shown once with the OPDS address (`/opds/`), the KOReader Sync server (`/kosync`), the user name and the key to
    copy. Optional; later: My account → Reading apps.
31. **How often should the app back up its database?** `auto_backup_days` (0 = never) and `backup_keep`.
32. **Which languages are your comics in?** chips of the tesseract languages the image has (`tesseract --list-langs`;
    the image installs eng, pol, jpn) → `ocr_langs` (default `RC_OCR_LANGS`, else English plus the language of the
    welcome screen: `eng` or `eng+pol`; it follows a language change there until the user picks languages here).

### First steps

33. **Show you around after the setup?** Yes (the default) / No → Finish `tour`. Yes: the administrator's id is stored
    (`_tour_pending`), `/auth/status` answers `tour_pending: true` for that account, and the app starts a short tour when
    it opens (also after the move to HTTPS, which changes the address): Home, the libraries, search, an item's details
    and the reader, the Dump (upload or drop files there, or copy them into the Dump folder, which the tour names; an
    accept moves them into the right library), the admin panel, and the "?" button in the menu that starts it again
    (also in My account). Finishing or skipping it (Esc) calls `POST /api/auth/tour/done`; a step whose element is
    missing (no Dump for a user who is not an administrator, the closed menu on a phone: the menu button stands in) is
    skipped. Later: the "?" button.
34. **Add a few sample items?** (only if a ticked kind takes one: Comics, Books, Videos) No (the default) / Yes → Finish
    `samples`. Three small public-domain files ship with the app in `backend/app/samples/` (about 5.5 MB; sources and
    status in its `NOTICE.md`): *The Hole Book* (Peter Newell, 1908, PDF) → `<Comics>/Harper & Brothers/The Hole Book/`,
    *The Time Machine* (H. G. Wells, Standard Ebooks EPUB) → `<Books>/H. G. Wells/The Time Machine/`, *Workers Leaving the
    Lumière Factory* (1895, MP4) → `<Videos>/Film Pioneers/Early Cinema/1 - The Lumière Brothers/`. After the setup has
    ended, each is copied into the first library of its kind (a kind without a library is skipped), never over an
    existing file (the same bytes there count as present), and one `scan_paths` job reads the copies (also with
    "Tonight"). A folder that cannot be written (a read-only mount) is logged at WARNING and shown by the wizard before
    the app opens; the setup itself is done. No adds nothing.

### Summary

35. **Ready?** every answer grouped by section, each with **Change** (jumps to that screen; "Back to the summary"
    returns). **Finish** sends everything to `POST /api/setup/finish`, then the app opens.

Finish checks everything the admin panel checks before anything is made (the web search service, the HTTPS choice,
the SMTP server, backup numbers, OCR codes, the palette, the watch values, the AI providers, the cache disks):
absolute folders without unusable characters, no library inside another (or inside the Dump), the trash apart from all
of them and on a library's disk, writable folders, known kinds. Only then it creates the folders (the libraries, the
Dump with its kind folders, the trash; unticked kinds are not created) and marks the cache disks, and one database
commit stores the libraries, the settings (through the admin panel's own checks), the one-time start passes marked
done and the end of the setup together. A refused Finish (400) changes nothing: no setting, no library row, and the
folders it had made already are taken away again (only empty ones it made itself). One Finish runs at a time: a second
one sent meanwhile gets 409. The scan is queued at once, or ("tonight") at the first 3:00 after the Finish (one
finished at 3:20 waits for the next night). A retry after a failure updates the rows of a first try instead of adding
them twice; after the end every setup route but `GET /api/setup/status` answers 409.

## "Create one for me": the local AI configurations

RealLibrary runs in a container and never gets the Docker socket, so it cannot start containers itself. "Create" means:
the wizard measures the machine, proposes one of three fixed configurations, gives the docker-compose service for
Ollama (`ollama/ollama`, a named volume `ollama` for the models, no published port: RealLibrary reaches it as
`http://ollama:11434/v1` on the compose network), waits until it answers, and downloads the model through Ollama's own
API (`POST /api/pull`).

The measurement is of the machine RealLibrary runs on, which is where the new Ollama runs too: memory from
`/proc/meminfo`, capped by the container's cgroup limit when that is lower (`memory.max`, or `memory.limit_in_bytes`
on cgroup v1), the CPU count, and only as a hint whether `/dev/nvidia*` or `/dev/dri` is visible (inside a container
this cannot be certain).

The three configurations are fixed (`services/setup.py` `LOCAL_AI_CONFIGS`; tags as listed on ollama.com/library
when they were chosen). The largest one that fits is marked **Recommended**, the ones needing more memory **Not supported**:

| | Model (Ollama tag) | Download | Minimum memory | Good for | Limits | Reads covers |
|---|---|---|---|---|---|---|
| Small | `gemma3:4b` | 3.4 GB | 8 GB | File names, series and numbers, short descriptions | Slow on a CPU (often a minute or more per comic); more mistakes with unusual names; no web search | yes |
| Medium | `qwen2.5vl:7b` | 6.0 GB | 16 GB | Better at covers and strict JSON answers; a good default for a home server | Minutes per comic on a CPU without a graphics card; no web search | yes |
| Large | `gemma3:27b` | 17 GB | 32 GB | The best quality of the three | Very slow without a graphics card; needs a lot of memory; no web search | yes |

Below the Small minimum nothing is offered for creation; the screen offers instead the ChatGPT subscription
(experimental), an online service (OpenAI, Anthropic, OpenRouter, Azure AI Foundry), or a stronger computer of your own
(install Ollama or LM Studio there, open it to the network, pull a model, add its address with "I already have one").

## Settings the wizard writes

| Setting | Wizard screen | Default (environment) | Change later |
|---|---|---|---|
| `default_palette` | Choose colours | `paper` | Admin → Look and reading |
| `allow_registration` | May other people create accounts? | `RC_ALLOW_REGISTRATION` | Admin → Users |
| `reader_cache_path` | Reader cache disk | `RC_READER_CACHE_DIR`, else `<data>/cache` | Admin → Files and disks |
| `thumbs_path` | Covers disk | `RC_THUMBS_DIR`, else `<data>/cache` | Admin → Files and disks |
| libraries | Kinds + one folder screen each | `RC_LIBRARY_DIR/<Kind>` | Admin → Libraries |
| `Library.mode` | Organise or leave in place | `managed` | Admin → Libraries (per library) |
| the Dump | Dump (none when every library is in place) | `RC_DUMP_DIR`, else `RC_LIBRARY_DIR/Dump` | Admin → Libraries ("Add a Dump" when there is none) |
| `trash_path` | Trash (in place only: `<data>/trash`) | `RC_TRASH_DIR`, else `RC_LIBRARY_DIR/_Trash` | Admin → Files and disks |
| `watch_force_polling` | Network folders | off | Admin → Files and disks |
| the Articles library, `article_fetch` | Turn on Articles? (yes: the library with its inbox, and the fetch switch) | none; `article_fetch` on | Admin → Libraries |
| the YouTube library, `watch_later_download`, `watch_later_style` | Turn on the YouTube section? (experimental; yes: the library, downloads on, the list style) | none; downloads off | Admin → Libraries; the style: Admin → Technical settings |
| `ai_providers` | AI screens | none | Admin → Metadata and AI |
| `auto_ai_language` | the language of the wizard | `en` | Admin → Metadata and AI |
| `install_language` | the language of the wizard (stored once, never changed) | `en` | read only: Admin → Technical settings |
| `comicvine_auto`, `comicvine_api_key` | ComicVine | on, `RC_COMICVINE_API_KEY` | Admin → Metadata and AI |
| `isbn_lookup_auto` | Books by ISBN | off | Admin → Metadata and AI |
| `google_books_api_key` | Google Books | none | Admin → Metadata and AI |
| `audiobook_web_covers` | Audiobook covers | off | Admin → Metadata and AI |
| `web_search_external` | Should the AI search the web? + Connect | off | Admin → Metadata and AI → Web search for providers without their own |
| `cookie_secure` | Extras → HTTPS (reverse proxy: on, plain http: off) | `RC_COOKIE_SECURE` | Admin → System → HTTPS |
| `_https_enabled` + a certificate | Extras → HTTPS (the app's own certificate) | off | Admin → System → HTTPS |
| `send_smtp` | Extras → Send to Kindle | none | Admin → System → E-mail |
| `auto_backup_days`, `backup_keep` | Extras → Backups | 7, 10 | Admin → System → Backups |
| `ocr_langs` | Extras → OCR languages | `RC_OCR_LANGS`, else `eng` + the install language's code | Admin → Technical settings |
| `_tour_pending` | First steps → the tour | — | (internal; cleared when the tour ends) |
| `_setup_done` | Finish | — | (internal) |

Every setting is described in [settings.md](settings.md).

## API

All under `/api/setup`; every route but `status` and `account` needs the administrator's session; all but `status`
answer 409 once setup is done.

| Route | What |
|---|---|
| `GET /status` | `done`, `has_users`, the signed-in user, version, `prefills` (folders and defaults from `RC_*`; only for the signed-in administrator, else null), `local_ai_configs`, `default_palette` |
| `POST /account` | The first account (administrator), signed in at once; 409 when one exists |
| `GET /mounts` | Disks the container sees, the data folder (`sqlite_warning`), the collection folder, the app's uid/gid |
| `POST /check-path` | `{path, library_root}`: exists, writable, mount, file system, network, SSD/HDD, inside the container, same disk as the library root, folders under it that look like library kinds. `ok: false` with a `problem` for a relative path, an unusable character, a file instead of a folder, or a missing folder the app cannot create (no write access to the folder above it) |
| `GET /machine` | Memory (cgroup-capped), CPUs, GPU hint, the three configurations marked |
| `POST /ai/test` | `{kind, base_url, api_key}` of a provider not saved yet: its models (OpenRouter: with `details`) |
| `POST /web-search/test` | `{kind, url, api_key, max_results}` of a search service not saved yet: `{ok, error, count, titles}` |
| `POST /smtp/test` | `{smtp: {...}, to}`: a test e-mail through an SMTP server not saved yet |
| `GET /ollama/status?url=` | Does Ollama answer, its version and models |
| `POST /ollama/pull`, `GET /ollama/pull` | Download one of the three models; its progress (a download silent for 5 minutes ends as an error; another model while one downloads: 409) |
| `POST /finish` | Everything above, checked and saved; ends the setup. Phase 2 fields (each optional, missing = not asked): `web_search`, `https`, `smtp`, `backups`, `ocr_langs`, `articles` (`{enabled, fetch, path?}`: the Articles question; an
`article` entry in `libraries` is ignored), `watch_later` (`{enabled, style, path?}`: the experimental YouTube section's
question; a `watch_later` entry in `libraries` is ignored), `samples` and `tour` (both false when missing); the answer carries `https: {restarting, url}` for the own certificate and `samples: {added, present, skipped, errors, job_id}` (null without samples) |
