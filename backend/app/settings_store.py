"""Runtime settings persisted in the database (editable in the admin panel)."""

import hashlib
import json
import secrets
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from . import install_language
from .config import get_config
from .db import session_scope
from .models import Setting

# tesseract's code of each install language (services/setup.ocr_languages lists what the image has)
OCR_CODES = {"en": "eng", "pl": "pol"}


def default_ocr_langs(language: str | None = None) -> str:
    """English plus the install language's tesseract code when it is not English ("eng", "eng+pol")."""
    code = OCR_CODES.get(language or install_language.current())
    return "eng" if code in (None, "eng") else f"eng+{code}"


def default_book_types(language: str | None = None) -> list[str]:
    """The shipped book types of the install language (``app/data/book_types_<language>.json``): the default of the
    ``book_types`` setting. A stored list (the admin's, or ``keep_book_types`` on an older install) always wins."""
    from .services import data_lists

    language = language if language in install_language.LANGUAGES else install_language.current()
    return list(data_lists.shipped(f"book_types_{language}"))

DEFAULT_MANGA_PUBLISHERS = [
    "Viz", "Viz Media", "Kodansha", "Kodansha USA", "Kodansha Comics", "Shueisha",
    "Shogakukan", "Yen Press", "Seven Seas", "Seven Seas Entertainment", "Tokyopop",
    "Square Enix", "Square Enix Manga", "Vertical", "Kadokawa", "Denpa", "Ghost Ship",
    "One Peace Books", "Udon Entertainment", "J-Novel Club", "Hakusensha", "Akita Shoten",
    "Futabasha", "Shonen Gahosha", "Waneko", "JPF", "Japonica Polonica Fantastica",
    "Studio JG", "Hanami", "Kotori", "Dango", "Egmont Manga",
]


BUILTIN_SEARCH_LINKS = [
    {"name": "ComicVine", "url": "https://comicvine.gamespot.com/search/?q={query}", "kind": "comic"},
    {"name": "AniList", "url": "https://anilist.co/search/manga?search={query}", "kind": "manga"},
]


def _default_search_links() -> list[dict]:
    raw = get_config().search_links.strip()
    if raw:
        try:
            links = json.loads(raw)
            if isinstance(links, list):
                return links
        except ValueError:
            pass
    return BUILTIN_SEARCH_LINKS


