"""Saved articles: an optional library kind (rows of ``articles``, never ``comics``), a read-later section for web pages.

ONE FOLDER = ONE ARTICLE, inside the Articles library: ``<library>/<year>/<YYYY-MM-DD> <title>/`` holding

* ``article.md`` - the readable text as Markdown (YAML front matter: title, source, saved, published, site), its
  pictures stored locally and linked as ``images/<name>``, the page's links kept;
* ``images/`` - the pictures (numbered in their order on the page, one copy per content);
* ``article.json`` - the record the database is rebuilt from (address, dates, where each picture came from);
* the original: ``original.mhtml`` (a page saved from its address or by the bookmarklet), or the file the user
  dropped into the inbox, under its own name (moved here, never renamed or rewritten);
* ``My notes/`` - the users' note (services/own_files.py), when there is one.

Three ways in: a Markdown or MHTML file dropped into the library's inbox folder (``Inbox`` / ``Do zapisania``; the
watcher notices it, ``article_import`` files it), the address field on the Articles page, and the bookmarklet (its
popup sends the page the browser shows). The last two are a deliberate exception to "no content downloads": the
server fetches the one page and its pictures (services/net_fetch.py) only when a user saves it, never follows a
link, never fetches again, and the setting ``article_fetch`` switches every outgoing request off.

An Articles library is always managed (the app writes every article into it): the in-place mode is refused.
"""

from __future__ import annotations

import filecmp
import hashlib
import io
import json
import logging
import os
import re
import secrets
import shutil
import time
import urllib.parse
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, iostats, settings_store
from ..models import KIND_ARTICLE, LIBRARY_IN_PLACE, Article, ArticleState, Library, TrashItem, User, utcnow
from . import article_html as ah
from . import library_disk, out_of_sight
from .atomic import temp_name

log = logging.getLogger(__name__)

LIBRARY_FOLDERS = ("articles", "article", "artykuly", "artykuły")  # folder names that already mean this kind
DEFAULT_FOLDER = "Articles"
# the inbox inside the library: files dropped there are saved as articles. The name follows the install language;
# both are recognized (any case)
INBOX_NAMES = {"en": "Inbox", "pl": "Do zapisania"}
INBOX_FOLDERS = frozenset(n.lower() for n in INBOX_NAMES.values())
IN_PLACE_REFUSED = "An Articles library is always managed: the app writes every article it saves into it"
ONE_LIBRARY = "There is an Articles library already"


def inbox_name(language: str | None = None) -> str:
    if language is None:
        from ..install_language import current

        language = current()
    return INBOX_NAMES.get(language or "en", INBOX_NAMES["en"])


def inbox_of(library_path: str | Path, language: str | None = None) -> Path:
    """The library's inbox folder: one that exists under either name (any case), else the one of ``language`` (default:
    the install language)."""
    root = Path(library_path)
    try:
        for entry in sorted(root.iterdir()):
            if entry.name.lower() in INBOX_FOLDERS and entry.is_dir() and not entry.is_symlink():
                return entry
    except OSError:
        pass
    return root / inbox_name(language)


def article_library(db: Session) -> Library | None:
    """The Articles library new articles go to: the first switched-on one."""
    return db.scalar(select(Library).where(Library.kind == KIND_ARTICLE, Library.is_dump.is_(False),
                                           Library.mode != LIBRARY_IN_PLACE, Library.enabled.is_(True))
                     .order_by(Library.sort_order, Library.id))


def has_library(db: Session) -> bool:
    return db.scalar(select(Library.id).where(Library.kind == KIND_ARTICLE).limit(1)) is not None


MD_NAME = "article.md"
JSON_NAME = "article.json"
MHTML_NAME = "original.mhtml"
IMAGES = "images"
ORIGINAL_DIR = "original"  # a dropped file (and the pictures it links) keeps its own name in here
STAGING = ".rc-article-"  # an article being written: hidden (the scanner and the watcher skip it), renamed when done
DROP_TYPES = {".md": "file-md", ".markdown": "file-md", ".mhtml": "file-mhtml", ".mht": "file-mhtml"}
SOURCES = ("url", "bookmarklet", "file-md", "file-mhtml")
MAX_DROP_BYTES = 80 * 1024 * 1024  # a dropped file read at most this big
INBOX_DEPTH = 3  # files in folders this deep below the inbox are imported too (a note exported with its pictures)
TITLE_CHARS = 80  # of the title in the folder name
JOURNAL = "article"  # the move journal of an article's folder (services/audiobooks.move_folder)
MOVE_ON_DROP_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".svg"})

NOT_FOUND = "Article not found"
NO_LIBRARY = "There is no Articles library: an administrator adds one in Admin → Libraries"
FETCH_OFF = "Fetching pages is switched off (Admin → Libraries → Articles and YouTube)"
NOT_YOURS = "Only an administrator or the person who saved it can do this"
GONE = "The article is not on disk now (missing or in the trash)"
NOT_STORED = "Stopped before the pictures could be stored: press “Store the pictures” again"
PAGE_NOT_KEPT = "The page your browser sent is no longer kept here: open it in the browser and save it again"


def fetch_allowed(db: Session) -> bool:
    return settings_store.get_setting(db, "article_fetch") is not False


# --- where articles live -------------------------------------------------------------------------------------------

def in_area(library: Library | None, path: Path) -> bool:
    return library is not None and library.kind == KIND_ARTICLE and not library.is_dump


def watched_file(library: Library | None, path: Path) -> bool:
    """watcher filter: a dropped file, an article's own files, or a folder (no suffix)."""
    if not in_area(library, path):
        return False
    p = Path(path)
    return p.suffix.lower() in DROP_TYPES or p.name == JSON_NAME or not p.suffix


def _rel_parts(library: Library, path: Path) -> tuple[str, ...]:
    try:
        return Path(path).relative_to(library.path).parts
    except ValueError:
        return ()


def in_inbox(library: Library, path: Path) -> bool:
    parts = _rel_parts(library, path)
    return bool(parts) and parts[0].lower() in INBOX_FOLDERS


def destination(library: Library, saved_at: datetime, title: str) -> Path:
    """``<library>/<year>/<YYYY-MM-DD> <title>`` (the title cut to ``TITLE_CHARS`` and made safe for every file
    system)."""
    from .organizer import _safe_component

    name = _safe_component(f"{saved_at:%Y-%m-%d} {(title or '').strip()[:TITLE_CHARS]}".strip(), reserve=8)
    return Path(library.path) / f"{saved_at:%Y}" / name


def _taken(db: Session) -> Callable[[Path], bool]:
    def check(path: Path) -> bool:
        return db.scalar(select(Article.id).where(Article.path == str(path)).limit(1)) is not None
    return check


def _expect(*paths) -> None:
    from .. import watcher

    watcher.expect([str(p) for p in paths if p])


# --- an article's record -------------------------------------------------------------------------------------------

def _iso(value: datetime | None) -> str | None:
    return value.replace(microsecond=0).isoformat() + "Z" if value else None


def record_of(a: Article, *, images: dict[str, str] | None = None, remote: int | None = None) -> dict:
    """What ``article.json`` holds: the database row's own fields (a lost database is rebuilt from it)."""
    from ..config import APP_VERSION

    old = read_record(Path(a.path)) if a.path else None
    return {"uid": a.uid, "title": a.title, "url": a.url, "site": a.site, "byline": a.byline, "excerpt": a.excerpt,
            "language": a.language, "saved_at": _iso(a.saved_at), "published_at": _iso(a.published_at),
            "source": a.source, "original": a.original_name, "has_mhtml": a.has_mhtml,
            "locked": json.loads(a.locked_fields_json or "[]"),
            "images": images if images is not None else (old or {}).get("images", {}),
            "images_skipped": a.images_skipped,
            "remote_images": remote if remote is not None else (a.remote_images or 0),
            "app": f"RealLibrary {APP_VERSION}"}


