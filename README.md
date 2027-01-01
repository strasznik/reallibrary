<div align="center">

<img src="docs/images/logo.png" alt="RealLibrary logo: a sloth happily reading a comic" width="160" />

# RealLibrary

**Your comics, manga, books, magazines, audiobooks, video courses and podcasts, at home, on your own terms.**

A self-hosted library, reader and player for comics, manga, e-books, magazines, audiobooks, video courses and podcasts
(RealComics until 0.03). Built for a home NAS with spinning hard drives, made to read, listen and watch comfortably
on a tablet, and careful with every file you own.

[What's new](HISTORY.md) (the running version is in the app's footer) · [Administration and upgrades](docs/deployment.md) · [Roadmap](docs/ROADMAP.md) · Designed and built by **real**

</div>

---

> RealLibrary organises and plays files you already own; out of the box it downloads no library content (no comics,
> books, audio or video). Optional lookups you switch on or start yourself fetch metadata and covers, and for video
> lessons subtitles from YouTube when you ask. The optional Articles section saves a web page only when you save it:
> that one page and its pictures. One **experimental** section, *YouTube*, is off unless an administrator turns
> it on: it then downloads a YouTube video an administrator saves, with yt-dlp (check YouTube's terms and the law
> where you live; you are responsible for using it). See [Privacy and online services](#privacy-and-online-services)
> and the [Disclaimer](#disclaimer).

## Screenshots

<table>
  <tr>
    <td width="50%"><a href="docs/screenshots/home.jpg"><img src="docs/screenshots/home.jpg" alt="Home page: continue reading, reading now, listening now" /></a><br /><sub><b>Home.</b> Continue where you stopped, on any device.</sub></td>
    <td width="50%"><a href="docs/screenshots/comics.jpg"><img src="docs/screenshots/comics.jpg" alt="Comics library as a grid of series covers" /></a><br /><sub><b>A library.</b> Series with covers and counts; views by publisher or by file.</sub></td>
  </tr>
  <tr>
    <td><a href="docs/screenshots/comic-reader.jpg"><img src="docs/screenshots/comic-reader.jpg" alt="Comic reader showing a newspaper page of 1895" /></a><br /><sub><b>Comic reader.</b> Made for a tablet: fit modes, double pages, reading direction.</sub></td>
    <td><a href="docs/screenshots/dump.jpg"><img src="docs/screenshots/dump.jpg" alt="The Dump: new files with a proposal each" /></a><br /><sub><b>The Dump.</b> New files wait with a proposal; nothing moves until you accept.</sub></td>
  </tr>
  <tr>
    <td><a href="docs/screenshots/book.jpg"><img src="docs/screenshots/book.jpg" alt="Book page with shelves, files and the linked audiobook" /></a><br /><sub><b>A book.</b> Shelves, formats and attachments, and the audiobook that belongs to it.</sub></td>
    <td><a href="docs/screenshots/video-course.jpg"><img src="docs/screenshots/video-course.jpg" alt="Video course with player, chapters and watched lessons" /></a><br /><sub><b>Video course.</b> Chapters, lessons, watched marks, notes.</sub></td>
  </tr>
</table>

More: [books](docs/screenshots/books.jpg) · [e-book reader](docs/screenshots/ebook-reader.jpg) ·
[audiobook player](docs/screenshots/audiobook.jpg) · [dark theme](docs/screenshots/dark-theme.jpg) ·
[home on a phone](docs/screenshots/phone-home.jpg) · [reader on a phone](docs/screenshots/phone-reader.jpg)

The library in these screenshots is free to download: old comics, books, magazines, audiobooks and films that are in
the public domain in the United States and in the European Union. See [`demo/README.md`](demo/README.md).

## Why RealLibrary

Comic collections live in folders: CBZ and CBR files from many sources, named in many ways, often
on a NAS that should be allowed to sleep. Existing servers tend to either leave the mess as it is, or tidy
it up by renaming, converting and overwriting files on their own.

The same goes for e-books, magazines, audiobooks and video courses: folders of tracks and lessons, files in several
formats, names in every shape.

**The mission:** give every comic, book, audiobook and course a proper home, with good metadata, a great reader and
player and an honest picture of what you own, *without ever taking anything away from the collection*.

### Goals

- **One place for the whole collection.** American comics, manga, artbooks, e-books and magazines, single issues
  and big omnibuses, audiobooks and video courses, read, heard and watched on any device in the house.
- **Metadata you can trust.** What the files say comes first, ComicVine fills the gaps, and your own edits
  always win.
- **A reader that feels native on a tablet.** Fast page turns, right-to-left manga, webtoon scrolling and zoom;
  players for audiobooks and course lessons that remember where you stopped.
- **Know what you have.** Series coverage, missing issues, what a TPB collects, duplicates and file quality.
- **Quiet on the hardware.** The disks stay asleep unless there is real work to do.

## Principles

| | |
|---|---|
| **Your files stay yours** | Nothing is deleted, converted, renamed or overwritten for good without your consent. Removed files wait in the trash, renames can be undone, conversions and ComicVine overwrites are opt-in. |
| **You decide, the app proposes** | New files land in the Dump inbox. The app suggests where they belong; nothing moves until you accept. What the AI says about a file in the Dump is a suggestion too; in the library it may fill the empty fields of new items by itself, if you leave that on. |
| **Files first, ComicVine second** | ComicInfo.xml, file and folder names and the sidecar next to each comic are the source of truth. ComicVine adds descriptions, creators, tags and links. |
| **Disk access is a budget** | No periodic full scans, contents read only for new or changed files, reading served from an SSD cache. |
| **The library describes itself** | A small `.comicvine.json` sidecar next to every comic keeps its metadata, so a lost database is rebuilt from the files without a single API call. |
| **Or leave your files exactly as they are** | Any library (except Articles and YouTube, where the app writes the pages and videos you save) can be *in place*: the app only reads its folder (it may be read-only) and never creates, renames, moves or deletes anything there. See [How files are handled](#how-files-are-handled). |

## Features

**Organize**

- **Dump inbox.** Drop or upload files; the app proposes library, publisher, series, number, format and a
  destination folder. Edit, accept, and only then the file moves (keeping its original name by default). A file
  that is already in the library is held back and explained: identical bytes, the same original file (the library
  copy got metadata written into it, was converted or replaced since) or the same pages with other metadata.
  Keep the library copy, replace it, or keep both.
- **Back to the Dump.** An item filed into the wrong series goes back to the Dump from its page or the selection bar
  (a book with all its formats, versions and attachments), is analysed again and waits for your accept of a new
  proposal; reading progress, notes and the fields you set by hand stay with it.
- **Publisher names made one.** A shared list of several hundred publishers of comics, manga, books, magazines,
  audiobooks and courses turns their spellings into one name ("Marvel Comics", "Marvel Worldwide" → "Marvel") and keeps
  imprints apart; placeholders such as "Unknown" mean no publisher. Existing names change only when you approve it.
- **Libraries** of seven kinds, plus three optional ones: *comics*, *manga* (right to left), *artbooks* (PDFs, no
  ComicVine), *books* (EPUB, KEPUB, PDF, MOBI/AZW, FB2, DJVU, documents: metadata and cover from the file, an EPUB
  reader in the browser; one book can be several formats plus attachments such as an extras ZIP or an audiobook,
  shown as one book), *audiobooks*, *videos* (training courses), *magazines* and, if you add them, *podcasts*,
  *articles* (web pages saved to read later) and *YouTube* (experimental). Each library can be
  switched off (hidden, not scanned) and the sidebar order is yours to set.
- **Series grouping** by normalized name ("Night-Watch Vol1" and "Night watch Vol2" are one series), with
  *next to read*, renaming and publisher edits that stick.
- **Covers layout and saved views.** A library page shows its series, or every item as a cover without the series
  ("Covers"); tick one or several formats (issues, TPBs, omnibuses, ...), search, and sort by when the run began, by
  the item's own release year, by best match or by title. "Save this view" keeps the layout and these choices under a
  name ("Night Owl · TPB + Omnibus") as a chip at the top of the library, per user. A long press on a cover starts
  the selection (mark as read, merge series).
- **Bulk edit** of publisher, series, year, format, language, reading direction and tags.
- **Duplicates**: identical files, same pages (other metadata), same issue, similar cover, with a *best quality*
  hint (resolution and size per page). You choose what goes to the trash.
- **Trash** with restore under the same id and links, reading progress included.
- **Replace a file** with a better version and keep its progress and metadata.

**Metadata**

- **ComicInfo.xml, names, sidecars, ComicVine**, applied in that order; hand-edited fields are locked.
- **Formats:** issue, one-shot, TPB, omnibus, manga volume, book; the list of collected issues is read from the indicia page
  (PDF text or OCR).
- **Language detection** from metadata, names, publisher and, if needed, OCR of two pages.
- **Manual matching** with large cover previews next to your own cover, to check the small print.
- **AI assist** (optional): a local model (Ollama, LM Studio), Anthropic, OpenAI, Azure AI Foundry or OpenRouter
  suggests missing fields, which you confirm one by one. It can also fill the empty fields of new items by itself: the
  setup wizard asks, and Admin → Metadata and AI → *Automatic filling of new items* switches it.
  Several providers can be set up side by side (Admin → Metadata and AI), with your own keys.
- **ComicInfo.xml writing** into CBZ on request; CBR/CB7 → CBZ conversion only with your consent.

**Read**

- **Tablet reader:** single page, double page, vertical (webtoon); swipe, tap zones, pinch and double-tap zoom,
  fullscreen, right to left for manga, keyboard shortcuts (`?`). Installable as a PWA.
- **Reading state per user:** progress in percent, continue reading, start over, next up. An item left open on one
  device asks when you read on in it on another: go there, or stay.
- **Home shelves:** continue reading, *Finish these* (complete runs, one missing issue, ended series) and
  *Because you read*.
- **Page previews** (optional, Admin → Look and reading, "Allow spoilers"): three inside pages of each comic and of a
  series as a small gallery, to see the art style; built once and kept with the covers.
- **Reading lists** from ComicVine story arcs, in cover-date order, with the issues you are missing.
- **OPDS 1.2** catalog with page streaming for Panels, Chunky, KOReader and others (per-device keys).
- **Now reading API** for Home Assistant or an e-paper screen: what you read now, how far, and its cover
  ([docs/NOW_READING.md](docs/NOW_READING.md)).
- **AI clients (MCP)**, off by default: an AI app you run yourself (Claude Code, Codex CLI, LM Studio) searches
  your library and, with a key that allows changes, edits metadata, tags, lists and reading state for you; every
  change is logged ([docs/mcp.md](docs/mcp.md)).
- **Download** the original file.
- **EPUB copy of a PDF book** on your click: paragraphs, chapters and a table of contents, footnotes as end notes,
  pictures and the cover rebuilt from the PDF's text into a reflowing e-book, saved next to the PDF as the book's main
  file (the PDF stays as it is, among the book's files). Scans without a text layer are refused; an optional AI pass only marks
  headings and paragraphs.

**Audiobooks**

- **A library kind of its own:** a folder of tracks (MP3, M4A, M4B, OGG, Opus, FLAC, ...) or a single file is one
  audiobook. The playing order comes from an M3U playlist in the folder, else from the file names; "CD1" / "Disc 2"
  subfolders join their book. The cover is a picture in the folder, else the one embedded in the first track.
- **Player in the browser:** chapters (read from M4B files), 30-second skips, playback speed, a sleep timer, controls
  on the lock screen, and the listening position saved per user.
- **External players:** an M3U playlist with signed links opens the audiobook in VLC or another player on your
  network, without signing in, for a limited number of days.
- **Download to device** for listening without a connection (see [Reading offline](#reading-offline)).
- **Metadata you edit:** title, author, narrator, series and volume, year and description; a rescan never overwrites
  them. Optional cover lookup online (off by default, see [Privacy](#privacy-and-online-services)).
- **Intake through the Dump** (`Dump/Audiobooks`): nothing moves until you accept; parts of one audiobook in several
  folders can be merged into one, and split back.
- **Linked to the matching book:** suggested by title and author or asked of the AI, confirmed by you; the book's
  page offers "Listen to the audiobook", the audiobook's page "Read the book".
- **Home shelves:** listening now and recently added.

**Video courses**

- **A library kind of its own:** a course is a folder whose subfolders are its chapters and whose video files are its
  lessons; one loose video is a one-lesson course. Every other file is an attachment of its chapter or of the course.
- **Player in the browser:** subtitles, playback speed, keyboard shortcuts, full screen, controls on the lock screen,
  next lesson, the position saved per lesson and *watched* marks per user. Formats the browser cannot play (FLV,
  WMV, MPG, ...) open in VLC through an M3U playlist of the course or a chapter.
- **Subtitles:** SRT/VTT files next to a lesson, in a subtitles folder ("Subs") or in a language's folder ("English")
  are picked up; text subtitles inside the video files can be
  extracted; new ones are made only on request by a **Whisper server on your own network** (the app refuses public
  addresses). Optional and **experimental**: the author's subtitles from YouTube for lessons whose video you
  confirmed (subtitles only, never videos). Download all subtitles of a course as a ZIP.
- **Attachments and notes:** open, download, upload and move a course's files (ZIP attachments are listed without
  unpacking), and keep your own notes and files per course, chapter or lesson.
- **Titles, order and covers:** lesson titles without the clutter of file names, or your own; lessons by name, by file
  date or by hand (drag and drop); a cover from the course folder, a frame of the first lesson or one drawn from the
  title.
- **Categories** from your own list, with AI proposals you accept or reject; an AI-written course description on
  request; a link to a matching book.
- **Intake through the Dump** (`Dump/Videos`), and Home shelves for watching now and recently added.

**Podcasts**

- **An optional library kind:** offered in the setup wizard (not ticked) and in *Admin → Libraries*; an install
  without it shows nothing about podcasts. One folder is one podcast; its audio and video files are the episodes, and
  an audio and a video file of the same name are one episode with both. You put the files in yourself (the folder,
  `Dump/Podcasts`, or *Add episodes* on a podcast's page): the app downloads nothing and follows no feed.
- **Episodes in time order:** by the date in the file names or tags, else by episode number, else by name or file
  date; newest or oldest first, each user's own choice per podcast. The list shows each episode's length and date.
- **Players:** audio episodes in the audiobook player, video episodes in the video player (just listen if you like);
  the position and a *heard* mark per episode and per user, shared by an episode's audio and video, and a Home shelf
  for podcasts in progress. An M3U playlist opens a podcast in VLC or another player.
- **Extract the audio** of a video episode, or of every video of a podcast, on request: ffmpeg keeps the sound as it
  is (AAC, MP3, Opus, Vorbis, FLAC) or converts it to AAC, the result is checked (a sound track as long as the video)
  before it gets its name, and no file is ever replaced. Afterwards *Delete the video, keep the audio* moves the video
  to the trash, never on its own.
- **Title, host and description** you edit (a rescan never overwrites them); a cover from the folder, from the
  episodes' files or drawn from the title; trash and restore like everything else.

**Articles (read later)**

- **An optional section for web pages:** the setup wizard asks whether to turn it on, and *Admin → Libraries* can add
  it later. Three ways in: paste an address on the Articles page, press the **Save to RealLibrary** bookmarklet (My
  account) on the page you are reading, or drop a Markdown (`.md`) or MHTML (`.mhtml`, `.mht`) file into the
  library's `Inbox` folder.
- **What is kept:** one folder per article with the readable text as Markdown (pictures stored next to it, links kept),
  a record of where it came from, and the original (an MHTML copy of the page, or the file you dropped, unchanged).
- **The bookmarklet** opens a small RealLibrary window and hands it the page your browser shows, so pages behind a
  sign-in work too; nothing is saved until you press *Save* there.
- **Fetching only when you save:** for the address field the server fetches that one page and its pictures, never
  the links in it and never again later; *Fetch saved pages and their pictures* in Admin → Libraries switches every
  such request off. Only public web addresses are fetched.
- **Reading:** the list shows the title, the date and the site, newest first; read and unread per user, the place you
  stopped, notes, the original page in a sandboxed tab, *Download EPUB*, *Send to Kindle*, and e-readers through OPDS
  (`/opds/articles`) with KOSync / CrossPoint progress. Delete goes to the trash.

**YouTube (experimental, off by default)**

- **An optional section for YouTube videos you want to watch later**, with a clear warning: downloading from YouTube
  with a tool like yt-dlp may break YouTube's terms of service and, depending on the video and where you live, the
  law. It is off unless an administrator answers *yes* to the setup wizard's experimental question or adds a *YouTube*
  library in Admin → Libraries; *Download videos from YouTube* there switches it off again.
- **One video per address, only when an administrator saves it:** paste a `youtube.com` / `youtu.be` address on the
  YouTube page, or press the **Save to RealLibrary** bookmarklet on a YouTube video (the same button as for
  articles). Playlists, channels, feeds and other sites are refused; nothing is checked or downloaded again later.
- **What is kept:** one folder per video with the video (up to the quality you choose, 1080p by default; H.264 + AAC
  in MP4 where YouTube has it), its subtitles in the video's own language (the author's, else YouTube's automatic
  captions, never a machine translation), its thumbnail and a small record; a size cap and the free space are
  checked first. The download is a job you can follow and stop.
- **Watching:** a list in two styles (*Study*: the thumbnail beside the title, the address and the start of the
  description; *Video*: a grid of thumbnails), the app's video player with the subtitles, watched / not yet and the
  place you stopped per user, notes, the subtitle and video files to download, and *Summarise with AI*: the whole
  transcript summarised with a prompt you can edit first (needs an AI provider). Delete goes to the trash.
- **Needs** yt-dlp (in the image; it must be updated often, YouTube changes) with its JavaScript runtime (deno, in
  the image). An administrator may upload a cookies file of their own YouTube session for videos that need a
  sign-in: that is their account at risk.

**Magazines**

- **A library kind of its own** for issues of periodicals, read in the same readers as comics and books (PDF, EPUB,
  CBZ, ...), with covers and progress.
- **Filed by title, year and issue number** (`<Title>/<Year>/<Title> <NNN> (<YYYY-MM>)`); a name with only a cover
  date gives the month as the issue number; one issue in several formats is one item. Dates and numbers are read in
  twelve languages, with double issues, volumes, weeklies and seasons.
- **Specials and bookazines in a section of their own**, by topic, with their own count; they never look like missing
  issues.
- **Missing issues** per magazine, between the issues you own; a magazine that starts again at number 1 every year is
  ordered and counted year by year.
- **Intake through the Dump** (`Dump/Magazines`). Elsewhere in the Dump a list of known titles, your own additions and
  the magazines you already have tell an issue from a comic or a book; a name that only looks like an issue's asks you.
- **ISSN** read from an issue and edited by hand; with ISBN lookups switched on, it finds the magazine in the Polish
  National Library catalogue.

**Run**

- **Admin panel:** settings, libraries, naming templates, search links, users, jobs with progress and retry,
  statistics, diagnostics with logs, health checks and a disk-access counter.
- **HTTPS** with your own or a self-signed certificate, switched on in the panel.
- **Backups** of the database and settings, manual or automatic.
- **Accounts** with an admin; password reset over SSH.
- **Light and dark theme, English and Polish UI.**
- **Formats:** CBZ/ZIP, CBR/RAR (incl. RAR5), CB7/7Z, CBT/TAR, PDF, EPUB (images); e-books: EPUB, KEPUB, PDF,
  MOBI/AZW/AZW3/PRC/PDB, FB2/FB2.ZIP, DJVU, DOCX, ODT, RTF, TXT, HTML. A book's attachments: ZIP/RAR/7Z, PDF,
  pictures, audio. Audiobooks: MP3, M4A, M4B, AAC, OGG/OGA, Opus, FLAC, WAV, WMA, with M3U/M3U8 playlists. Video
  lessons: MP4, M4V, WebM, MKV, AVI, MOV, FLV, MPG/MPEG, VOB, WMV, TS/M2TS/MTS, 3GP (whatever the browser cannot play
  opens in VLC), audio-only lessons in MP3, M4A, AAC, OGG, Opus, FLAC or WAV; subtitles SRT and VTT. Podcast episodes:
  the audiobook audio types and the video lesson types. Which audio and video formats play in the page depends on the
  browser.

## Quick start

Save this as `docker-compose.yml` in an empty folder and run `docker compose up -d`:

```yaml
services:
  reallibrary:
    image: ghcr.io/strasznik/reallibrary:latest
    container_name: reallibrary
    user: "1000:1000"            # the user that owns your library folder (see `id`)
    environment:
      TZ: Etc/UTC                # your time zone, e.g. Europe/Berlin: the log, and what runs at night
    ports:
      - "8080:8080"
      - "8443:8443"              # HTTPS, once you switch it on
    volumes:
      - ./library:/library       # your files: Comics/, Books/, Dump/ ... are created inside
      - ./data:/data             # database, covers, reader cache: a disk of this computer (an SSD if you can)
    extra_hosts:
      - "host.docker.internal:host-gateway"   # an AI of your own on this computer (Ollama, LM Studio)
    stop_grace_period: 30s       # time to finish a write when the container stops
    restart: unless-stopped
```

Create the two folders first (`mkdir library data`), so they belong to you and not to root. Keep `data` off network
shares (NFS, SMB): the SQLite database can break there. The library may be on one. The image is published
for `linux/amd64` and `linux/arm64`; `latest` is the newest release, and every release also has its own tag
(`ghcr.io/strasznik/reallibrary:<version>`, the versions are in [HISTORY.md](HISTORY.md)). Update with
`docker compose pull && docker compose up -d`.

Or build it yourself from a clone of this repository (the `docker-compose.yml` here does that, and takes ports, folders
and the user from a `.env`):

```bash
docker compose up -d --build
```

The image contains RARLAB's `unrar` as the fallback for the few RAR archives the free tools cannot read. It is
freeware, not free software (see [License](#license)); for an image without it, build with
`docker compose build --build-arg WITH_UNRAR=0`.

Open `http://<host>:8080`. A setup wizard asks a few questions, one per screen: language and colours, the
administrator account, where your files are (SSD or hard drive + SSD cache), which kinds of files you have and their
folders, the Dump and the trash, an optional AI (an online service, your ChatGPT plan (experimental), or your own
Ollama / LM Studio, which it can also help you create), and the optional metadata sources (ComicVine, ISBN lookups in the
Polish National Library and Open Library, Google Books, audiobook covers; all of them off until you switch them on), and at the
end whether to show you around (a short in-app tour) and whether to add three small public-domain sample items (a comic,
an e-book and a silent film that ship with the app; their sources are in `backend/app/samples/NOTICE.md`). Nothing is created and nothing runs in the background before you press Finish. Every answer
is explained in [docs/setup.md](docs/setup.md) and can be changed later in the admin panel, except the language
of the first screen as the *install language*: it names the folders the app writes into your library for your own
notes and files (`My notes/` in English, `Moje/` in Polish) and sets the language of the tags the AI gives books, so it
stays as chosen (the app's own language and the language of AI descriptions can still be switched any time).

The first visitor of a fresh instance creates the administrator: keep it on your home network (no port forwarding,
no public proxy) until the wizard is finished. See [Security notes](#security-notes).

A `.env` file is optional (Docker Compose 2.24 or newer reads the compose file without it). Copy `.env.example` to
`.env` to set the host folders (`LIBRARY_PATH`, `DATA_PATH`), the user the container runs as (`PUID`/`PGID`, so it may
write to your folders), the ports, and the folders the wizard starts from (`RC_DUMP_DIR`, `RC_TRASH_DIR`, ...).

### Library layout

The wizard proposes one folder per kind under the collection folder (`/library` in the container, `LIBRARY_PATH` on
the host); you can point each one anywhere else on a mounted disk:

```
library/
├── Comics/            # kind: comic
│   └── Some Publisher/Some Series/Some Series 001 (2018) (Digital).cbz
│                     └── ...cbz.comicvine.json   (sidecar written by the app)
├── Manga/             # kind: manga (right to left)
├── Artbooks/          # kind: artbook
├── Books/             # kind: book: e-books, filed by author, plus the files that go with a book
├── Audiobooks/        # kind: audiobook: a folder of tracks or one file per audiobook
├── Videos/            # kind: video: training courses, a folder per course
├── Magazines/         # kind: magazine: issues by title and year
├── Podcasts/          # kind: podcast (optional): a folder per podcast, its audio and video files the episodes
├── Dump/              # inbox; Dump/Manga/, Dump/Books/, Dump/Audiobooks/, ... mark the kind of what is inside
│                     #   (Dump/Podcasts/ only while a podcast library exists)
└── _Trash/            # removed files; kept until you delete them (optional auto-delete after N days)
```

Only the kinds you tick are created. More libraries can be added in *Admin → Libraries*. Every path must be inside a
mounted volume (the wizard warns when a folder is only inside the container). The Dump and the trash can also live next
to the library instead of inside it; the trash must be on the same disk as a library.

### How files are handled

Each library has a mode, chosen in the setup wizard for the libraries it makes and changeable per library in
*Admin → Libraries*:

- **Organised by the app** (the default): new files arrive through the Dump and are filed into tidy folders, removed
  files go to the trash, metadata is kept in a `.comicvine.json` sidecar next to each comic (and optionally in
  `ComicInfo.xml`), and your notes, subtitles and found covers are written next to the files.
- **Left in place**: the folder is only read. Nothing in it is created, renamed, moved, rewritten or deleted, whatever
  the other settings say; the folder may be read-only. What the app keeps (metadata, reading progress, your notes and
  their files, video subtitles, audiobook covers found online, variant covers, audio extracted from podcast videos)
  lives in the database and the data folder, so keep backups on and copy `data/own` and `data/extras` too: a backup
  holds the notes and subtitles, not the other files ([Backups](#backups)). **Remove** only hides an item (restore it from the
  trash page), duplicates are reported and hidden, never moved. Not available there: the Dump as a target, uploads,
  Tidy up folders, renames and Restore original name, ComicInfo.xml writes, CBR to CBZ conversion, Replace file,
  moving items to another library and moving the library folder by the app. Changes made outside the app are noticed
  by change events where the file system delivers them; on network shares and FUSE mounts by a light listing (names,
  sizes and dates only) every few hours and at night; *Scan now* checks a library at once. Files renamed or moved
  outside the app keep their reading progress.

## NAS and hard drives

- **No periodic full scans.** *Admin → Files and disks → Noticing new files*: with *At once* the kernel (inotify)
  reports changes, and they are processed after the folder has been quiet for 30 s; with *Only when I scan* use
  **Scan for changes**. Network shares (SMB/NFS) do not deliver events: choose *By checking the folders*.
  The one exception: an in-place library on a network
  share or a FUSE mount is checked with a stat-only listing every few hours and at night (*Admin → Libraries*).
- **Scans only `stat` files.** File contents are read only for new or changed files, and then only the archive
  listing, `ComicInfo.xml`, the cover and 2 MiB for a quick hash. Full hashes are computed only for
  duplicate candidates and new Dump files. The "same pages" fingerprint comes from the archive listing already
  read (page sizes and CRC-32), never from decompressing pages.
- **Reading is served from the cache.** When a comic is opened, it is extracted once into `DATA_PATH/cache`, so
  the HDDs can spin down while you read. Keep `DATA_PATH` on an SSD if possible.
- Sidecars are rewritten only when their content changes.
- Files moved or renamed outside the app are recognised by hash, so reading progress survives.
- **Moving a library to another disk** (*Admin → Libraries → Move to another folder / disk*): the app copies it
  with verification and switches over, or checks a copy you made yourself; the old copy stays until you remove it.
  See [docs/MOVING.md](docs/MOVING.md).

## Privacy and online services

RealLibrary has **no telemetry**: it never reports anything about you, your library or its use to the authors or
anyone else. It works fully offline. Everything that talks to a service outside your network is optional, off or
empty until you set it up, and uses **your own account and keys where the service needs one**, with one exception:
the daily check for a new version (first row below) is on by default, sends nothing about your install and has its own
switch. You are responsible for
following the terms of each service you switch on. What each feature sends:

| Feature | Service | What is sent | When, and how to switch it off |
|---|---|---|---|
| New version notice (**on by default**) | GitHub's public API (`api.github.com`), for this repository | One anonymous request a day for the list of version tags, with a fixed User-Agent ("RealLibrary update check"): no version, no install id, no data of yours; GitHub sees your server's IP address | Admin → System → New versions → "Tell me when a new version is out" (`update_check`); off: never asked. Offline it stays quiet |
| Comic metadata, story arcs, new manga volumes | [ComicVine](https://comicvine.gamespot.com/api/) API (your API key) | Series and issue searches, ids, your key. Requests are throttled well below ComicVine's limits. A Dump file that looks like a book is searched by its name too, to check it is no comic | Only with a key. Automatic use (scans, Dump proposals, background checks) has one switch, "Use ComicVine automatically" (`comicvine_auto`); with it off only your own clicks ask |
| [Series catalogue plugins](docs/series-plugins.md) | A service configured by the operator | Series name, formats, year hints and ranges to check. A plugin may forward queries to its catalogue | Off by default. Only when an administrator clicks the plugin on a comic or manga series |
| ComicVine match dialog | ComicVine's image server | Your **browser** loads the cover thumbnails of the candidates | Only while you open the dialog |
| Books and comics by ISBN, magazines by ISSN | [Open Library](https://openlibrary.org) (+ `covers.openlibrary.org`), the Polish National Library (`data.bn.org.pl`), Google Books (only with your API key) | ISBNs (ISSNs for magazines); every Dump file with an ISBN, whose catalogue category tells a book from a comic | Automatic lookup off by default ("Look up books by ISBN online", `isbn_lookup_auto`); with it off only "Fetch by ISBN" ("Fetch by ISSN") on an item's page asks; Google Books only with a key |
| Covers found by the ISBN lookup | The image host a catalogue answer names (e.g. Open Library covers, Google's book images) | A plain image download, nothing of yours | Only when a lookup above finds a cover for an item without one |
| Audiobook covers | iTunes Search (`itunes.apple.com`) and the Apple image host its answer names, Open Library, Google Books (with your key) | Audiobook title and author | Automatic search off by default ("Find covers of audiobooks online", `audiobook_web_covers`); with it off only "Find a cover online" asks |
| AI assist | The providers you add: OpenAI, Anthropic, Azure AI Foundry, OpenRouter, or a local Ollama / LM Studio | File names, metadata and text read from the files where a feature needs it, and the cover image if "Send the cover image" is on for that provider | Only with a provider set up. With "Automatic filling of new items" on (the setup wizard asks; it is on unless you say no) every new comic, manga and book is sent by itself, one or more requests each, which a paid service charges for: switch it off in Admin → Metadata and AI. Whether the AI is asked what a Dump file is: "AI checks what a Dump file is" (`ai_kind_vote`) |
| EPUB copy: "Improve the structure with AI" | The AI providers you add (as above) | Short excerpts of the book's text (the start and the end of each paragraph and heading), to mark headings and paragraphs | Only when you tick it for one EPUB copy |
| ChatGPT plan sign-in (**experimental**) | OpenAI (`auth.openai.com`, `api.openai.com`), with your own ChatGPT account | As for AI assist. Never verified against a real account: it may not work, and whether it is allowed is between you and OpenAI | Only after you sign in; sign out to stop |
| Local AI models | Your own Ollama server; when you press "Download" in the setup wizard, that server fetches the model from Ollama's registry | The model name | Only on that click |
| AI web search | The provider's own search, or a search service you set up (Brave Search with your key, or your own SearXNG) | Search queries the AI writes | Off until switched on for a provider (or a search service is set up) in the AI settings |
| AI prices | The public Azure Retail Prices API (`prices.azure.com`) | Only a price list request, no data of yours | Only when you look up or refresh Azure prices |
| Video subtitles | A Whisper server on your own network (the app refuses public addresses) | The sound of the lessons you choose | Only with a server address set |
| Subtitles from YouTube (**experimental**) | YouTube, through [yt-dlp](https://github.com/yt-dlp/yt-dlp); your **browser** loads the thumbnails of the hits from `i.ytimg.com` | Lesson titles as searches; it downloads **subtitles only**, never videos. Check that this is allowed where you live and under YouTube's terms | Only when you press "Find on YouTube" |
| Send to Kindle | Your own mail server (SMTP) | The book or article file, to your Kindle address | Only with a mail server set up and only when you send |
| YouTube section (**experimental**, off by default) | YouTube, through [yt-dlp](https://github.com/yt-dlp/yt-dlp) (its JavaScript runtime, deno, runs YouTube's player code locally) | The video's address; with an uploaded cookies file, that YouTube session | Only when an administrator saves a video (the address field, the bookmarklet's Save) or presses *Retry*. It **downloads the video**: this may be against YouTube's terms and, depending on the video and where you live, the law; check both, you are responsible. Off with *Download videos from YouTube* |
| Saved articles | The site of the page you save, and the hosts of its pictures (public addresses only) | A plain request for that page and its pictures, without your cookies or sign-in, with a User-Agent naming the app ("RealLibrary article saver"); nothing about you or the install | Only when you save a page (the address field or the bookmarklet's Save); never again later, never its links. Off with *Fetch saved pages and their pictures* (the bookmarklet then keeps only what your browser sent) |
| AI clients (MCP, **off by default**) | Whatever AI app you connect yourself (Claude Code, Codex CLI, LM Studio ...) and the AI service that app uses | The server sends nothing out: your AI app asks, and gets library data back (titles, series, descriptions, tags, people, file names, reading state, lists); that app passes it on to its AI service. With a key that allows changes the AI can also edit metadata, tags, lists and reading state (every change is logged). Text from your items and articles can contain instructions meant for the AI ([docs/mcp.md](docs/mcp.md)) | Only when an administrator switches on "AI clients (MCP)" (`mcp_enabled`) and a user makes a key in Account; revoke the key or switch it off to stop it |
| "Search on ..." links | Only the sites you configure (default ComicVine and AniList) | Nothing by the server: they are plain links your browser opens | Edit or remove them in *Admin → Look and reading → Search links* |
| API documentation (`/api/docs`, admins only) | `cdn.jsdelivr.net` (Swagger UI, one fixed version checked by its hash) | Your **browser** loads the page's scripts and styles | Only when an admin opens that page |

ComicVine, the catalogues and the cover searches get a User-Agent with the app's name and version (the catalogues
also this repository's address); no personal data.
The Docker image build downloads `kepubify` from GitHub (see [Third-party software](#third-party-software-in-the-docker-image)).

Problems with an external service (refused key, rate limit, outage) show as an alert for admins and in Admin →
Diagnostics.

## Disclaimer

RealLibrary is an application for collecting, organising and reading or playing **your own private files**. It does
not support piracy: it does not provide, search for, link to or download any comics, books, audio, video or other
copyrighted or illegal content, and it has no integration with any site that does. The only things it fetches are
metadata, covers, on request subtitles of your video lessons, and the one web page (with its pictures) you save as an
article (see [Privacy and online services](#privacy-and-online-services)). The one exception is the **experimental**
YouTube section, off by default: when an administrator turns it on, it downloads the YouTube videos an
administrator saves. Whether that is allowed depends on YouTube's terms, the video's licence and the law where you
live; the person who turns it on is responsible for it. You are responsible for the files you put into your library
and for having the right to keep and use them.

## File names from other sources

People collect files from many places, and file names come in many shapes. RealLibrary recognises common naming
shapes so it can propose a clean title, author, series and number: scanner-group and release tags in brackets, site
and shop tags, and the long names of shadow-library downloads (Anna's Archive, libgen, Z-Library style names). It only
**reads and tidies the names of files you already have**. It never searches for, links to or downloads any book,
comic or other content from such sites, and it has no integration with any of them (the only web page it ever fetches
is one you save yourself as an article; the experimental YouTube section talks to YouTube only).

## Security notes

- **Set up before exposing.** The first visitor of a fresh instance creates the administrator account. Keep a new
  instance on your home network (no port forwarding, no public reverse proxy) until the setup wizard is finished.
- After that, registration is closed unless you open it (Admin → Users).
- If you publish the app outside your home network, put it behind HTTPS (its own certificate or a reverse proxy, see
  [HTTPS](#https)) and keep it up to date.
- **Keys are stored in the database.** API keys and passwords you enter (ComicVine, Google Books, AI providers, web
  search, SMTP) are kept in the SQLite database in the data folder and are never sent back to the browser. Backups are
  copies of that database, so they contain them too: protect the data folder and the backups.
- Device keys (OPDS, KOReader sync, "now reading") are stored hashed and shown once; revoke a lost device in
  Account → Reading apps.

## Configuration

All variables are documented in [`.env.example`](.env.example). Values marked *default* can later be changed in
the admin panel (stored in the database).

## Backups

*Admin → System → Backups* creates a ZIP with a consistent SQLite snapshot plus `settings.json`. Automatic backups default
to every 7 days, keeping the last 10. Restoring first creates a safety backup of the current state. Backups are a
copy of the database: they contain every API key you entered (ComicVine, Google Books, AI providers, web search, the
mail server password), password hashes and device key hashes, so store them as privately as the data folder. Comic
files are not part of the backup, and the sidecars next to them hold the metadata.

The ZIP also holds the texts the app keeps in the data folder because their library is left in place: your notes and the
subtitles made for video courses. A restore writes back the ones that are missing and never replaces a file. Not in it are
the pictures and files you added to such notes (`data/own`) and the variant covers, covers found online and extracted
audio of such libraries (`data/extras`): copy these two folders yourself. In libraries organised by the app all of this
lies next to your files.

## Reading offline

*Download to browser* on a comic stores it in that browser (phone, tablet, laptop) and the reader then takes the
pages from there: nothing is extracted on the server, and it reads without a connection. *Downloaded* in the menu
lists what is stored. Pages read offline are sent to the server when it is reachable again; if you read further
on another device in the meantime, the newer progress wins. What is stored also opens, after a few seconds, when the
network is there but the server does not answer. No extra app is needed: it is the same web app, also when added to
the home screen.

Audiobooks work the same way: *Download to device* on an audiobook stores its tracks and cover in the browser, and
the player then plays them from there, also without a connection. The listening position is kept on the device and
sent to the server when it is reachable again. *Downloaded* shows the space they take. Video courses are not stored
offline.

Opening the app itself with no network needs HTTPS with a certificate the device trusts (browsers run the
service worker that keeps the app's files only over HTTPS). Over plain HTTP the downloads still work while the
app is open. Browsers may clear stored data when the device runs out of space; the app asks for persistent
storage, which Chrome usually grants and Safari decides by itself.

## HTTPS

*Admin → System → HTTPS*: upload a certificate (PEM with its chain, e.g. `fullchain.pem` + `privkey.pem`) or create a
self-signed one for the addresses you use, then turn HTTPS on. The app restarts and serves HTTPS on container
port 8443; port 8080 redirects there. Publish both ports and tell the app the public HTTPS port:

```yaml
    ports: ["8080:8080", "8443:8443"]
    environment:
      RC_PUBLIC_HTTP_PORT: 8080
      RC_PUBLIC_HTTPS_PORT: 8443
```

Inside the container the app always listens on 8080 (HTTP) and 8443 (HTTPS). `RC_HTTP_PORT` / `RC_HTTPS_PORT`
are treated as host port names (as in a `.env` with `"${RC_HTTPS_PORT}:8443"`): they never change the listening
ports, and `RC_HTTPS_PORT` stands in for `RC_PUBLIC_HTTPS_PORT` when that is not set. Only change the listening
ports with `RC_HTTP_LISTEN_PORT` / `RC_HTTPS_LISTEN_PORT`, and then publish those container ports instead.

Locked out (wrong certificate, expired one)? `docker exec reallibrary python -m app.manage https off && docker
restart reallibrary`. Behind a reverse proxy that terminates TLS, leave this off and switch on "behind an HTTPS reverse
proxy" (Admin → System → HTTPS, or `RC_COOKIE_SECURE=true`) while you use the app through the proxy's https address: over plain
http the browser drops the Secure cookie and nobody can sign in.

## Forgotten password

Over SSH on the server, inside the running container (the library and reading progress are not touched;
the account is signed out everywhere). All server commands, with logs, updates and backups, are in
[`docs/SERVER.md`](docs/SERVER.md).

```bash
docker exec reallibrary python -m app.manage users                      # list accounts
docker exec -it reallibrary python -m app.manage set-password <user>    # asks twice, hidden
docker exec reallibrary python -m app.manage make-admin <user>
docker exec reallibrary python -m app.manage https status          # or: https off
```

## Development

```bash
# backend (Python 3.13), from the root of the repository
cd backend
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -r requirements.txt pytest
.venv/bin/python ../scripts/make_sample_library.py /tmp/rc/library   # fake library for testing
RC_DATA_DIR=/tmp/rc/data RC_LIBRARY_DIR=/tmp/rc/library .venv/bin/uvicorn app.main:app --port 8765 --reload
.venv/bin/python -m pytest

# frontend (Node 22.18 or later), from the root of the repository, in a second terminal
cd frontend
npm install
npm run dev            # http://localhost:5173, proxies /api to :8765
npm run build          # type-check + production build
npm run i18n:check     # every text of the interface has a Polish translation
```

An empty `RC_DATA_DIR` starts the setup wizard (nothing is created or scanned before its Finish). For the dev
instance above, open it in the browser (`http://localhost:5173` or `:8765`), create the administrator you will pass
as `RC_USER` / `RC_PASS`, keep the folders it proposes under `/tmp/rc/library` (at least Comics and Manga ticked, the
Dump at `/tmp/rc/library/Dump`) and answer "Yes, start now" when asked about the files already there. The checks below expect that set-up instance (they sign in
with that account, and look for the Comics, Manga and Dump libraries).

End-to-end checks against a running dev instance with the sample library (never against a real library —
they upload, edit, trash and restore files):

```bash
backend/.venv/bin/python scripts/smoke_api.py     # walks the whole API (after the setup wizard, see above)
backend/.venv/bin/python scripts/ui_smoke.py      # Playwright: every page at tablet/phone sizes + screenshots
```

`ui_smoke.py` needs Playwright: `uv pip install --python backend/.venv/bin/python playwright` and
`backend/.venv/bin/playwright install chromium`. Both scripts read `RC_URL`, `RC_USER`, `RC_PASS`.

API docs (OpenAPI) are served at `/api/docs`.

## Project documents

- [`HISTORY.md`](HISTORY.md): what changed in each version.
- [`docs/ROADMAP.md`](docs/ROADMAP.md): ideas and candidates for next versions.
- [`docs/SERVER.md`](docs/SERVER.md): server commands over SSH (password reset, admin rights, HTTPS lockout,
  logs, updates, backups).
- [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md): architecture, product rules, gotchas and conventions for
  contributors; *Contributing data* explains how to add shops, release groups, tags and other names to the shipped
  lists in `backend/app/data/`.
- [`docs/settings.md`](docs/settings.md) and [`docs/setup.md`](docs/setup.md): every setting, and the first-run
  wizard.
- [`docs/MOVING.md`](docs/MOVING.md): moving a library to another folder or disk.
- [`docs/mcp.md`](docs/mcp.md): connecting an AI client (Claude Code, Codex CLI, LM Studio) through MCP.
- [`demo/README.md`](demo/README.md): the demo library of the screenshots (public-domain works) and the script that
  fetches it.
- [`CLAUDE.md`](CLAUDE.md): a short guide for AI coding agents working on this repository.

## License

Copyright (C) 2026 real

RealLibrary is free software: you can redistribute it and/or modify it under the terms of the GNU General Public
License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later
version (**GPL-3.0-or-later**). It is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; see
[`LICENSE`](LICENSE) for the full text.

The logo and the screenshots of the app's own interface are part of the project under the same licence; the demo
works shown in the screenshots are public-domain items listed in [`demo/README.md`](demo/README.md).

GPL-3.0-or-later was chosen because the backend imports GPL-licensed Python libraries in-process (for example
`mutagen` and `pillow-jxl-plugin`); every Python dependency is pinned in `backend/requirements.txt` and the frontend
ones in `frontend/package-lock.json`, each under its own licence.

### Third-party software in the Docker image

The `Dockerfile` adds these programs at build time; they are separate programs the app runs as tools, each under its
own licence (see each project's own licence):

- From Debian (the `python:3.13-slim` base image's sources): `tesseract-ocr` with English, Polish and Japanese
  language data, `libarchive-tools` (bsdtar), and the GPL tools `djvulibre-bin` and `ffmpeg`.
- RARLAB's `unrar` from Debian's **non-free** section: freeware, not free software, and not covered by the GPL. The
  app runs it as a separate program, only as the fallback for RAR archives bsdtar cannot read. Its licence allows
  distributing it inside other software packages; the full text is in the image at
  `/usr/share/doc/unrar/copyright`. Build with `--build-arg WITH_UNRAR=0` for an image without it.
- `kepubify` (EPUB to KEPUB for Kobo), a single binary per architecture downloaded from its GitHub releases during
  the build and checked against a pinned SHA-256.
- `deno` (MIT), the JavaScript runtime yt-dlp needs for YouTube (the YouTube section and the YouTube subtitles), a single
  binary per architecture downloaded from its GitHub releases during the build and checked against a pinned SHA-256.
- The frontend is built in a `node:24-slim` stage; only the built files go into the image. The licences of the
  libraries in them are collected by the build (`third-party-licenses.txt`, linked in the footer of the app).