def _defaults() -> dict[str, Any]:
    cfg = get_config()
    lib = cfg.library_dir
    return {
        "comicvine_api_key": cfg.comicvine_api_key,
        # AI providers (Admin -> Metadata and AI): [{id, kind, label, api_key, model, base_url, enabled}], kind one
        # of AI_KINDS. The list's order is the priority order (1 = first): AI actions use the first switched-on
        # provider and background jobs fall back to the next one when it is unavailable. api_key is never sent to
        # the browser. enabled false = switched off: kept with its key and model, but never offered or called
        # (missing = on).
        "ai_providers": [],
        # manual AI actions ask which provider to use (the chooser) instead of taking the first in the order
        "ai_ask_provider": False,
        # prices per provider id, per 1M tokens (services/ai_prices.py; own endpoints, not the generic API)
        "ai_prices": {},
        # 0.74: the legacy keys ai_send_cover (global "Send the cover image", per provider since 0.46),
        # ai_provider / ai_api_key / ai_model / ai_base_url (one provider, before 0.02) and auto_ai_provider (before
        # 0.22) are gone: their stored rows are carried over and deleted at start (drop_dead_settings)
        "_ai_providers_migrated": False,
        "_ai_priority_migrated": False,
        # EXPERIMENTAL "Sign in with ChatGPT" session (services/chatgpt.py)
        "_chatgpt_host_id": None,
        "_chatgpt_client_id": None,
        "_chatgpt_access_token": None,
        "_chatgpt_refresh_token": None,
        "_chatgpt_expires_at": None,
        "_chatgpt_email": None,
        "_chatgpt_pending": None,
        "allow_registration": cfg.allow_registration,
        # Filesystem watching (inotify). Off -> only the manual "Szukaj zmian".
        "watch_enabled": cfg.watch_enabled,
        # Network shares (SMB/NFS) do not deliver inotify events -> poll instead.
        "watch_force_polling": False,
        "watch_poll_seconds": 600,
        # Quiet period after the last change before files are processed
        # (lets copies finish and batches many changes into one disk pass).
        "watch_debounce_seconds": 30,
        # in-place libraries whose file system gives no change events (network shares, FUSE; services/change_detect.py):
        # a stat-only check every this many hours, plus once at night
        "in_place_check_hours": 6,
        "trash_path": str(cfg.trash_dir or lib / "_Trash"),
        # files in the trash are deleted for good after this many days; 0 = never on its own —
        # only "Delete now" / "Empty trash" (the app does not delete the user's files by itself)
        "trash_retention_days": 0,
        # forget comics whose files are gone for this many days (0 = only by hand;
        # an unmounted NAS share must not wipe reading progress)
        "forget_missing_after_days": 0,
        # once a day: delete macOS/Windows junk, the app's working files left by a stop mid-write (older than a
        # day) and empty folders in the libraries (services/disk_cleanup.py)
        "auto_disk_cleanup": True,
        # 0.31: a ZIP holding comics or books that lands in the Dump is unpacked into a folder there (the ZIP goes to
        # the trash; services/unzip.py)
        "unpack_zips": True,
        # 0.70: after a Dump accept, queue the follow-up jobs (proposals of the other Dump files, duplicates,
        # tag suggestions, AI fill, previews, ...); off: an accept only files the comic, the follow-up waits for the
        # night (jobs.HELD_FOLLOW_UP_HOUR) or "Run them now"
        "dump_accept_follow_up": True,
        # 0.70: reverse proxies whose X-Forwarded-For is believed when deciding whether a request comes from the home
        # network (services/client_ip.py; keys with a short LAN-only password); empty = forwarded requests never count
        "trusted_proxies": [],
        # ...and move files to the folders the folder template gives (publisher learned later, merges); off: only
        # by hand (Admin -> Naming -> Tidy up folders), so a wrong guessed publisher never moves files by itself
        "auto_tidy_folders": False,
        "write_sidecars": True,
        # also embed ComicInfo.xml into CBZ files after edits/matches (rewrites the archive)
        "write_comicinfo": False,
        # CBR/CB7 cannot be written to: off = the ComicInfo.xml job skips them; on = they are converted
        # to CBZ first (originals go to the trash). The Dump checkbox asks for it per file.
        "comicinfo_convert": False,
        # 0.46: "Fetch series descriptions from ComicVine" (was auto_metadata until 0.74): the
        # "about the series" text of series linked to a ComicVine volume, nothing else (with "Use ComicVine
        # automatically" and a key). Matching new comics on ComicVine follows metadata_order "comicvine_first"
        "cv_series_descriptions": False,
        # 0.46: the automatic AI is two settings (both from the 0.45 auto_ai, gone in 0.74):
        # "AI fills new comics and books": new library comics, manga and books get empty fields (description,
        # writers, title, year...) from the AI (job ai_fill)
        "auto_ai_fill": True,
        # "AI looks up Dump publishers": the publishers of Dump frames without one (job dump_publishers)
        "auto_ai_publishers": True,
        # 1.4: when the AI is asked what a Dump file is (a book, a comic, a manga, ...; services/dump_kind_check.py):
        # "always", "unsure" (only when ComicVine and the ISBN's catalogue leave it open or disagree), "click" (the
        # button on the Dump card), "off". No switched-on provider = off whatever is stored
        "ai_kind_vote": "unsure",
        # the language of the descriptions (starts from the setup wizard's language; the admin may change it)
        "auto_ai_language": "en",
        # the install language: names of the folders the app writes (own notes and files) and the AI's book-tag
        # vocabulary. Set once (the setup wizard's Finish; "pl" for installs from before it existed) and never
        # changed: app/install_language.py. Not in the settings API
        "install_language": install_language.DEFAULT,
        # 0.74: "app" = descriptions in the app's language (auto_ai_language; the user's own buttons: the page's
        # language), "publication" = in the language of the comic, manga or book (a series: of most of its items);
        # unknown or unusual languages fall back to the app's (services/description_language.py)
        "description_language_mode": "app",
        # 0.37: seconds the AI search ("Ask AI" by the search field) waits before it shows the plain search
        "ai_search_timeout": 20,
        # 0.38: tag names per AI call of "Find duplicate tags with AI" (a local model's context is small)
        "tag_cleanup_batch": 250,
        # 0.53: the book types the user chose (Admin -> Libraries -> Book types; own endpoints, not the
        # generic API: a rename or a delete changes the books carrying it). One per book; the AI picks only from it.
        # default: the shipped list of the install language (default_book_types); an install's stored list is
        # never replaced, an install from before keeps the types its books carry (keep_book_types)
        "book_types": default_book_types(),
        # the categories of video courses (Admin -> Libraries -> Video course categories; own
        # endpoints like book_types). One per course; the AI proposes only a name of this list. Empty = none yet
        "video_categories": [],
        # 0.56: books with an ISBN get empty fields (description, year, publisher, language, tags, cycle,
        # cover over a placeholder) from Open Library, Google Books and Biblioteka Narodowa (job isbn_lookup,
        # services/isbn_lookup.py); off = only the user's "Fetch by ISBN" on a book page asks them. Off unless
        # chosen (the setup wizard asks; installs from before keep "on": keep_old_defaults)
        "isbn_lookup_auto": False,
        # audiobooks without a cover get one from a linked book or online (iTunes, Open Library,
        # Google Books with a key), saved as a picture next to the audiobook (services/audiobook_covers.py); off = only
        # the user's "Find a cover online" on an audiobook's page asks. Off unless chosen (the setup wizard
        # asks; installs from before keep "on": keep_old_defaults)
        "audiobook_web_covers": False,
        # the user's Google Books API key for the ISBN lookup (services/isbn_lookup.py: added as
        # &key= when set; empty = keyless, which Google answers with HTTP 429 "quota 0"). A secret like the ComicVine
        # key: never sent to the browser (google_books_api_key_set / _hint), never logged
        "google_books_api_key": "",
        # 0.53: at most this many AI questions a day of the bulk "Series descriptions" (Admin -> Jobs); ComicVine
        # texts from the cache do not count
        "series_descriptions_daily": 100,
        # 0.56: at most this many background AI questions a day for book authors' notes (services/author_bio.py);
        # 0 = none in the background (the user's "Write with AI" on an author page still asks)
        "author_bios_daily": 20,
        # 0.43: web searches per day (local) the AI may run when it does not know an answer (services/web_search.py);
        # 0.46: 1000, the setting's maximum (the AI with web search fills new comics first)
        "web_search_daily": 1000,
        # ONE search service for AI providers without a search of their own, or
        # instead of it (each provider: web_search_mode native / external / off). {kind: off | searxng | brave, url,
        # api_key (a secret: never sent to the browser), max_results}; an external search counts as one of
        # web_search_daily (services/web_search_external.py)
        "web_search_external": {"kind": "off", "url": "", "api_key": "", "max_results": 5},
        # the Secure flag on the sign-in cookie, for an app behind an HTTPS reverse proxy; the default is
        # RC_COOKIE_SECURE (security.create_session; the app's own HTTPS sets it anyway)
        "cookie_secure": cfg.cookie_secure,
        # 0.46: the part of the daily web searches each job may use, whole percent (web_search.JOB_SHARES
        # as percent); together at most 90%, the rest stays for the user's requests, Dump frames and publishers
        # 0.50: + the AI run checks of Dump frames and library series (5% each, from ai_fill)
        "web_search_job_shares": {"ai_fill": 55, "series_describe": 5, "fill_after_ban": 10, "dump_publishers": 5, "coverage_recalc_ai": 5,
                                  "dump_run_check": 5, "series_run_check": 5},
        # 0.50: "AI checks series runs": Dump frames of collected editions with a year spread,
        # unnumbered editions or mixed titles, and library series accepted without that check, are asked about in the
        # background (jobs dump_run_check, series_run_check; only providers that can search the web). Proposals only
        "auto_ai_run_check": True,
        # 0.46: ONE global switch "Use ComicVine automatically" (0.46: renamed from
        # auto_ai_comicvine, gone in 0.74). Off = no automatic ComicVine request at all: ai_fill, the
        # metadata job, series texts, fill_creators / fill_descriptions from ComicVine, check_new_volumes, story-arc
        # lists, follow-up queueing; enforced in ComicVine._get for every client not made with manual=True (the
        # user's match dialog, editor/series buttons, describe, releases, the key test). On: with metadata_order
        # "ai_first" the AI fill asks it only when the AI left key fields empty or was unsure
        "comicvine_auto": True,
        # 0.46: who fills a new library comic or manga first, every format alike:
        # "ai_first" (the AI with web search; ComicVine only for what it left open, services/ai_fill.py) or
        # "comicvine_first" (the order before 0.46: ComicVine's match first, the AI for what it cannot find).
        # Without a switched-on AI every comic goes to ComicVine. Replaces the per-format comic keys of
        # metadata_source (0.29; migrations._metadata_order), the books' choice is book_source
        "metadata_order": "ai_first",
        # Books never use ComicVine: "filename_ai" (file name, then the AI) or "filename" (0.29). 0.46: was
        # metadata_source {"book": ...} (gone in 0.74)
        "book_source": "filename_ai",
        # Automatic ComicVine matches (scans, "Fetch metadata") may replace series, number, title, dates,
        # publisher and summary read from the files. Off: they only fill what is empty and add description,
        # creators, tags and links. A match picked by hand always applies in full (the user chose it).
        "cv_overwrite": False,
        # 0.45: ComicVine requests per hour over all resources together (ComicVine: ~200 per resource, plus a velocity
        # check: ComicVine may block a key after too many requests in total within an hour); 10-190
        "comicvine_hourly_total": 150,
        # 0.45: ... and per 10 minutes, so the hour's requests are spread out (otherwise they could all go out within minutes); 3-60
        "comicvine_window_total": 25,
        "ocr_enabled": True,
        # RC_OCR_LANGS, else English plus the install language's tesseract code (default_ocr_langs)
        "ocr_langs": cfg.ocr_langs or default_ocr_langs(),
        # for comics whose language is not obvious from metadata or names: OCR two inner pages
        "detect_language_ocr": True,
        # when OCR cannot tell (too little text, mixed signals): assume this language ("" = leave unknown);
        # stored with source "default" so it is clear it was assumed
        "default_language": "en",
        "folder_template": "{publisher}/{series}",
        # 0.70: Books libraries are filed by author (services/book_folders.py): a book in a cycle, one without
        "folder_template_book": "{author}/{series}",
        "folder_template_book_single": "{author}/{title}",
        # False: files keep their original names (they carry Vol./edition/scan info);
        # True: files are renamed with the templates below
        "rename_files": False,
        "file_template_comic": "{series} {format} {number} ({year})",
        "file_template_manga": "{series} {number} ({year})",
        "issue_padding": 3,
        "manga_publishers": DEFAULT_MANGA_PUBLISHERS,
        "auto_backup_days": 7,
        "backup_keep": 10,
        "extract_cache_mb": 4096,
        # folder for extracted comics chosen in the admin panel ("" = RC_READER_CACHE_DIR or <data>/cache)
        "reader_cache_path": "",
        "_reader_cache_marked": "",  # the folder last marked as reader cache (see services/reader_cache.py)
        "_reader_cache_left": [],  # folders an earlier move still has old working copies in (jobs._move_reader_cache)
        # folder for covers and page previews chosen in the admin panel ("" = RC_THUMBS_DIR or <data>/cache)
        "thumbs_path": "",
        "_thumbs_marked": "",  # the folder last marked as thumbnails folder
        "_thumbs_left_in": "",  # a previous thumbnails folder still holding files a move could not copy
        # comic and series pages show three random inside pages as a small gallery (services/previews.py)
        "allow_spoilers": False,
        # "The Boys" stands under B in lists by name (services/sort_names.py)
        "sort_ignore_articles": False,
        # 0.56: the text of EPUB/PDF books in the Books libraries is indexed for "Search inside books" (job
        # fulltext_index, <data>/fulltext.db, services/fulltext.py); off: no automatic indexing, the index stays
        "fulltext_index": True,
        # 0.35: deleting a tag (Tags page, the x on a comic or series tag) asks first; off (default): it goes at once
        "confirm_tag_delete": False,
        # a weekly job asks ComicVine whether manga series have new volumes (Home shelf, series page)
        "track_new_volumes": True,
        # 1.3: once a day the latest release of the app on GitHub (services/update_check.py); off: never asked
        "update_check": True,
        # 1.7: the MCP endpoint for AI clients (api/mcp.py, /mcp): off = 404, no key works; on: keys made in Account
        # ("AI clients") read the library and, with "allow changes", edit metadata, tags, lists and reading state
        "mcp_enabled": False,
        # saved articles (services/articles.py): the server fetches a page and its pictures when the user saves one
        # (the URL field, the bookmarklet); off: no outgoing request at all, only what the browser sent is kept
        "article_fetch": True,
        # EXPERIMENTAL Watch later (services/watch_later.py): YouTube videos saved by an administrator are downloaded
        # with yt-dlp. Off by default; the setup wizard's yes (or adding the library) switches it on. Off: nothing is
        # downloaded, the saved videos stay playable
        "watch_later_download": False,
        "watch_later_quality": 1080,  # the highest resolution downloaded (the smaller side: 360 ... 2160)
        "watch_later_max_mb": 4096,  # one video's size cap in MB (0 = no cap; the free space is checked anyway)
        "watch_later_style": "study",  # how the list looks by default (study: rows; video: a grid of thumbnails)
        "watch_later_prompt": "",  # the AI summary's prompt saved as the default ("" = the built-in one)
        "_watch_later_cookies": {},  # the uploaded cookies file: {"uploaded_at", "lines"} (never its content)
        "_update_available": {},  # the last answer of that check: {"version", "url", "checked_at"}
        "_series_fix_splits": [],  # 1.3: annual splits applied from "Series to put right", for their Undo
        "_cv_deferred": [],  # jobs stopped by the ComicVine limit: [{type, params, after}] (jobs.resume_deferred)
        "_upgrades_dismissed": [],  # update tasks an admin chose to hide (services/upgrades.py)
        "_upgrade_checked_creators": [],  # comics already tried by "fill_creators"
        "_upgrade_checked_creators_ai": [],  # ... and by its "Fill in with AI" variant
        "_magazines_apart": [],  # series the user keeps beside a magazine of a like name (services/magazines.keep_apart)
        "_startup_passes_done": [],  # one-time data passes already run at start (main.bootstrap)
        # the colour palette everyone sees unless they chose their own (Account); "paper" = the
        # colours before palettes existed. Sent in /auth/status and /setup/status (also before signing in)
        "default_palette": "paper",
        # size of covers in the library/series grids, percent of the original size (UI)
        "cover_scale": 125,
        # extracted comics and page thumbnails not used for this many days are removed (0 = only the size limit)
        "cache_expire_days": 30,
        # "Search on ..." buttons; {query} is replaced with the search phrase.
        "search_links": _default_search_links(),
        # name of the main search link: missing volumes open their search there ("" = the first one that fits)
        "main_search_link": "",
        # publishers merged by the user: {series_key(alias): name to use} (services/publishers.py)
        "publisher_aliases": {},
        # additions of this install to the shipped name-recognition lists (app/data/*.json, services/data_lists.py;
        # Admin -> Files and disks -> Own words for file names and tags): one entry per line, merged on top of the shipped list
        "extra_shop_suffixes": [],
        "extra_tag_stop_words": [],
        "extra_tag_markers": [],
        "extra_scan_words": [],
        "extra_source_tags": [],
        "extra_book_tags": [],
        "extra_publisher_aliases": [],
        "extra_non_publishers": [],
        "extra_magazine_titles": [],
        # largest file an upload may have, in GB (Dump upload, replacing a comic's file); 10 GB stay free on the disk
        "max_upload_gb": max(1, round(cfg.max_upload_mb / 1024)),
        # bookkeeping (not shown in the UI)
        "last_scan_at": None,
        "last_backup_at": None,
    }