def read_record(folder: Path) -> dict | None:
    try:
        data = json.loads((folder / JSON_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_record(folder: Path, data: dict) -> None:
    from .atomic import write_bytes

    write_bytes(folder / JSON_NAME, (json.dumps(data, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))


def folder_stamp(folder: Path) -> str | None:
    """What the article's own files are now (sizes and dates of the text and the record): a scan reads a folder again
    only when it changed. None when it is no article folder."""
    try:
        md, rec = (folder / MD_NAME).stat(), (folder / JSON_NAME).stat()
    except OSError:
        return None
    text = f"{md.st_size}:{md.st_mtime_ns}:{rec.st_size}:{rec.st_mtime_ns}"
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def apply_record(a: Article, rec: dict, folder: Path) -> None:
    """The row from ``article.json`` and ``article.md`` (a scan of a new or changed folder)."""
    a.uid = str(rec.get("uid") or a.uid or uuid.uuid4())[:36]
    a.title = str(rec.get("title") or a.title or folder.name)[:512]
    for key, size in (("url", 2048), ("site", 255), ("byline", 512), ("language", 16)):
        value = rec.get(key)
        setattr(a, key, str(value)[:size] if isinstance(value, str) and value else None)
    a.excerpt = rec.get("excerpt") if isinstance(rec.get("excerpt"), str) else None
    a.url_key = ah.url_key(a.url)
    a.site = ah.site_of(a.url) or a.site  # the list shows the domain; a file without an address: its site's name
    a.saved_at = ah.parse_date(rec.get("saved_at")) or a.saved_at or utcnow()
    a.published_at = ah.parse_date(rec.get("published_at"))
    a.source = rec.get("source") if rec.get("source") in SOURCES else (a.source or "url")
    original = rec.get("original")
    a.original_name = original if isinstance(original, str) and ".." not in Path(original).parts else None
    a.has_mhtml = bool(rec.get("has_mhtml"))
    a.images_skipped = int(rec.get("images_skipped") or 0)
    a.remote_images = int(rec.get("remote_images") or 0)
    locked = rec.get("locked")
    a.locked_fields_json = json.dumps([x for x in locked if x in ("title",)] if isinstance(locked, list) else [])
    try:
        data = (folder / MD_NAME).read_bytes()
    except OSError:
        data = b""
    iostats.record("file_read")
    _fm, body = ah.split_front_matter(data.decode("utf-8", errors="replace"))
    a.word_count = ah.words(body)
    a.content_stamp = hashlib.sha256(data).hexdigest()
    images = rec.get("images") if isinstance(rec.get("images"), dict) else {}
    a.image_count = len(images)
    total = 0
    for d, _ds, names in os.walk(folder):
        for n in names:
            try:
                total += os.lstat(os.path.join(d, n)).st_size
            except OSError:
                continue
    a.total_size = total
    a.stamp = folder_stamp(folder) or ""


# --- writing a new article -----------------------------------------------------------------------------------------

@dataclass
class New:
    """A new article as it is about to be filed."""
    title: str
    markdown: str  # the text, without front matter
    source: str
    url: str | None = None
    byline: str | None = None
    site_name: str | None = None
    excerpt: str | None = None
    language: str | None = None
    saved_at: datetime | None = None
    published_at: datetime | None = None
    mhtml: bytes | None = None  # the MHTML copy of a saved page (written as original.mhtml)
    original: Path | None = None  # a dropped file, moved in under original/<its name>
    assets: tuple[Path, ...] = ()  # pictures next to the dropped file it links: moved with it
    shared: frozenset[Path] = frozenset()  # those of ``assets`` another waiting note links too: copied, not moved
    asset_root: Path | None = None  # the folder those paths are relative to
    remote_images: int = 0


def staging(library: Library) -> Path:
    from .write_guard import guard_write

    path = Path(library.path) / f"{STAGING}{secrets.token_hex(6)}"
    guard_write(path, "save an article")
    path.mkdir(parents=True)
    _expect(path)
    return path


def discard_staging(stage: Path) -> None:
    if stage.name.startswith(STAGING) and stage.is_dir():
        shutil.rmtree(stage, ignore_errors=True)


def _users_files(folder: Path) -> list[Path]:
    """The dropped file and its pictures inside an unfinished article: the only files in it that are the user's. An
    OSError when the folder cannot be listed: unknown is not empty."""
    def failed(exc: OSError) -> None:
        if not isinstance(exc, FileNotFoundError):
            raise exc

    return sorted(Path(d, n) for d, _ds, names in os.walk(folder / ORIGINAL_DIR, onerror=failed) for n in names)


def _give_back(db: Session, folder: Path, base: Path) -> bool:
    """An unfinished article goes: the user's files in it back below ``base`` (under a free name when theirs is taken),
    then the folder with what the app wrote. False: a file could not go back, so the folder stays as it is."""
    from . import safe_move

    try:
        for f in _users_files(folder):
            there = base / f.relative_to(folder / ORIGINAL_DIR)
            if there.is_file() and filecmp.cmp(f, there, shallow=False):
                continue  # only a copy (``New.shared``): the file itself never left
            got = safe_move.move_file(f, base / f.relative_to(folder / ORIGINAL_DIR), db=db)
            log.warning("Article: %s of an unfinished article is back as %s", f.name, got)
    except OSError as exc:
        log.error("Article: the dropped file in %s could not be put back: %s", folder, exc)
        return False
    shutil.rmtree(folder, ignore_errors=True)
    return True


def markdown_file(new: New) -> str:
    fields = {"title": new.title, "source": new.url, "site": new.site_name or ah.site_of(new.url),
              "author": new.byline, "saved": _iso(new.saved_at),
              "published": new.published_at.date().isoformat() if new.published_at else None}
    return ah.front_matter(fields) + (new.markdown or "")


def file_article(db: Session, library: Library, new: New, stage: Path, pictures: ah.Pictures | None, *,
                 user_id: int | None) -> Article:
    """Writes the article's files into ``stage`` (pictures are there already), moves a dropped original in, then
    renames the folder to its place and adds the row. Commits. On a failure everything is taken back: the dropped
    file goes back where it was (under a free name when another file took its name meanwhile) and the folder is
    removed; a folder still holding a file of the user's is kept."""
    from . import safe_move
    from .atomic import write_bytes
    from .audiobooks import _rename_dir, candidates

    saved = new.saved_at or utcnow()
    new.saved_at = saved
    moved: list[tuple[Path, Path, object]] = []  # (from, to, stamp) of the user's files moved in
    target: Path | None = None
    base = (new.asset_root or new.original.parent) if new.original is not None else None  # the dropped file's folder
    try:
        write_bytes(stage / MD_NAME, markdown_file(new).encode("utf-8"))
        if new.mhtml is not None:
            write_bytes(stage / MHTML_NAME, new.mhtml)
        original_name = MHTML_NAME if new.mhtml is not None else None
        if new.original is not None:
            for src in (new.original, *new.assets):
                rel = Path(src).relative_to(base)
                dest = stage / ORIGINAL_DIR / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                if src in new.shared:
                    shutil.copy2(src, dest)
                    continue
                before = safe_move.stamp(src)
                _expect(src)
                got = safe_move.move_file(src, dest, db=db)
                moved.append((Path(src), Path(got), before))
                if src == new.original:
                    original_name = Path(got).relative_to(stage).as_posix()
        a = Article(library_id=library.id, uid=str(uuid.uuid4()), title=(new.title or "Untitled")[:512],
                    url=(new.url or None) and new.url[:2048], url_key=ah.url_key(new.url),
                    site=ah.site_of(new.url) or (new.site_name or "")[:255] or None, byline=(new.byline or None) and new.byline[:512],
                    excerpt=new.excerpt, language=(new.language or None) and new.language[:16], saved_at=saved,
                    published_at=new.published_at, source=new.source, original_name=original_name,
                    has_mhtml=bool(new.mhtml is not None or (original_name or "").lower().endswith((".mhtml", ".mht"))),
                    images_skipped=pictures.skipped if pictures else 0, saved_by=user_id, added_at=utcnow())
        write_record(stage, record_of(a, images=dict(pictures.sources) if pictures else {}, remote=new.remote_images))
        dest = destination(library, saved, a.title)
        dest.parent.mkdir(parents=True, exist_ok=True)
        for cand in candidates(dest, db, _taken(db)):
            _expect(cand)
            try:
                _rename_dir(stage, cand)
            except FileExistsError:
                continue
            target = cand
            break
        if target is None:
            raise OSError(f"No free folder name for {dest}")
        a.path = str(target)
        apply_record(a, read_record(target) or {}, target)
        db.add(a)
        db.commit()
    except BaseException:
        db.rollback()
        home = target or stage
        for src, got, before in reversed(moved):
            now_at = home / Path(got).relative_to(stage) if target is not None else got
            try:
                safe_move.move_back(src, now_at, before, sidecar=False)
            except Exception as exc:  # noqa: BLE001 - logged loudly: the user's file is not where it was
                log.warning("Article: %s could not be put back from %s: %s", src, now_at, exc)
        if home.is_dir() and not _give_back(db, home, base or home.parent) and target is None:
            from .replace import note_leftover  # (a finished folder that stays is an article for the next scan)

            note_leftover(home)
        raise
    audit.record("save article", None, a.title, None, target, article=a.id, source=a.source)
    if moved:  # the folders the dropped files came from, when nothing else is left in them (never the inbox)
        from .folders import prune_empty

        inbox = inbox_of(library.path)
        inbox = inbox.resolve() if any(src.is_relative_to(inbox.resolve()) for src, _g, _b in moved) else inbox
        for folder in sorted({src.parent for src, _got, _before in moved}, key=lambda p: -len(p.parts)):
            prune_empty(folder, inbox)
    return a


# --- the reader ----------------------------------------------------------------------------------------------------

def body_of(a: Article) -> str:
    """The article's Markdown without its front matter (reads the file: only when the article is opened)."""
    path = Path(a.path) / MD_NAME
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise FileNotFoundError(GONE) from exc
    iostats.record("file_read")
    return ah.split_front_matter(data.decode("utf-8", errors="replace"))[1]


def image_file(a: Article, name: str) -> Path:
    if not ah.LOCAL_IMAGE.match(f"{IMAGES}/{name}"):
        raise FileNotFoundError(name)
    path = Path(a.path) / IMAGES / name
    if not path.is_file():
        raise FileNotFoundError(name)
    return path


def original_file(a: Article) -> Path | None:
    if not a.original_name:
        return None
    path = Path(a.path) / a.original_name
    try:
        path.relative_to(a.path)
    except ValueError:
        return None
    return path if path.is_file() else None


# --- per user ------------------------------------------------------------------------------------------------------

def state(db: Session, user_id: int, article_id: int, *, create: bool = False) -> ArticleState | None:
    row = db.get(ArticleState, (user_id, article_id))
    if row is None and create:
        row = ArticleState(user_id=user_id, article_id=article_id)
        db.add(row)
    return row


def set_read(db: Session, user_id: int, a: Article, read: bool) -> ArticleState:
    row = state(db, user_id, a.id, create=True)
    row.read_at = (row.read_at or utcnow()) if read else None
    row.updated_at = utcnow()
    return row


def set_progress(db: Session, user_id: int, a: Article, share: float, *, finished_at: float = 0.98) -> ArticleState:
    """How far a user got (0..1, the reader's scroll or an e-reader's KOSync percentage); the end marks it read."""
    row = state(db, user_id, a.id, create=True)
    row.percentage = max(0.0, min(1.0, float(share)))
    if row.percentage >= finished_at and row.read_at is None:
        row.read_at = utcnow()
    row.updated_at = utcnow()
    return row


def can_change(user: User, a: Article) -> bool:
    return bool(user.is_admin or (a.saved_by is not None and a.saved_by == user.id))


def find_by_url(db: Session, url: str | None) -> Article | None:
    key = ah.url_key(url)
    if not key:
        return None
    return db.scalar(select(Article).where(Article.url_key == key, Article.trashed.is_(False),
                                           Article.missing.is_(False)).order_by(Article.id.desc()).limit(1))


def set_title(db: Session, a: Article, title: str) -> None:
    title = " ".join((title or "").split())[:512]
    if not title:
        raise ValueError("A title is required")
    a.title = title
    locked = set(json.loads(a.locked_fields_json or "[]")) | {"title"}
    a.locked_fields_json = json.dumps(sorted(locked))
    folder = Path(a.path)
    if not a.trashed and not a.missing and folder.is_dir():
        _expect(folder / JSON_NAME)
        write_record(folder, record_of(a))
        a.stamp = folder_stamp(folder) or a.stamp
    a.updated_at = utcnow()


# --- from a page, a Markdown file, an MHTML file -------------------------------------------------------------------

def from_page(page_html: str, url: str | None, pictures: ah.Pictures | None, resolve: ah.Resolver | None, *,
              have: Callable[[str], bool] | None = None, source: str = "url",
              title_hint: str | None = None) -> tuple[New, str]:
    """A web page (as the browser had it, or fetched, or an MHTML's main part) as a new article: the readable text
    with its pictures stored through ``pictures``. Returns (the article, the page prepared for the MHTML copy).
    Raises ValueError when the page holds nothing readable."""
    info = ah.page_info(page_html, url)
    prepared = ah.prepare(page_html, url, have)
    found = ah.extract(prepared, url, info)
    content, remote = ah.localize(found.content_html, pictures, resolve)
    markdown = ah.to_markdown(ah.sanitize(content))
    title = " ".join((found.title or (title_hint or "").strip() or ah.site_of(url) or "Untitled").split())
    opening = ah.heading(markdown.partition("\n")[0])
    if opening:  # "<title>" often carries the site's name ("Title | Site"): the page's own heading is cleaner
        title = ah.page_title(title, opening[1])
    markdown = _without_title_heading(markdown, title)
    if not ah.words(markdown) and "![" not in markdown:  # nested too deep to be read
        raise ValueError("No readable text found on the page")
    return New(title=title[:512], markdown=markdown, source=source, url=url, byline=found.byline,
               site_name=found.site_name, excerpt=(found.excerpt or "")[:1000] or None, language=found.language,
               published_at=found.published_at, remote_images=remote), prepared


def _without_title_heading(markdown: str, title: str) -> str:
    """The reader shows the title above the text: a first heading that repeats it goes."""
    lines = markdown.lstrip("\n").split("\n")
    head = ah.heading(lines[0])
    if head and _fold(head[1]) == _fold(title):
        return "\n".join(lines[1:]).lstrip("\n")
    return markdown


def _fold(text: str) -> str:
    return " ".join("".join(ch for ch in (text or "").casefold() if ch.isalnum() or ch.isspace()).split())


def _local_picture(src: str, base: Path, root: Path) -> Path | None:
    """The file below ``root`` (the inbox) that a note in ``base`` links as a picture by a relative address."""
    rel = urllib.parse.unquote(src.split("#", 1)[0].split("?", 1)[0])
    try:
        path = (base / rel).resolve()
        path.relative_to(root.resolve())
        good = path.suffix.lower() in MOVE_ON_DROP_IMAGE_EXTS and path.is_file()
    except (ValueError, OSError):
        return None
    return path if good else None


def _local_resolver(base: Path, root: Path, used: list[Path]) -> ah.Resolver:
    """Pictures a dropped Markdown file links by a relative address (``_local_picture``); one that is not there is
    refused, so the article says how many are missing."""
    def resolve(src: str) -> bytes | None:
        if ah.is_web(src):
            return None
        path = _local_picture(src, base, root)
        if path is None:
            raise ah.Refused("no such picture in the inbox")
        if path.stat().st_size > ah.MAX_IMAGE_BYTES:
            raise ah.Refused("too big")
        data = path.read_bytes()
        if path not in used:
            used.append(path)
        return data
    return resolve


def _waiting(inbox: Path) -> Iterable[Path]:
    """The files in the inbox that can become an article."""
    for dirpath, dirs, names in os.walk(inbox):
        depth = len(Path(dirpath).relative_to(inbox).parts)
        dirs[:] = [d for d in dirs if not d.startswith(".") and depth < INBOX_DEPTH]
        for name in names:
            p = Path(dirpath) / name
            if not name.startswith(".") and p.suffix.lower() in DROP_TYPES and not p.is_symlink():
                yield p


# the pictures each waiting note links, with the note's size and date then: read once, not again for every other note
_LINKS: dict[str, tuple[tuple[int, int], frozenset[Path]]] = {}


def _linked_elsewhere(note: Path, inbox: Path) -> set[Path]:
    """The pictures that another Markdown file waiting in the inbox links."""
    out: set[Path] = set()
    seen: dict[str, tuple[tuple[int, int], frozenset[Path]]] = {}
    for other in _waiting(inbox):
        if DROP_TYPES[other.suffix.lower()] != "file-md" or other.resolve() == note.resolve():
            continue
        try:
            st = other.stat()
            stamp, known = (st.st_size, st.st_mtime_ns), _LINKS.get(str(other))
            if known is None or known[0] != stamp:
                text = other.read_bytes()[: ah.MAX_MARKDOWN_BYTES].decode("utf-8-sig", errors="replace")
                known = (stamp, frozenset(p for src in ah.picture_addresses(ah.split_front_matter(text)[1])
                                          if (p := _local_picture(src, other.parent, inbox)) is not None))
        except Exception as exc:  # noqa: BLE001 - its own import says what is wrong with it
            log.debug("Pictures of the waiting note %s not known: %s", other, exc)
            continue
        seen[str(other)] = known
        out |= known[1]
    _LINKS.clear()
    _LINKS.update(seen)
    return out


_WIKI_LINK = re.compile(r"\[\[(?:[^\[\]|]*\|)?([^\[\]|]*)\]\]")  # "[[Jane Doe]]", "[[people/jane|Jane Doe]]"


HEADER_VALUES = 200  # how much of a list in a note's header is looked at


def _plain(value) -> list:
    """The texts, numbers and dates of a header field, the lists in it opened. A few lines of YAML can say "ten of
    those" of a list that says the same of the next one, or name the list itself: never more than ``HEADER_VALUES``."""
    out, waiting = [], [value]
    for _ in range(HEADER_VALUES):
        if not waiting:
            break
        item = waiting.pop()
        if isinstance(item, list):
            waiting += reversed(item[:HEADER_VALUES])
        elif isinstance(item, (str, int, float, date)):
            out.append(item)
    return out


def from_markdown(path: Path, inbox: Path, pictures: ah.Pictures) -> New:
    """A dropped Markdown file: its front matter (title, source / url, author, created / saved, published / date,
    language), its text, the pictures next to it that it links (copied into the article; the files move with it, those
    another waiting note links too with the last of them).
    Pictures with web addresses stay links: a dropped file never makes the server fetch anything."""
    data = path.read_bytes()[: ah.MAX_MARKDOWN_BYTES]
    text = data.decode("utf-8-sig", errors="replace")
    fm, body = ah.split_front_matter(text)
    used: list[Path] = []
    html, remote = ah.localize(ah.markdown_html(body), pictures, _local_resolver(path.parent, inbox, used))
    markdown = ah.to_markdown(ah.sanitize(html))

    def field(*names):
        for n in names:
            v = fm.get(n)
            values = _plain(v)
            v = ", ".join(str(x) for x in values if x) if isinstance(v, list) else values[0] if values else None
            if v not in (None, ""):
                return v
        return None

    root = inbox.resolve()
    assets = tuple(p for p in used if p != path.resolve())
    title = str(field("title") or ah.first_heading(body) or path.stem)
    url = field("source", "url", "link", "original_url", "canonical")
    url = str(url) if url and ah.is_web(str(url)) else None
    saved = ah.parse_date(field("saved", "created", "clipped", "date_saved", "saved_at"))
    if saved is None:
        saved = datetime.fromtimestamp(path.stat().st_mtime, UTC).replace(tzinfo=None)
    byline = field("author", "authors", "byline")
    byline = _WIKI_LINK.sub(r"\1", str(byline)) if byline else None
    lang = field("lang", "language")
    return New(title=" ".join(title.split())[:512], markdown=_without_title_heading(markdown, title), source="file-md",
               url=url, byline=str(byline)[:512] if byline else None, site_name=field("site", "site_name"),
               excerpt=str(field("description", "excerpt", "summary") or "")[:1000] or None,
               language=str(lang)[:16] if lang else None, saved_at=min(saved, utcnow()),
               published_at=ah.parse_date(field("published", "date", "pubdate", "published_at")),
               original=path.resolve(), assets=assets, asset_root=root, remote_images=remote,
               shared=frozenset(assets) & _linked_elsewhere(path, inbox) if assets else frozenset())


def from_mhtml(path: Path, pictures: ah.Pictures) -> New:
    """A dropped MHTML file: its page as an article, the pictures from its own parts (no request)."""
    from . import mhtml

    arc = mhtml.parse(path.read_bytes())

    def resolve(src: str) -> bytes | None:
        hit = arc.resources.get(src) or arc.resources.get(urllib.parse.unquote(src))
        return hit[1] if hit else None

    new, _prepared = from_page(arc.html, arc.url, pictures, resolve, have=lambda u: u in arc.resources,
                               source="file-mhtml", title_hint=arc.title or path.stem)
    saved = arc.date or datetime.fromtimestamp(path.stat().st_mtime, UTC).replace(tzinfo=None)
    new.saved_at = min(saved, utcnow())
    new.original = path
    return new


def import_file(db: Session, library: Library, path: Path, *, user_id: int | None = None) -> Article:
    """A file dropped into the inbox, filed as an article (the file moves into it, unchanged). Raises ValueError
    (not an article: unreadable, empty) or OSError."""
    kind = DROP_TYPES.get(path.suffix.lower())
    if kind is None:
        raise ValueError(f"Not a Markdown or MHTML file: {path.name}")
    if path.stat().st_size > MAX_DROP_BYTES:
        raise ValueError(f"The file is too big to read as an article: {path.name}")
    iostats.record("file_read")
    stage = staging(library)
    pictures = ah.Pictures(stage / IMAGES)
    try:
        new = from_markdown(path, inbox_of(library.path), pictures) if kind == "file-md" else from_mhtml(path, pictures)
    except BaseException:
        discard_staging(stage)
        raise
    return file_article(db, library, new, stage, pictures, user_id=user_id)


# --- scans (listings + stat; a folder's files are read only when they changed) --------------------------------------

# inbox files whose import failed, with what they were then (size, mtime): asked again only once they change (or after
# a restart), not at every scan
_FAILED: dict[str, tuple[int, int]] = {}


def inbox_files(library: Library) -> tuple[list[Path], list[tuple[Path, os.stat_result]]]:
    """(the files in the inbox ready to import, those still being copied). A file whose import failed waits until it
    changes."""
    from .scanner import still_being_written

    inbox = inbox_of(library.path)
    ready: list[Path] = []
    busy: list[tuple[Path, os.stat_result]] = []
    if not inbox.is_dir():
        return ready, busy
    now = time.time()
    for p in _waiting(inbox):
        try:
            st = p.stat()
        except OSError:
            continue
        if _FAILED.get(str(p)) == (st.st_size, st.st_mtime_ns):
            continue
        (busy.append((p, st)) if still_being_written(st, now) else ready.append(p))
    return sorted(ready), busy


def scan_library(db: Session, library: Library, *, progress=None, force: bool = False) -> dict:
    """New, changed and gone article folders; files waiting in the inbox are handed to ``article_import``."""
    from .scanner import note_copying

    stats = {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0}
    root = Path(library.path)
    if not root.is_dir():
        stats["skipped"] = True
        return stats
    known = {a.path: a for a in db.scalars(select(Article).where(Article.library_id == library.id,
                                                                  Article.trashed.is_(False)))}
    unlisted: set[str] = set()
    folders = out_of_sight.record_folders(root, JSON_NAME, unlisted, leave=INBOX_FOLDERS)
    live = [a for a in known.values() if not a.missing]
    # an empty mount point must not mark every article missing
    if (not folders and len(live) > 3) or library_disk.away(db, library):
        log.warning("Articles in %s look unmounted (nothing found, %d known): skipped", root, len(live))
        stats["skipped"] = True
        return stats
    if unlisted:
        stats["errors"] += len(unlisted)
        log.warning("Articles in %s: %d folder(s) could not be read, the articles there stay as they are: %s", root,
                    len(unlisted), ", ".join(sorted(unlisted)[:5]))
    found = {str(f) for f in folders}
    for path, a in known.items():
        if path not in found and not a.missing and not out_of_sight.hides(unlisted, path, ()):
            a.missing = True
            stats["missing"] += 1
    db.commit()
    for i, folder in enumerate(folders, 1):
        stats["seen"] += 1
        stamp = folder_stamp(folder)
        row = known.get(str(folder))
        if row is not None and row.stamp == stamp and not row.missing and not force:
            continue
        rec = read_record(folder)
        if rec is None:
            stats["errors"] += 1
            continue
        if progress:
            progress(f"{library.name}: {folder.name} ({i}/{len(folders)})")
        try:
            if row is None and rec.get("uid"):  # moved by hand: the same article under its old row keeps its id
                row = db.scalar(select(Article).where(Article.uid == str(rec["uid"]), Article.missing.is_(True),
                                                      Article.trashed.is_(False)).limit(1))
                if row is not None:
                    log.info("Article re-attached: %s -> %s", row.path, folder)
            if row is None:
                row = Article(library_id=library.id, path=str(folder), added_at=utcnow())
                db.add(row)
            row.path, row.library_id, row.missing = str(folder), library.id, False
            apply_record(row, rec, folder)
            db.commit()
            stats["new_or_changed"] += 1
        except Exception as exc:  # noqa: BLE001 - one broken folder never stops the scan
            db.rollback()
            log.warning("Article folder %s skipped: %s", folder, exc)
            stats["errors"] += 1
    ready, busy = inbox_files(library)
    for path, st in busy:
        note_copying(path, st)
    if busy:
        stats["copying"] = len(busy)
    if ready:
        from .. import jobs

        jobs.enqueue("article_import", {"paths": [str(p) for p in ready]})
        stats["inbox"] = len(ready)
    return stats


def scan_paths(db: Session, libraries: list[Library], paths: Iterable[Path]) -> dict:
    """The watcher's paths in the Articles library: the library is looked at once (only changed folders read)."""
    from .scanner import library_for_path

    roots: dict[int, Library] = {}
    for path in paths:
        library = library_for_path(libraries, Path(path))
        if library is not None and in_area(library, Path(path)) and library.enabled:
            roots[library.id] = library
    total = {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0}
    for library in roots.values():
        stats = scan_library(db, library)
        for k in total:
            total[k] += stats.get(k, 0)
    return total


def run_import(db: Session, ctx, params: dict) -> str:
    """The job ``article_import``: files dropped into the inbox, one article each (the file moves into it)."""
    from .. import jobs

    done = failed = 0
    paths = [Path(p) for p in jobs.rest_only(params, params.get("paths") or [])]
    ctx.update(total=len(paths), progress=0)
    libraries = list(db.scalars(select(Library).where(Library.kind == KIND_ARTICLE)))
    from .scanner import library_for_path, still_being_written

    for i, path in enumerate(paths, 1):
        jobs.yield_point(ctx, [str(p) for p in paths[i - 1:]], db, done={"done": done, "failed": failed})
        ctx.update(progress=i - 1, message=path.name)
        library = library_for_path(libraries, path)
        if library is None or not library.enabled or library.in_place or not in_inbox(library, path):
            continue
        try:
            st = path.stat()
        except OSError:
            continue  # imported already, or taken away
        if still_being_written(st):
            from .scanner import note_copying

            note_copying(path, st)
            continue
        try:
            a = import_file(db, library, path)
            done += 1
            log.info("Article saved from %s: %s (id %s)", path.name, a.title, a.id)
        except Exception as exc:  # noqa: BLE001 - one file never stops the others; the user sees it in the log
            db.rollback()
            failed += 1
            _FAILED[str(path)] = (st.st_size, st.st_mtime_ns)
            log.warning("Article from %s not saved (tried again once the file changes): %s", path.name, exc)
            ctx.fail_item(str(path), str(exc)[:300])
    ctx.update(progress=len(paths))
    n = jobs.tally(ctx, done=done, failed=failed)
    return f"Articles saved: {n['done']}, failed: {n['failed']}"


# --- trash ---------------------------------------------------------------------------------------------------------

def _trash_dest(db: Session, library: Library, src: Path) -> Path:
    from .organizer import _safe_component

    root = settings_store.trash_dir(db)
    try:
        return root / _safe_component(library.name) / src.relative_to(library.path)
    except ValueError:
        return root / src.name


def _files_of(folder: Path) -> list[str]:
    return sorted(Path(d, n).relative_to(folder).as_posix() for d, _ds, ns in os.walk(folder) for n in ns)


def forget(db: Session, a: Article) -> None:
    """An article whose folder is no longer on disk (deleted outside the app) is simply removed. Refused while its
    library is not there either: then the disk is away (its mount point may hold something else), and the article with
    its read states comes back with it. Commits."""
    if not out_of_sight.really_gone(Path(a.path), Path(a.library.path)) or library_disk.away(db, a.library):
        raise FileNotFoundError(GONE)
    audit.record("forget", None, a.title, a.path, None, article=a.id)
    db.delete(a)
    db.commit()


def trash(db: Session, a: Article, reason: str = "manual") -> TrashItem:
    """The article's folder into the trash (its notes inside go with it); the row stays hidden (id and read states
    kept) for a restore. Commits; a failed commit moves the folder back."""
    from .audiobooks import move_folder

    if a.trashed:
        item = db.scalar(select(TrashItem).where(TrashItem.article_id == a.id).order_by(TrashItem.id.desc()))
        if item is not None:
            return item
        raise FileNotFoundError("Already in the trash")
    src = Path(a.path)
    if not src.is_dir():
        raise FileNotFoundError(GONE)
    library = a.library
    files = _files_of(src)
    _expect(src)
    move = move_folder(src, _trash_dest(db, library, src), db=db, audiobook_id=a.id, kind=JOURNAL, taken=_taken(db))
    iostats.record("file_move")
    try:
        item = TrashItem(comic_id=None, article_id=a.id, original_path=str(src), trash_path=str(move.target),
                         file_name=src.name, file_size=a.total_size, library_name=library.name, reason=reason,
                         trashed_at=utcnow(), progress_json="[]",
                         snapshot_json=json.dumps({"series": a.site or "", "title": a.title, "format": "article",
                                                   "article": True, "files": files}, ensure_ascii=False))
        db.add(item)
        a.trashed, a.missing, a.path = True, True, str(move.target)
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    audit.record("trash", None, src.name, src, move.target, reason=reason, article=a.id)
    from .folders import prune_empty

    prune_empty(src.parent, Path(library.path))
    return item


def _snapshot(item: TrashItem) -> dict:
    try:
        data = json.loads(item.snapshot_json or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _listed_files(item: TrashItem) -> list[Path]:
    root = Path(item.trash_path)
    snap = _snapshot(item)
    rels = snap.get("files") if isinstance(snap.get("files"), list) else None
    if rels is None:
        return [Path(d, n) for d, _ds, ns in os.walk(root) for n in ns]
    return [root / r for r in rels if isinstance(r, str) and ".." not in Path(r).parts and not r.startswith("/")]


def restore(db: Session, item: TrashItem) -> Article | None:
    """An article back where it was (the row comes back with its id and read states; when the row is gone only the files,
    and a scan makes a new one). Commits."""
    from .audiobooks import _prune, move_folder
    from .trash import media_row, put_files_back

    a = media_row(db, item)
    if a is None:
        return put_files_back(db, item)
    src = Path(item.trash_path)
    if not src.is_dir():
        raise FileNotFoundError(f"No longer in the trash: {src}")
    dest = Path(item.original_path)
    _expect(dest)
    move = move_folder(src, dest, db=db, audiobook_id=a.id, kind=JOURNAL, taken=_taken(db))
    iostats.record("file_move")
    try:
        a.trashed, a.missing, a.path = False, False, str(move.target)
        a.stamp = folder_stamp(move.target) or a.stamp
        db.delete(item)
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    if src.is_dir():
        _prune(src)
    audit.record("restore", None, src.name, src, move.target, article=a.id)
    return a


def delete_files(item: TrashItem) -> int:
    """Deletes a trashed article's files for good (exactly those listed when it was trashed). Bytes freed. Its EPUB
    in the data folder goes too."""
    from .audiobooks import _prune

    path = Path(item.trash_path)
    freed = 0
    if path.is_dir():
        for f in _listed_files(item):
            try:
                if f.is_file() or f.is_symlink():
                    freed += f.lstat().st_size
                    f.unlink()
            except FileNotFoundError:
                continue
        _prune(path)
    if item.article_id:
        drop_epub(item.article_id)
    return freed


def recover_moves(db: Session) -> int:
    """At startup: an article's trip to the trash and back that a crash left half done is finished or undone."""
    from .audiobooks import recover_moves as recover

    def done(data: dict) -> bool:
        aid = data.get(f"{JOURNAL}_id")
        row = db.get(Article, aid) if aid else None
        return row is not None and row.path == (data.get("target") or "")

    return recover(db, done=done, kind=JOURNAL) + recover_staging(db)


def recover_staging(db: Session) -> int:
    """At startup: an article a crash left half written (its hidden folder) goes; a dropped file already moved into it
    is the user's and goes back to the inbox, where the next scan imports it. A folder whose file cannot go back
    stays and is listed in Admin -> Diagnostics."""
    from .replace import note_leftover

    count = 0
    for library in db.scalars(select(Library).where(Library.kind == KIND_ARTICLE, Library.is_dump.is_(False))).all():
        if library.in_place:
            continue
        try:
            stages = [Path(e.path) for e in os.scandir(library.path)
                      if e.name.startswith(STAGING) and e.is_dir(follow_symlinks=False)]
        except OSError:
            continue  # not mounted now: the next start looks again
        for stage in stages:
            if _give_back(db, stage, inbox_of(library.path)):
                count += 1
            else:
                db.commit()  # note_leftover writes in a session of its own
                note_leftover(stage)
    return count


def epub_dir() -> Path:
    from ..config import get_config

    return get_config().data_dir / "articles" / "epub"


def drop_epub(article_id: int) -> None:
    folder = epub_dir()
    if folder.is_dir():
        for f in folder.glob(f"{article_id}-*.epub"):
            f.unlink(missing_ok=True)


# --- the original page, shown in a sandboxed tab -------------------------------------------------------------------

_ARCHIVES: dict[str, tuple[tuple[int, int], object]] = {}


def archive_of(a: Article):
    """The parsed MHTML original (kept for the two most recent: a page and its parts are asked one after another)."""
    from . import mhtml

    path = original_file(a)
    if path is None or not a.has_mhtml:
        raise FileNotFoundError("This article has no saved page")
    st = path.stat()
    key, stamp = str(path), (st.st_size, st.st_mtime_ns)
    hit = _ARCHIVES.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    iostats.record("file_read")
    arc = mhtml.parse(path.read_bytes())
    while len(_ARCHIVES) >= 2:
        _ARCHIVES.pop(next(iter(_ARCHIVES)))
    _ARCHIVES[key] = (stamp, arc)
    return arc


def original_page(a: Article) -> tuple[str, list[str]]:
    """The saved page's HTML with its pictures and style sheets pointing at ``part/<n>`` (the n-th address of the
    list returned, from 1): nothing in it loads from the web, no script is left."""
    from lxml import html as lhtml

    arc = archive_of(a)
    page = ah.prepare(arc.html, arc.url, have=lambda u: u in arc.resources)
    doc = lhtml.document_fromstring(page)
    order: list[str] = []

    def part(url: str) -> str | None:
        if url not in arc.resources:
            return None
        if url not in order:
            order.append(url)
        return f"part/{order.index(url) + 1}"

    for el in doc.xpath("//base"):
        el.drop_tree()
    for img in doc.xpath("//img|//source|//input[@type='image']"):
        target = part(img.get("src") or "")
        if target:
            img.set("src", target)
        else:
            img.attrib.pop("src", None)
        img.attrib.pop("srcset", None)
    for link in doc.xpath("//link"):
        rel = (link.get("rel") or "").lower()
        target = part(link.get("href") or "") if "stylesheet" in rel else None
        if target:
            link.set("href", target)
        else:
            link.drop_tree()
    for el in doc.xpath("//iframe|//frame|//object|//embed"):
        el.drop_tree()
    return lhtml.tostring(doc, encoding="unicode", doctype="<!DOCTYPE html>"), order


def original_part(a: Article, url: str) -> tuple[str, bytes]:
    arc = archive_of(a)
    hit = arc.resources.get(url)
    if hit is None:
        raise FileNotFoundError("No such part")
    return hit


# --- saving a page (the address field, the bookmarklet) and storing pictures later -----------------------------------

SAVE_SECONDS = 180  # one saving, the page and every picture
PICTURE_TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp",
                 ".avif": "image/avif", ".svg": "image/svg+xml"}
INCOMING = "incoming"  # <data>/articles/incoming: the page a bookmarklet sent, until its job has saved it
INCOMING_DAYS = 2  # after a save that failed the page waits this long for "Retry"


def incoming_dir() -> Path:
    from ..config import get_config

    return get_config().data_dir / "articles" / INCOMING


def keep_incoming(html: str) -> str:
    """The page the browser sent, kept for the job (a file in the data folder, never the job's parameters)."""
    from .atomic import write_bytes

    folder = incoming_dir()
    folder.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for old in folder.glob("*.html"):  # left by a job that never ran or failed
        try:
            if now - old.stat().st_mtime > INCOMING_DAYS * 86400:
                old.unlink()
        except OSError:
            continue
    name = f"{secrets.token_hex(12)}.html"
    write_bytes(folder / name, html.encode("utf-8"))
    return name


def incoming_page(name: str | None) -> Path | None:
    if not name or "/" in name or "\\" in name or not name.endswith(".html"):
        return None
    return incoming_dir() / name


def _web_resolver(fetcher, used: dict[str, tuple[str, bytes]], page_url: str | None = None) -> ah.Resolver:
    """Pictures from the web (only while fetching is allowed), remembered for the MHTML copy; asked with the page's
    origin as the Referer (``net_fetch.referer_for``: sites with hotlink protection refuse them without it)."""
    from .net_fetch import referer_for

    referer = referer_for(page_url)

    def resolve(src: str) -> bytes | None:
        if not ah.is_web(src):
            return None
        got = fetcher.get(src, kind="image", max_bytes=ah.MAX_IMAGE_BYTES, referer=referer)
        used[src] = (got.content_type or "application/octet-stream", got.body)
        return got.body
    return resolve


def save_page(db: Session, library: Library, url: str, *, html: str | None = None, title: str | None = None,
              source: str = "url", user_id: int | None = None, fetcher=None) -> Article:
    """A web page as a new article: the page from the browser (``html``, the bookmarklet) or fetched now, its pictures
    fetched (only while ``article_fetch`` allows: else they stay links), the readable text, and the MHTML copy of the
    page with the pictures it got. ``fetcher``: the requests' client (tests pass one without network). Raises
    net_fetch.Refused / FetchError, ValueError (nothing readable, fetching off without a page) or OSError."""
    from . import mhtml, net_fetch

    allowed = fetch_allowed(db)
    net_fetch.check_url(url)  # only a web address is ever recorded or asked
    if html is None and not allowed:
        raise ValueError(FETCH_OFF)
    own = fetcher is None and allowed
    if own:
        fetcher = net_fetch.Fetcher(deadline=time.monotonic() + SAVE_SECONDS)
    try:
        base = url
        if html is None:
            page = fetcher.get(url, kind="page", max_bytes=ah.MAX_HTML_CHARS)
            html, base = page.text(), page.url
            if why := ah.redirect_stub(html):  # still a stop on the way (a script, a long refresh): no article
                raise ValueError(f"The page is only a redirect ({why}): save the address it leads to instead")
        used: dict[str, tuple[str, bytes]] = {}
        resolve = _web_resolver(fetcher, used, base) if allowed and fetcher is not None else None
        stage = staging(library)
        pictures = ah.Pictures(stage / IMAGES)
        try:
            new, prepared = from_page(html, base, pictures, resolve, source=source, title_hint=title)
            new.url = url if source == "bookmarklet" else base
            new.saved_at = utcnow()
            resources = [(src, ctype, data) for src, (ctype, data) in used.items()]
            new.mhtml = mhtml.build(prepared, base, new.title, new.saved_at, resources)
        except BaseException:
            discard_staging(stage)
            raise
        return file_article(db, library, new, stage, pictures, user_id=user_id)
    finally:
        if own:
            fetcher.close()


@contextmanager
def _files_held(ctx=None) -> Iterator[None]:
    """FILES_LOCK and DUMP_LOCK for a short write: nobody moves the article meanwhile. No write may be open. A job that
    is stopped while another one moves files does not write (ValueError; JobStopped for the user's Stop)."""
    from .. import jobs, locks

    while not locks.FILES_LOCK.acquire(timeout=1.0):
        jobs.check_stop(ctx)
        if jobs.ending(ctx):
            raise ValueError(NOT_STORED)
    try:
        with locks.background_hold():
            yield
    finally:
        locks.FILES_LOCK.release()


def _with_pictures(data: bytes, pictures: ah.Pictures, resolve: ah.Resolver) -> tuple[bytes, int]:
    """The article's text with its web pictures stored, and how many are still links."""
    text = data.decode("utf-8", errors="replace")
    body = ah.split_front_matter(text)[1]
    html, remote = ah.localize(ah.markdown_html(body), pictures, resolve, stored=True)
    return (text[: len(text) - len(body)] + ah.to_markdown(ah.sanitize(html))).encode("utf-8"), remote


def store_pictures(db: Session, a: Article, *, fetcher=None, ctx=None) -> tuple[int, int]:
    """"Store the pictures": the pictures the text still links by a web address are fetched now and stored in the
    article (the text then points at them). Returns (stored, left as links). Raises ValueError when fetching is off,
    FileNotFoundError when the article is gone, also when it went to the trash while the pictures were fetched. A text
    another program saved meanwhile stays: the fetched pictures go into that one, nothing more is fetched for it."""
    from .. import jobs
    from . import net_fetch
    from .atomic import write_bytes

    if not fetch_allowed(db):
        raise ValueError(FETCH_OFF)
    folder = Path(a.path)
    if a.trashed or a.missing or not folder.is_dir():
        raise FileNotFoundError(GONE)
    data = (folder / MD_NAME).read_bytes()
    rec = read_record(folder) or {}
    pictures = ah.Pictures(folder / IMAGES)
    pictures.load(rec.get("images") if isinstance(rec.get("images"), dict) else {})
    before = len(pictures.names)
    fetched: dict[str, tuple[str, bytes]] = {}
    own = fetcher is None
    if own:
        fetcher = net_fetch.Fetcher(deadline=time.monotonic() + SAVE_SECONDS)
    try:
        _expect(folder / IMAGES, folder / MD_NAME, folder / JSON_NAME)
        text, remote = _with_pictures(data, pictures, _web_resolver(fetcher, fetched, a.url))
    finally:
        if own:
            fetcher.close()
    db.commit()
    with _files_held(ctx):
        # a name the user gave it meanwhile goes into article.json below, not the one read before the pictures came
        if not jobs._fresh(db, a) or a.trashed or a.missing or Path(a.path) != folder or not (folder / MD_NAME).is_file():
            raise FileNotFoundError(GONE)
        while (now := (folder / MD_NAME).read_bytes()) != data:
            data, pictures.skipped = now, 0
            text, remote = _with_pictures(data, pictures, lambda src: fetched.get(src, (None, None))[1])
        stored = len(pictures.names) - before
        if stored:
            write_bytes(folder / MD_NAME, text)
        a.images_skipped = pictures.skipped
        rec_new = record_of(a, images=dict(pictures.sources), remote=remote)
        write_record(folder, rec_new)
        apply_record(a, rec_new, folder)
        a.updated_at = utcnow()
        db.commit()
    return stored, remote


def run_fetch(db: Session, ctx, params: dict) -> str:
    """The job ``article_fetch`` (media lane, the user's request): a page saved from its address or from the
    bookmarklet's page (``incoming``), or ``article_id``'s pictures stored. Logs problems at WARNING."""
    from . import net_fetch

    library = article_library(db)
    user_id = params.get("user_id")
    if params.get("article_id"):
        a = db.get(Article, int(params["article_id"]))
        if a is None or a.trashed:
            raise ValueError(NOT_FOUND)
        ctx.update(total=1, progress=0, message=a.title)
        try:
            stored, left = store_pictures(db, a, ctx=ctx)
        except (net_fetch.Refused, net_fetch.FetchError, ValueError, OSError) as exc:
            log.warning("Article %s: pictures not stored: %s", a.id, exc)
            raise
        ctx.update(progress=1)
        return f"Pictures stored: {stored}, left as links: {left}"
    if library is None:
        raise ValueError(NO_LIBRARY)
    url = str(params.get("url") or "")
    incoming = incoming_page(params.get("incoming"))
    html = None
    if incoming is not None:
        try:
            html = incoming.read_text(encoding="utf-8")
        except FileNotFoundError:  # saved already, or too old. Never the address instead: the server gets another
            raise ValueError(PAGE_NOT_KEPT) from None  # page than the browser showed (a login page, a paywall)
    ctx.update(total=1, progress=0, message=ah.site_of(url) or url[:80])
    try:
        a = save_page(db, library, url, html=html, title=params.get("title"),
                      source="bookmarklet" if params.get("bookmarklet") else "url", user_id=user_id)
    except (net_fetch.Refused, net_fetch.FetchError, ValueError, OSError) as exc:
        log.warning("Article from %s not saved: %s", ah.site_of(url) or "an address", exc)
        raise
    if incoming is not None:
        incoming.unlink(missing_ok=True)
    ctx.update(progress=1)
    ctx.result_extra = {"article_id": a.id}  # "Open it" in the window that saved the page
    log.info("Article saved: %s (id %s, %s, %d pictures)", a.title, a.id, a.site or "-", a.image_count)
    return f"Saved: {a.title}"


# --- the EPUB for e-readers (download, OPDS, KOSync / CrossPoint, Send to Kindle) ----------------------------------

EPUB_GENERATOR = "RealLibrary article"
EPUB_FORMAT = "1"  # goes up when the EPUB of the same text changes: a new file (and a new KOSync id) only then
EPUB_CORE_PICTURES = (".jpg", ".jpeg", ".png", ".gif", ".svg")  # EPUB 3.2 core media types; others are converted


def _epub_stamp(a: Article) -> str:
    text = "|".join([EPUB_FORMAT, a.content_stamp or "", a.title or "", a.byline or "", a.language or "",
                     a.uid or "", _iso(a.saved_at) or ""])
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def epub_name(a: Article) -> str:
    from .organizer import _safe_component

    return _safe_component(f"{a.saved_at:%Y-%m-%d} {(a.title or 'Article')[:TITLE_CHARS]}", reserve=8) + ".epub"


def _epub_picture(path: Path) -> tuple[str, bytes] | None:
    """A picture as an EPUB core type: kept as it is, or converted (WebP, AVIF) to JPEG, or to PNG with transparency."""
    from PIL import Image

    ext = path.suffix.lower()
    data = path.read_bytes()
    if ext in EPUB_CORE_PICTURES:
        return path.name, data
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
            out = io.BytesIO()
            if alpha:
                im.convert("RGBA").save(out, "PNG", optimize=True)
                return f"{path.stem}.png", out.getvalue()
            im.convert("RGB").save(out, "JPEG", quality=88)
            return f"{path.stem}.jpg", out.getvalue()
    except Exception as exc:  # noqa: BLE001 - a picture that does not convert is left out of the EPUB
        log.warning("Article picture %s left out of the EPUB: %s", path.name, exc)
        return None


def epub_for(db: Session, a: Article) -> Path:
    """The article's EPUB in ``<data>/articles/epub/``: made once per text (``_epub_stamp``), the same bytes when made
    again (identifier from ``uid``, dates from ``saved_at``), its KOReader document id stored (``ko_hash``). Commits."""
    from . import kosync
    from .epub_writer import Meta, write_epub
    from .pdf_reflow import Block, Document, Run

    stamp = _epub_stamp(a)
    folder = epub_dir()
    path = folder / f"{a.id}-{stamp}.epub"
    if a.epub_stamp == stamp and path.is_file() and a.ko_hash:
        return path
    body = body_of(a)
    blocks: list[Block] = []
    line = " · ".join(x for x in (a.byline, a.site, a.published_at.date().isoformat() if a.published_at else None) if x)
    blocks.append(Block(kind="h", runs=[Run(a.title or "Untitled")], level=1, id=0,
                        parts=[a.title or "Untitled"] + ([line] if line else [])))
    renamed: dict[str, str] = {}
    pictures: dict[str, bytes] = {}
    for n, (kind, level, content) in enumerate(ah.xhtml_blocks(body), start=1):
        if kind == "h":
            blocks.append(Block(kind="h", runs=[Run(content)], level=level, id=n))
        else:
            blocks.append(Block(kind="xhtml", html=content, id=n))
    for b in blocks:
        if b.kind != "xhtml" or "../images/" not in (b.html or ""):
            continue
        # in the order of the text (a set's order changes with every process: the EPUB must not)
        for name in dict.fromkeys(re.findall(r'src="\.\./images/([A-Za-z0-9._-]+)"', b.html)):
            if name not in renamed:
                try:
                    got = _epub_picture(image_file(a, name))
                except FileNotFoundError:
                    got = None
                if got is None:
                    renamed[name] = ""
                    continue
                renamed[name], pictures[got[0]] = got[0], got[1]
            new = renamed[name]
            b.html = b.html.replace(f'src="../images/{name}"', f'src="../images/{new}"' if new else 'src=""')
        b.html = re.sub(r'<img[^>]*\ssrc=""[^>]*/>', "", b.html)
    if url := a.url:
        blocks.append(Block(kind="xhtml", html=f'<p class="first"><a href="{ah._xml_text(url)}">'
                                                f"{ah._xml_text(ah.site_of(url) or url)}</a></p>", id=len(blocks) + 1))
    meta = Meta(title=a.title or "Untitled", authors=[a.byline] if a.byline else [], language=a.language or "en",
                publisher=a.site,
                year=a.published_at.year if a.published_at else None, description=a.excerpt,
                identifier=f"urn:uuid:{a.uid}")
    folder.mkdir(parents=True, exist_ok=True)
    tmp = temp_name(path)  # its own: a reader and a sync can ask for the same article at the same time
    try:
        write_epub(tmp, Document(blocks=blocks, notes=[], stats={}), meta, extra_pictures=pictures,
                   generator=EPUB_GENERATOR, modified=a.saved_at)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    for old in folder.glob(f"{a.id}-*.epub"):
        if old != path:
            old.unlink(missing_ok=True)
    a.epub_name, a.epub_stamp, a.ko_hash = epub_name(a), stamp, kosync.partial_md5(path)
    db.commit()
    return path


def find_by_ko_hash(db: Session, document: str) -> Article | None:
    """The article an e-reader means by KOReader's document id (the partial MD5 of its EPUB, or the MD5 of the EPUB's
    file name as the app hands it out)."""
    from .kosync import name_md5

    document = (document or "").strip().lower()
    if not document:
        return None
    q = select(Article).where(Article.trashed.is_(False), Article.missing.is_(False))
    hit = db.scalar(q.where(Article.ko_hash == document).order_by(Article.id).limit(1))
    if hit is not None:
        return hit
    names = q.with_only_columns(Article.id, Article.epub_name).where(Article.epub_name.is_not(None))
    for article_id, name in db.execute(names):  # names only: this runs for every book the library does not have
        if name_md5(name) == document:
            return db.get(Article, article_id)
    return None


def sync_progress(db: Session, user: User, document: str, share: float) -> Article | None:
    """An e-reader's progress of an article (KOSync / CrossPoint) as the user's reading state; the end marks it read."""
    a = find_by_ko_hash(db, document)
    if a is not None:
        set_progress(db, user.id, a, share)
    return a
