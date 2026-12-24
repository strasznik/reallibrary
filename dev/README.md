# DEV environment

DEV runs the same app locally on a **placeholder collection**: folder and file names, page counts and ComicInfo.xml
from a manifest, but every page is a tiny image, so a whole collection is a few megabytes. Use it to try changes on a
realistic layout without touching any real files.

```bash
backend/.venv/bin/python dev/make_dev_library.py          # dev/collection: library/, dump/, _Trash/
docker compose -f dev/docker-compose.yml up -d --build    # http://localhost:8090 (HTTPS port 8091)
```

- The manifest: `dev/manifest.local.json` when it exists (git-ignored; write your own to mirror the layout of a
  collection you want to test against: a JSON list of `{"path", "pages", "comicinfo"}` entries, paths relative to the
  collection root), else `dev/manifest.example.json`. The example holds made-up names covering the cases the app
  handles: Dump with manga, omnibus by page count, two runs of one series, a team-up, CB7/"CBR", PDF artbook, e-books
  in `library/Books` and `dump/Books` (EPUB, MOBI, KEPUB, FB2.ZIP, DJVU, DOCX), one book in three files (EPUB + PDF +
  extras ZIP) with a suggested "- maps.pdf" and MP3, a shop-style file name slug, tags with ComicVine ids in
  brackets, a story arc CBR with its `.txt` list of issues (`story_arc_list` in the manifest, else a placeholder
  list), and two files for the OCR language detection (`sample_pages`: a Japanese manga that must come out Japanese,
  an English comic with sparse lettering and sound effects that must not; their pages are synthetic drawings from
  `backend/tests/fixtures/ocr_page_*.png`, no real comic art; `--ocr-samples` adds the same two to any manifest).
- E-book placeholders are small generated books (`scripts/bookfiles.py`) with the title and author from the file
  name. Audiobooks: a folder of MP3 tracks and an M4B in `library/Audiobooks`, one folder waiting in
  `dump/Audiobooks`; tracks become 2-second silent MP3s or the 6-second chaptered M4B fixture
  (`scripts/audiofiles.py`); a manifest may record a track's length as `audio_seconds` (kept for the record only).
  Training videos: a course of two chapters in `library/Videos` (MP4 + SRT, MKV, a PDF and a ZIP attachment) and one
  waiting in `dump/Videos`; lessons become the 30-second test pattern (`scripts/videofiles.py`), attachments
  placeholders (`video_seconds` likewise for the record). Magazines: an issue in two formats (PDF + EPUB) and a
  special in `library/Magazines`, one issue waiting in `dump/Magazines` and a short-code name in `dump/Books` that
  gets the Magazines proposal by its name. Podcasts (an optional kind: tick it in the wizard to get its library): a show with an MP3 and an MP4
  episode in `library/Podcasts`, one waiting in `dump/Podcasts` (the placeholder MP4 has no sound, so "Extract the
  audio" reports that). Articles (answer yes to the wizard's "Turn on Articles?": the library goes to
  `library/Articles`): a Markdown note with front matter and a picture next to it, and an MHTML page with one picture
  part, waiting in `library/Articles/Inbox` (manifest entries with an `article` object; the scan after Finish files
  them). The Markdown note also links a remote picture, which stays a link (a dropped file never makes the server
  fetch anything). YouTube (EXPERIMENTAL; answer yes to the wizard's "Turn on the YouTube section?": the library
  goes to `library/YouTube`): two video folders as the app writes them (the 30-second test pattern as `video.mp4`, an
  author's English and an automatic Polish subtitle file, a thumbnail, `watch.json`; manifest entries with a `watch`
  object, made-up ids), found by the scan after Finish, so the list, the player and "Summarise with AI" work without
  YouTube. Saving a real address downloads from YouTube (only with the DEV instance's network allowing it).
- First start on an empty `dev/data`: the setup wizard opens instead of the app (`docs/setup.md`). Its folders come
  prefilled from the compose file's `RC_*` paths (`/collection/library/...`, `/collection/dump`,
  `/collection/_Trash`), so accepting the defaults gives the usual DEV libraries; the reader cache and thumbnails
  folders stay the compose ones (answer "everything on an SSD").
- Rebuilding the collection replaces `dev/collection` completely. `dev/data` (database, settings, ComicVine key),
  `dev/reader-cache` (extracted comics) and `dev/thumbs` (covers and page previews, `RC_THUMBS_DIR`) are kept; delete
  them for a fresh start.
- Without Docker, from `backend/`: `D=$(realpath ../dev); RC_DATA_DIR=$D/data RC_LIBRARY_DIR=$D/collection/library
  RC_DUMP_DIR=$D/collection/dump RC_TRASH_DIR=$D/collection/_Trash .venv/bin/python -m app.serve` (set
  `RC_STATIC_DIR=../frontend/dist` after `npm run build`), or the Vite dev server against it.
- Ports: 8090/8091 on the host map to 8080/8443 in the container. The app listens on 8080/8443 whatever
  `RC_HTTP_PORT` / `RC_HTTPS_PORT` say (those name host ports, like in a `.env`); only `RC_HTTP_LISTEN_PORT` /
  `RC_HTTPS_LISTEN_PORT` move it, and the `ports:` mappings must follow.
- The smoke scripts can run against DEV (`RC_URL=http://localhost:8090 scripts/smoke_api.py`), never against a
  real library: they upload, edit, trash and restore files.
- `manifest.local.json`, `collection/`, `data/`, `reader-cache/` and `thumbs/` are git-ignored: they may describe or
  hold a personal collection.