# "_"-prefixed keys (e.g. ChatGPT tokens) are internal: never returned or set via the settings API
# reader_cache_path / thumbs_path are set through their own endpoints (they move folders), not the generic API
# 0.74: settings nobody reads any more; drop_dead_settings carries their values over, then deletes their rows. The
# legacy AI keys feed only migrate_ai_providers / migrate_ai_priority (both run before it at start)
LEGACY_AI_KEYS = ("ai_provider", "ai_api_key", "ai_model", "ai_base_url", "auto_ai_provider")
DEAD_KEYS = LEGACY_AI_KEYS + ("ai_send_cover",)
PUBLIC_KEYS = [k for k in _defaults() if not k.startswith(("last_", "_")) and k not in ("reader_cache_path", "thumbs_path")
               and k not in DEAD_KEYS and k not in ("ai_prices", "book_types", "video_categories", "install_language")]
# 0.74 (Admin -> Settings "changed: n"): never sent as a default (an RC_* ComicVine key is a secret)
SECRET_DEFAULTS = ("comicvine_api_key", "google_books_api_key")


def public_defaults() -> dict[str, Any]:
    """0.74: the default of every setting the panel edits (what applies while it is not stored), so the page can tell
    which settings differ from their default. Secrets are left out (the external web search in the same
    shape as its value: no key)."""
    from .services import web_search_external

    defaults = _defaults()
    out = {k: defaults[k] for k in PUBLIC_KEYS if k not in SECRET_DEFAULTS}
    out["web_search_external"] = web_search_external.public(defaults["web_search_external"])
    return out


# settings that are a list or an object: the panel saves them whole, so a tab that loaded an older one would take back
# what was added since (``stamps``)
WHOLE_KEYS = tuple(k for k in PUBLIC_KEYS if isinstance(_defaults()[k], (list, dict)))
_TEST_RESULT = ("web_search_ok", "web_search_checked_at", "web_search_error")


def stamps(db: Session) -> dict[str, str]:
    """Every WHOLE_KEYS setting -> a fingerprint of its value. The panel sends back the one of the value it edited; a
    save with another one is refused (api/admin.py ``save_settings``). Made of what the panel sees: no key goes in, and
    neither does the result of an AI provider's web search test, which no save writes."""
    from .services import web_search_external

    values = {k: get_setting(db, k) for k in WHOLE_KEYS}
    values["ai_providers"] = [{k: v for k, v in p.items() if k not in _TEST_RESULT} for p in public_ai_providers(db)]
    values["web_search_external"] = web_search_external.public(values["web_search_external"])
    return {k: hashlib.sha256(json.dumps(v, sort_keys=True).encode()).hexdigest()[:16] for k, v in values.items()}


BOOK_SOURCES = ("filename_ai", "filename")  # = ai_fill.BOOK_SOURCES
PALETTES = ("paper", "graphite", "sage", "dusk")  # frontend/src/theme.ts PALETTES, styles.css [data-palette]
# 0.74: the renamed settings of 0.46 (auto_ai_comicvine, metadata_source, auto_metadata, auto_ai) are read
# under their new names only; migrations._retire_renamed_settings carried their values over and deleted the old rows


_ONCE = "settings_read_once"  # Session.info: {key: value} while ``read_once`` lasts


def get_setting(db: Session, key: str) -> Any:
    once = db.info.get(_ONCE)
    if once is not None and key in once:
        return once[key]
    row = db.get(Setting, key)
    value = _defaults().get(key) if row is None else json.loads(row.value)
    if once is not None:
        once[key] = value
    return value


@contextmanager
def read_once(db: Session):
    """While it lasts this session reads every setting from the database only once: for a pass that only reads and asks
    for the same few settings for every file. The values are shared, so nobody may change them in place."""
    outer = db.info.get(_ONCE)
    db.info[_ONCE] = {} if outer is None else outer
    try:
        yield
    finally:
        if outer is None:
            del db.info[_ONCE]


def is_stored(db: Session, key: str) -> bool:
    """0.46: the setting was saved (in the panel or by a migration); False = its default applies (for a
    setting with an ``RC_*`` default: the environment's value)."""
    return db.get(Setting, key) is not None


def _write(db: Session, key: str, value: Any) -> None:
    db.info.get(_ONCE, {}).pop(key, None)
    row = db.get(Setting, key)
    encoded = json.dumps(value)
    if row is None:
        db.add(Setting(key=key, value=encoded))
    else:
        row.value = encoded
    if key.startswith("extra_"):  # an overlay of a shipped list (services/data_lists.py): read again at next use
        from .services import data_lists

        data_lists.invalidate()


def set_setting(db: Session, key: str, value: Any) -> None:
    _write(db, key, value)


def all_settings(db: Session) -> dict[str, Any]:
    values = _defaults()
    stored = {row.key: json.loads(row.value) for row in db.query(Setting).all()}
    values.update(stored)
    return values


def read(key: str) -> Any:
    """Convenience accessor for background code without a session at hand."""
    with session_scope() as db:
        return get_setting(db, key)


def default_trash_dir() -> Path:
    return Path(_defaults()["trash_path"])


def trash_path_problem(db: Session, value) -> str | None:
    """Why ``value`` cannot be the trash folder (database only, no disk access), or None. Empty or relative
    (Path("") is ".", the container's working directory: trashed files would vanish with the next image), or
    overlapping a library or the Dump (the scanner would import the trash, or the trash would swallow a
    library)."""
    import os

    from .models import Library

    if not isinstance(value, str) or not value.strip():
        return "The trash folder cannot be empty"
    if "\x00" in value:  # a NUL byte or "~nosuchuser" was a 500 further on
        return "Use an absolute path for the trash folder (e.g. /library/_Trash)"
    try:
        p = Path(value.strip()).expanduser()
    except RuntimeError:
        return "Use an absolute path for the trash folder (e.g. /library/_Trash)"
    if not p.is_absolute():
        return "Use an absolute path for the trash folder (e.g. /library/_Trash)"
    p = Path(os.path.normpath(p))
    if p == Path(p.anchor):
        return "The trash folder cannot be the root folder"
    for lib in db.query(Library).all():
        other = Path(lib.path)
        if p == other or other in p.parents or p in other.parents:
            return f"The trash folder overlaps library \"{lib.name}\" ({lib.path})"
    return None


def trash_dir(db: Session) -> Path:
    """The trash folder. A stored value that is not a safe folder (empty, relative, overlapping a library: set by
    an older version or by hand) is not used: the default <collection>/_Trash is, with a warning."""
    import logging
    import os

    value = get_setting(db, "trash_path")
    problem = trash_path_problem(db, value)
    if problem is None:
        return Path(os.path.normpath(Path(value.strip()).expanduser()))
    fallback = default_trash_dir()
    if (str(value), problem) not in _TRASH_WARNED:  # once per value, not on every trashed file
        _TRASH_WARNED.add((str(value), problem))
        logging.getLogger(__name__).warning("Trash folder setting %r not used (%s): using %s", value, problem,
                                            fallback)
    return fallback


_TRASH_WARNED: set[tuple[str, str]] = set()


# --- AI providers ---------------------------------------------------------------------------------

# kind -> the default label (a human name of the kind)
AI_KINDS = {"anthropic": "Anthropic (Claude)", "openai": "OpenAI", "local": "Local model", "chatgpt": "ChatGPT",
            # Azure AI Foundry / Azure OpenAI: endpoint (base_url), deployment (model), key (services/ai.py)
            "foundry": "Azure AI Foundry",
            # OpenRouter: key + model only, fixed endpoint; web search through its "web" plugin
            "openrouter": "OpenRouter"}
# 0.43: kinds that can search the web (services/web_search.KINDS); a local model never does
WEB_SEARCH_KINDS = ("openai", "chatgpt", "anthropic", "openrouter")


# the provider id that means "the priority order" (the first switched-on provider, then the next ones)
AUTO_PROVIDER = "auto"


def ai_providers(db: Session) -> list[dict]:
    """Every configured provider in the admin's priority order (the stored list's order)."""
    return [p for p in (get_setting(db, "ai_providers") or []) if isinstance(p, dict) and p.get("kind") in AI_KINDS]


def provider_enabled(provider: dict) -> bool:
    """Switched on, unless the admin switched it off (older entries have no flag: on)."""
    return provider.get("enabled") is not False


def enabled_ai_providers(db: Session) -> list[dict]:
    """The providers AI actions may use, in priority order. Rule: a switched-off provider keeps its
    settings but is never offered or called, not even as a fallback."""
    return [p for p in ai_providers(db) if provider_enabled(p)]


def has_chatgpt(db: Session) -> bool:
    """A switched-on ChatGPT provider is configured (its sign-in tokens are the global _chatgpt_* settings)."""
    return any(p["kind"] == "chatgpt" for p in enabled_ai_providers(db))


def _stored(db: Session, key: str, default: Any = None) -> Any:
    """The stored value of a key that is no longer in ``_defaults()`` (the legacy keys), or ``default``."""
    row = db.get(Setting, key)
    return default if row is None else json.loads(row.value)


def _legacy_send_cover(db: Session) -> bool:
    """The global "Send the cover image" of 0.45 and older (``ai_send_cover``, default on)."""
    value = _stored(db, "ai_send_cover", True)
    return value if isinstance(value, bool) else True


def migrate_ai_providers(db: Session) -> None:
    """Once: the single provider of older versions (ai_provider, ai_api_key, ...) becomes the first entry of
    ai_providers (0.74: with the old global "Send the cover image"). drop_dead_settings deletes the legacy keys
    afterwards."""
    if get_setting(db, "_ai_providers_migrated"):
        return
    kind = _stored(db, "ai_provider")
    if not ai_providers(db) and kind in AI_KINDS:
        set_setting(db, "ai_providers", [{
            "id": kind, "kind": kind, "label": AI_KINDS[kind], "api_key": _stored(db, "ai_api_key") or "",
            "model": _stored(db, "ai_model") or "", "base_url": _stored(db, "ai_base_url") or "",
            "send_cover": _legacy_send_cover(db),
        }])
    set_setting(db, "_ai_providers_migrated", True)


def _openrouter_host(url) -> bool:
    """The address's host is openrouter.ai or one of its subdomains (the text "openrouter.ai"
    anywhere in it, e.g. a proxy at https://my-proxy.example/openrouter.ai/v1, does not count)."""
    from urllib.parse import urlsplit

    raw = str(url or "").strip()
    try:
        host = (urlsplit(raw if "://" in raw else f"https://{raw}").hostname or "").rstrip(".").lower()
    except ValueError:
        return False
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


def migrate_openrouter(db: Session) -> int:
    """Providers set up as kind "openai" with an openrouter.ai address become kind "openrouter" (id, label,
    key, model, switch and cover choice kept; the address is fixed for the kind). Their web search starts off: it
    goes through OpenRouter's own plugin now and needs a new test. Every start; nothing to do = no write."""
    stored = [p for p in (get_setting(db, "ai_providers") or []) if isinstance(p, dict)]
    changed = 0
    out = []
    for p in stored:
        if p.get("kind") == "openai" and _openrouter_host(p.get("base_url")):
            p = {k: v for k, v in p.items() if not k.startswith("web_search") and k != "reasoning_effort"}
            p |= {"kind": "openrouter", "base_url": "", "web_search": False}
            changed += 1
        out.append(p)
    if changed:
        set_setting(db, "ai_providers", out)
    return changed


# defaults that changed for new installs (no automatic online lookups unless chosen). An install that existed before
# keeps what it had: ``keep_old_defaults`` stores these old values once.
OLD_DEFAULTS: dict[str, Any] = {
    "isbn_lookup_auto": True,
    "audiobook_web_covers": True,
}
OLD_DEFAULTS_PASS = "old_defaults_kept"  # in _startup_passes_done; services/setup.FRESH_INSTALL_PASSES marks it done
BOOK_TYPES_PASS = "book_types_kept"  # the same, for keep_book_types


def keep_old_defaults(db: Session) -> list[str]:
    """Once, at the first start of a version with the new defaults on an install that is set up (``main.bootstrap`` calls it only when the setup
    wizard is not pending): every key of ``OLD_DEFAULTS`` that has no stored value gets its old default stored, so the
    install behaves as before the defaults changed, and ``keep_book_types`` runs. A stored value is never touched. A
    fresh install never runs it: while the wizard is pending it is not called, and the wizard's Finish marks both
    passes done (``FRESH_INSTALL_PASSES``). Returns the keys stored (empty when already done or nothing was missing)."""
    done = get_setting(db, "_startup_passes_done") or []
    kept: list[str] = []
    if OLD_DEFAULTS_PASS not in done:
        kept = [key for key in OLD_DEFAULTS if not is_stored(db, key)]
        for key in kept:
            _write(db, key, OLD_DEFAULTS[key])
        done = [*done, OLD_DEFAULTS_PASS]
        set_setting(db, "_startup_passes_done", done)
    if BOOK_TYPES_PASS not in done:
        if keep_book_types(db):
            kept.append("book_types")
        set_setting(db, "_startup_passes_done", [*done, BOOK_TYPES_PASS])
    return kept


def keep_book_types(db: Session) -> list[str] | None:
    """An install from before the shipped book-type lists that never saved its list used the default of the code it
    ran, which may differ from today's. Its books carry their types by name, so the list it keeps is the types its
    books (and Dump picks) already carry: stored here, most used first (then by name), at most
    ``book_types.MAX_TYPES``. Nothing is renamed on any book. No stored list and no typed book: nothing to keep, the
    shipped list of the install language applies. A stored list is never touched. Returns the list stored, or None."""
    from sqlalchemy import func, select

    from .models import Comic, OrganizeItem
    from .services import book_types

    if is_stored(db, "book_types"):
        return None
    per: dict[str, list] = {}  # folded name -> [books, the most used spelling's count, that spelling]
    for model in (Comic, OrganizeItem):
        rows = db.execute(select(model.book_type, func.count()).where(model.book_type.is_not(None))
                          .group_by(model.book_type)).all()
        for name, n in rows:
            try:
                name = book_types.clean_name(name)
            except ValueError:
                continue
            entry = per.setdefault(book_types.fold(name), [0, 0, name])
            entry[0] += n
            if n > entry[1]:
                entry[1], entry[2] = n, name
    if not per:
        return None
    names = [e[2] for e in sorted(per.values(), key=lambda e: (-e[0], e[2].casefold()))][:book_types.MAX_TYPES]
    _write(db, "book_types", names)
    return names


def migrate_ai_priority(db: Session) -> None:
    """Once (0.22): the provider chosen for the automatic fill (auto_ai_provider) becomes #1 of the priority
    order, the others keep their order, so the fill starts where it did. drop_dead_settings deletes the old key
    afterwards (0.74)."""
    if get_setting(db, "_ai_priority_migrated"):
        return
    chosen = _stored(db, "auto_ai_provider") or ""
    stored = [p for p in (get_setting(db, "ai_providers") or []) if isinstance(p, dict)]
    first = [p for p in stored if p.get("id") == chosen]
    if first and stored[0] is not first[0]:
        set_setting(db, "ai_providers", first + [p for p in stored if p is not first[0]])
    set_setting(db, "_ai_priority_migrated", True)


def drop_dead_settings(db: Session) -> list[str]:
    """0.74, at every start after migrate_ai_providers and migrate_ai_priority: the rows of ``DEAD_KEYS`` go. What
    they still meant is carried over first: the two migrations above took the legacy provider and its priority (they
    only run before their flags are set, so nothing is deleted before them), and every stored provider without its own
    "send_cover" gets the old global ``ai_send_cover`` (as ``migrations._send_cover_per_provider`` does). Returns the
    keys deleted (empty when there was nothing: a no-op after the first start)."""
    if not (get_setting(db, "_ai_providers_migrated") and get_setting(db, "_ai_priority_migrated")):
        return []
    rows = [row for row in (db.get(Setting, k) for k in DEAD_KEYS) if row is not None]
    if not rows:
        return []
    providers = [p for p in (get_setting(db, "ai_providers") or []) if isinstance(p, dict)]
    if any("send_cover" not in p for p in providers):
        send = _legacy_send_cover(db)
        set_setting(db, "ai_providers", [p if "send_cover" in p else p | {"send_cover": send} for p in providers])
    for row in rows:
        db.delete(row)
    db.flush()
    return [row.key for row in rows]


# 0.45: the optional "Reasoning effort" of a provider: sent as ``reasoning_effort`` (chat/completions) or
# ``reasoning: {effort}`` (Responses API) only when set; the model must support it
REASONING_EFFORTS = ("low", "medium", "high")
REASONING_KINDS = ("openai", "local", "foundry")


def save_ai_providers(db: Session, entries: list) -> None:
    """Stores the list sent by the admin panel. An entry without api_key (or with an empty one) keeps the key
    stored for its id: the panel never sees saved keys, it only sends a newly typed one. An entry with
    ``clear_key: true`` stores an empty key instead ("Remove key"); a newly typed api_key still wins."""
    set_setting(db, "ai_providers", checked_ai_providers(db, entries))


def checked_ai_providers(db: Session, entries: list) -> list[dict]:
    """``save_ai_providers``' checks and the list it would store, without storing it (the setup
    wizard's Finish checks the providers before it makes anything). ValueError with the reason."""
    if not isinstance(entries, list):
        raise ValueError("ai_providers: a list is required")
    stored = {p.get("id"): p for p in ai_providers(db)}
    out: list[dict] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("ai_providers: each entry must be an object")
        kind = entry.get("kind")
        if not isinstance(kind, str) or kind not in AI_KINDS:  # a list as the kind was a 500
            raise ValueError("Unknown AI provider")
        pid = str(entry.get("id") or "").strip() or f"{kind}-{secrets.token_hex(3)}"
        if not all(c.isalnum() or c in "-_" for c in pid) or len(pid) > 40 or pid == AUTO_PROVIDER:
            raise ValueError("AI provider id: letters, digits, - and _ only")
        if any(p["id"] == pid for p in out):
            raise ValueError("Two AI providers have the same id")
        old = stored.get(pid) or {}
        kept = (old.get("api_key") or "") if old.get("kind") == kind else ""  # a key is for one kind of service
        if entry.get("clear_key") is True:
            kept = ""
        key = str(entry.get("api_key") or "").strip() or kept
        model, base_url = str(entry.get("model") or "").strip(), str(entry.get("base_url") or "").strip()
        if kind == "openrouter":
            base_url = ""  # one fixed endpoint (services/ai.OPENROUTER_URL)
        new = {
            "id": pid, "kind": kind,
            "label": str(entry.get("label") or "").strip()[:60] or AI_KINDS[kind],
            "api_key": key,
            "model": model,
            "base_url": base_url,
            "enabled": entry.get("enabled") is not False,
        }
        # 0.46: "Send the cover image" per provider (was one global switch); an entry without it
        # keeps the stored value, a new provider sends it (the old global default)
        send = entry.get("send_cover", old.get("send_cover", True))
        if not isinstance(send, bool):
            raise ValueError("send_cover: true or false is required")
        new["send_cover"] = send
        # 0.45: "Reasoning effort", optional (unset: the provider's default, as before); OpenAI-style kinds only
        if kind in REASONING_KINDS and entry.get("reasoning_effort") in REASONING_EFFORTS:
            new["reasoning_effort"] = entry["reasoning_effort"]
        # 0.43: "Web search" (services/web_search.py): kinds that can search only; the last test's result stays
        # while the kind, key, model and address stay the same (another model or endpoint must be tested again)
        if kind in WEB_SEARCH_KINDS:
            new["web_search"] = entry.get("web_search") is True
            same = all(old.get(k) == new[k] for k in ("kind", "api_key", "model", "base_url"))
            for k in ("web_search_ok", "web_search_checked_at", "web_search_error"):
                if same and k in old:
                    new[k] = old[k]
        # "web search: native / external / off" (kinds without a native search: external / off). An entry
        # without the choice (an older page) keeps what it had: its toggle says native, else a stored external stays
        from .services.web_search import modes_for, provider_mode

        mode = entry.get("web_search_mode")
        if mode is None:
            if new.get("web_search") is True:
                mode = "native"
            elif old.get("kind") == kind and provider_mode(old) == "external":
                mode = "external"
            else:
                mode = "off"
        if mode not in modes_for(kind):
            raise ValueError("Web search: " + ", ".join(modes_for(kind)))
        new["web_search_mode"] = mode
        if kind in WEB_SEARCH_KINDS:
            new["web_search"] = mode == "native" and new["web_search"]
        out.append(new)
    if sum(1 for p in out if p["kind"] == "chatgpt") > 1:
        raise ValueError("Only one ChatGPT provider is possible (there is one ChatGPT sign-in)")
    return out


def public_ai_providers(db: Session) -> list[dict]:
    """The providers for the admin panel: no keys, only whether one is saved (and its last characters)."""
    out = []
    for p in ai_providers(db):
        key = p.get("api_key") or ""
        out.append({k: p.get(k) or "" for k in ("id", "kind", "label", "model", "base_url")}
                   | {"has_key": bool(key), "key_hint": f"…{key[-4:]}" if len(key) > 8 else "",
                      "enabled": provider_enabled(p),
                      # 0.43: web search toggle and the last "Test web search"
                      "web_search": p.get("web_search") is True, "web_search_ok": p.get("web_search_ok"),
                      "web_search_mode": web_search_mode(p),  # native / external / off
                      "web_search_checked_at": p.get("web_search_checked_at"),
                      "web_search_error": p.get("web_search_error"),
                      "reasoning_effort": p.get("reasoning_effort") or "",  # 0.45: "" = not set
                      "send_cover": provider_sends_cover(db, p)})  # 0.46
    return out


def provider_sends_cover(db: Session, provider: dict) -> bool:
    """0.46: the provider's own "Send the cover image". 0.74: every stored provider has the field
    (drop_dead_settings gave the old global value to those without it); one without it sends the cover (the default)."""
    value = provider.get("send_cover")
    return value if isinstance(value, bool) else True


def _settings_of(db: Session, chosen: dict) -> dict:
    from .services.web_search_external import config, configured

    external = config(db) if web_search_mode(chosen) == "external" else {}
    return {
        "ai_provider": chosen["kind"], "ai_api_key": chosen.get("api_key") or "", "ai_model": chosen.get("model") or "",
        "ai_base_url": chosen.get("base_url") or "", "ai_send_cover": provider_sends_cover(db, chosen),
        "_provider_id": chosen["id"], "_provider_label": chosen.get("label") or AI_KINDS[chosen["kind"]],
        "_web_search": web_search_on(chosen, external),  # 0.43: toggle on and the test passed (or external, below)
        "_web_search_mode": web_search_mode(chosen),  # native / external / off
        "_web_search_external": external if configured(external) else None,  # the search service, when it is used
        "_reasoning_effort": chosen.get("reasoning_effort") or None,  # 0.45: None = not sent
    }


def web_search_mode(provider: dict) -> str:
    from .services.web_search import provider_mode

    return provider_mode(provider)


def web_search_on(provider: dict, external: dict | None = None) -> bool:
    from .services.web_search import enabled_for
    from .services.web_search_external import configured

    return enabled_for(provider, external_ready=bool(external) and configured(external))


def record_web_search_test(db: Session, provider_id: str, ok: bool, error: str | None) -> dict:
    """0.43: the result of "Test web search" kept with the provider; a failed test switches web search off."""
    from datetime import UTC, datetime

    providers = [dict(p) for p in ai_providers(db)]
    for p in providers:
        if p["id"] == provider_id:
            p["web_search_ok"], p["web_search_error"] = ok, (error or None)
            p["web_search_checked_at"] = datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            if not ok:
                p["web_search"] = False
    set_setting(db, "ai_providers", providers)
    return next(p for p in public_ai_providers(db) if p["id"] == provider_id)


def provider_chain(db: Session, provider_id: str | None, language: str | None = None) -> list[dict]:
    """The providers to try, as settings for services/ai.py: one the user picked (a real id) alone, else
    (no id or "auto") every switched-on provider in priority order, for ai.with_fallback / ai.ProviderChain.
    ``language`` ("pl"/"en") adds ``_language``. ``_stored``: ai.py looks at the provider again before each question
    (``ai._as_now``). Raises like provider_settings when nothing can be used."""
    if provider_id and provider_id != AUTO_PROVIDER:
        chain = [provider_settings(db, provider_id)]
    else:
        provider_settings(db, None)  # the "not configured" / "all switched off" errors
        chain = [_settings_of(db, p) for p in enabled_ai_providers(db)]
    extra = {"_stored": True}
    if language is not None:
        extra["_language"] = "Polish" if language == "pl" else "English"
    return [s | extra for s in chain]


def provider_settings(db: Session, provider_id: str | None, *, allow_disabled: bool = False) -> dict:
    """The settings services/ai.py works with (ai_provider = the kind, ai_api_key, ai_model, ai_base_url,
    ai_send_cover) for one provider. No id (or "auto"): the first switched-on provider in the priority order.
    A switched-off provider is refused unless ``allow_disabled`` (the admin panel's connection test, so a
    provider can be checked before it is switched on)."""
    from .services.ai import AIError

    providers = enabled_ai_providers(db)
    if provider_id == AUTO_PROVIDER:
        provider_id = None
    if provider_id:
        chosen = next((p for p in ai_providers(db) if p["id"] == provider_id), None)
        if chosen is None:
            raise AIError("Unknown AI provider")
        if not allow_disabled and not provider_enabled(chosen):
            raise AIError("This AI provider is switched off (Admin → Metadata and AI)")
    elif not providers:
        raise AIError("All AI providers are switched off (Admin → Metadata and AI)" if ai_providers(db)
                      else "AI is not configured (Admin → Metadata and AI)")
    else:
        chosen = providers[0]  # the highest priority
    return _settings_of(db, chosen)
